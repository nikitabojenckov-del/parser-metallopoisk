"""Оркестратор: позиция → URL-ы → fetch → parse → объединение.

Логика расширения географии (три уровня):
    primary  — целевой город/регион
    fallback — соседние регионы (если в primary < threshold предложений)
    all_rf   — без географического фильтра (если и в fallback < threshold)

На каждом уровне в URL идут все cityes[] от primary до текущего тира
(сайт фильтрует по OR), поэтому tier=fallback включает предложения primary.

Умный обход (smart crawl)
=========================
Цель — за ограниченное число запросов набрать максимум УНИКАЛЬНЫХ поставщиков.
На listing-страницах один поставщик повторяется по офферу на каждый размер,
поэтому «поставщиков на страницу» мало, а запросов много делать нельзя (бан).

Решение: пагинация раздела останавливается, как только страница перестаёт
приносить новые supplier_id (затухание новизны). «Новизна» считается
относительно множества уже известных id (из мастер-базы + собранных в этом
прогоне), так что повторный проход по «жирным» топовым поставщикам не тратит
бюджет запросов. Метрики (офферов/уникальных/новых на страницу) пишутся в лог.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .fetcher import Fetcher
from .models import Offer
from .parser import has_more_pages, parse_offers
from .url_builder import Position, build_search_url


log = logging.getLogger(__name__)


@dataclass
class Geography:
    """География поиска.

    primary  — целевой(е) город(а)/регион(ы), всегда участвует в фильтре.
    fallback — соседние регионы для второго тира.
    min_offers_threshold — порог, ниже которого расширяем тир.
    """

    primary: list[str]
    fallback: list[str] = field(default_factory=list)
    min_offers_threshold: int = 5

    def __post_init__(self):
        if not self.primary:
            # Допускаем пустой primary — это значит «сразу искать по всей РФ»
            pass


@dataclass
class CrawlConfig:
    """Параметры умного обхода пагинации.

    smart_stop        — включить авто-стоп по затуханию новизны.
    warmup_pages      — сколько первых страниц раздела тянуть безусловно
                        (даже если новизна низкая) — чтобы не оборвать слишком рано.
    min_new_suppliers — стоп, если страница дала МЕНЬШЕ этого числа новых id…
    min_new_ratio     — …И доля новых id на странице ниже этого порога.
                        (оба условия должны выполниться — иначе продолжаем).
    """

    smart_stop: bool = True
    warmup_pages: int = 2
    min_new_suppliers: int = 5
    min_new_ratio: float = 0.15


@dataclass
class PageStat:
    """Метрика по одной странице пагинации."""

    page: int
    offers: int
    suppliers_on_page: int      # уникальных supplier_id на странице
    new_suppliers: int          # из них ранее не встречавшихся (в прогоне+мастере)


@dataclass
class SearchResult:
    """Результат поиска по одной позиции."""

    position: Position
    tier: str                       # "primary" | "fallback" | "all_rf"
    cities_used: list[str]          # что было в cityes[] на успешном тире
    offers: list[Offer]
    pages_fetched: int
    tiers_tried: list[str] = field(default_factory=list)
    new_suppliers: int = 0          # новых поставщиков, найденных этой позицией
    stopped_early: bool = False     # сработал ли авто-стоп по затуханию
    page_stats: list[PageStat] = field(default_factory=list)


def _sid(offer: Offer) -> str | None:
    return None if offer.supplier_id is None else str(offer.supplier_id)


def _fetch_all_pages(
    fetcher: Fetcher,
    position: Position,
    cities: list[str],
    max_pages: int,
    seen_ids: set[str],
    crawl: CrawlConfig,
) -> tuple[list[Offer], int, int, bool, list[PageStat]]:
    """Прокачать пагинацию для одного фильтра.

    Останавливается по одной из причин:
      * нет следующей страницы (has_more_pages == False);
      * достигнут max_pages;
      * авто-стоп: страница почти не принесла новых supplier_id.

    seen_ids мутируется: в него добавляются все встреченные id (для сквозного
    дедупа между разделами и учёта уже известных из мастер-базы).

    Возвращает (offers, pages_fetched, new_suppliers, stopped_early, page_stats).
    """
    all_offers: list[Offer] = []
    stats: list[PageStat] = []
    new_total = 0
    stopped_early = False
    page = 1

    while page <= max_pages:
        url = build_search_url(position, cities=cities, page=page)
        log.info("fetch %s", url)
        html = fetcher.fetch(url)
        offers = parse_offers(html)
        all_offers.extend(offers)

        page_ids = {sid for o in offers if (sid := _sid(o)) is not None}
        new_ids = page_ids - seen_ids
        seen_ids |= new_ids
        new_total += len(new_ids)

        stat = PageStat(
            page=page,
            offers=len(offers),
            suppliers_on_page=len(page_ids),
            new_suppliers=len(new_ids),
        )
        stats.append(stat)
        log.info(
            "  стр.%d: офферов=%d уник.поставщиков=%d новых=%d",
            page, len(offers), len(page_ids), len(new_ids),
        )

        # Есть ли ещё страницы физически?
        if not has_more_pages(html, len(offers)):
            return all_offers, page, new_total, stopped_early, stats

        # Авто-стоп по затуханию новизны (после прогрева).
        if crawl.smart_stop and page >= crawl.warmup_pages:
            ratio = (len(new_ids) / len(page_ids)) if page_ids else 0.0
            if len(new_ids) < crawl.min_new_suppliers and ratio < crawl.min_new_ratio:
                log.info(
                    "  авто-стоп раздела на стр.%d: новых=%d (<%d) и доля=%.0f%% (<%.0f%%)",
                    page, len(new_ids), crawl.min_new_suppliers,
                    ratio * 100, crawl.min_new_ratio * 100,
                )
                stopped_early = True
                return all_offers, page, new_total, stopped_early, stats

        page += 1

    log.warning(
        "достигнут max_pages=%d для %s — возможно, есть ещё страницы",
        max_pages, position,
    )
    return all_offers, page - 1, new_total, stopped_early, stats


def _tier_plan(geo: Geography) -> list[tuple[str, list[str]]]:
    """Список (tier_name, cities) в порядке расширения."""
    plan: list[tuple[str, list[str]]] = []
    if geo.primary:
        plan.append(("primary", list(geo.primary)))
    if geo.fallback:
        plan.append(("fallback", list(geo.primary) + list(geo.fallback)))
    plan.append(("all_rf", []))
    # Если primary пустой и fallback пустой — остаётся только all_rf
    return plan


def search_position(
    fetcher: Fetcher,
    position: Position,
    geography: Geography,
    max_pages: int = 10,
    seen_ids: set[str] | None = None,
    crawl: CrawlConfig | None = None,
) -> SearchResult:
    """Поиск одной позиции с расширением географии при недоборе."""
    seen_ids = seen_ids if seen_ids is not None else set()
    crawl = crawl or CrawlConfig()
    plan = _tier_plan(geography)
    tiers_tried: list[str] = []
    last: SearchResult | None = None

    for tier_name, cities in plan:
        offers, pages, new_sup, stopped, stats = _fetch_all_pages(
            fetcher, position, cities, max_pages, seen_ids, crawl,
        )
        tiers_tried.append(tier_name)
        last = SearchResult(
            position=position,
            tier=tier_name,
            cities_used=cities,
            offers=offers,
            pages_fetched=pages,
            tiers_tried=list(tiers_tried),
            new_suppliers=new_sup,
            stopped_early=stopped,
            page_stats=stats,
        )
        log.info(
            "tier=%s cities=%s pages=%d offers=%d новых поставщиков=%d%s",
            tier_name, cities, pages, len(offers), new_sup,
            " [авто-стоп]" if stopped else "",
        )
        if len(offers) >= geography.min_offers_threshold:
            return last

    # Все тиры исчерпаны — возвращаем последний (может быть пустой)
    assert last is not None
    return last


@dataclass
class RunResult:
    """Итог прогона по списку позиций."""

    results: list[SearchResult]
    known_before: int = 0           # сколько supplier_id было известно до прогона
    unique_suppliers: int = 0       # уникальных id в этом прогоне
    new_suppliers: int = 0          # из них ранее не известных

    @property
    def total_offers(self) -> int:
        return sum(len(r.offers) for r in self.results)


def run(
    positions: list[Position],
    geography: Geography,
    fetcher: Fetcher,
    max_pages: int = 10,
    known_ids: set[str] | None = None,
    crawl: CrawlConfig | None = None,
) -> RunResult:
    """Прогнать список позиций под одной географией. Сохраняет порядок позиций.

    known_ids — supplier_id, уже имеющиеся в мастер-базе. Используются для
    авто-стопа: страница, приносящая только известных поставщиков, обрывает
    раздел. Множество не мутируется снаружи (работаем с копией).
    crawl — параметры умного обхода (None → значения по умолчанию).
    """
    crawl = crawl or CrawlConfig()
    known_before = set(known_ids or set())
    seen = set(known_before)           # общий набор виденного (мастер + прогон)
    run_ids: set[str] = set()          # только id, встреченные в этом прогоне

    results: list[SearchResult] = []
    for p in positions:
        before = set(seen)
        r = search_position(
            fetcher, p, geography, max_pages=max_pages, seen_ids=seen, crawl=crawl,
        )
        results.append(r)
        # id, реально встреченные этой позицией (для метрики прогона)
        for o in r.offers:
            sid = _sid(o)
            if sid is not None:
                run_ids.add(sid)
        _ = before  # (оставлено для наглядности; seen мутируется внутри)

    new_ids = run_ids - known_before
    return RunResult(
        results=results,
        known_before=len(known_before),
        unique_suppliers=len(run_ids),
        new_suppliers=len(new_ids),
    )
