"""Тонкий CLI поверх Python API.

Пример вызова:
    poiskmetalla --config config.json --cookies cookies.json --out report.xlsx

Config JSON:
    {
      "positions": [
        {"section": "kvadrat", "params": {"size": 12, "mark": "ст3"}},
        {"section": "lenta",   "params": {"thickness": "0.5", "width": 50}}
      ],
      "geography": {
        "primary":  ["Барнаул", "Алтайский край"],
        "fallback": ["Новосибирская область", "Кемеровская область"],
        "min_offers_threshold": 5
      },
      "max_pages": 10,

      "crawl": {                     // умный обход (все ключи опциональны)
        "smart_stop": true,          // авто-стоп страницы при затухании новизны
        "warmup_pages": 2,           // первые N страниц тянуть безусловно
        "min_new_suppliers": 5,      // стоп, если новых id < этого…
        "min_new_ratio": 0.15        // …И доля новых на странице < этого
      },
      "sections_per_run": null,      // ротация разделов: N разделов за прогон (null = все)
      "geo_rotation": []             // список групп городов/регионов; по дням берётся одна
    }
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path

from .fetcher import Fetcher, make_session, MaintenanceError
from .report import write_report
from .runner import CrawlConfig, Geography, RunResult, run
from .url_builder import Position


log = logging.getLogger("poiskmetalla")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="poiskmetalla",
        description="Сборщик предложений металлопроката с poiskmetalla.ru",
    )
    p.add_argument("--config", required=True, type=Path,
                   help="JSON-конфиг с positions и geography")
    p.add_argument("--cookies", default=Path("cookies.json"), type=Path,
                   help="JSON cookies от расширения Cookie-Editor")
    p.add_argument("--out", default=Path("output/report.xlsx"), type=Path,
                   help="Куда сохранить XLSX-отчёт")
    p.add_argument("--json", dest="json_out", type=Path, default=None,
                   help="Дополнительно сохранить сырой JSON со всеми Offer")
    p.add_argument("--master", type=Path, default=Path("output/master"),
                   help="Каталог мастер-базы: из suppliers.json берутся уже "
                        "известные supplier_id для авто-стопа умного обхода")
    p.add_argument("--max-pages", type=int, default=None,
                   help="Лимит страниц пагинации на каждый тир (берётся из конфига, иначе 3)")
    p.add_argument("--delay-min", type=float, default=1.0)
    p.add_argument("--delay-max", type=float, default=2.0)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def _load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _positions_from(raw: dict) -> list[Position]:
    return [
        Position(section=p["section"], params=p.get("params", {}))
        for p in raw["positions"]
    ]


def _geography_from(raw: dict) -> Geography:
    geo_raw = raw.get("geography", {})
    return Geography(
        primary=geo_raw.get("primary", []),
        fallback=geo_raw.get("fallback", []),
        min_offers_threshold=geo_raw.get("min_offers_threshold", 5),
    )


def _crawl_from(raw: dict) -> CrawlConfig:
    c = raw.get("crawl", {}) or {}
    return CrawlConfig(
        smart_stop=c.get("smart_stop", True),
        warmup_pages=c.get("warmup_pages", 2),
        min_new_suppliers=c.get("min_new_suppliers", 5),
        min_new_ratio=c.get("min_new_ratio", 0.15),
    )


def _day_index(today: dt.date | None = None) -> int:
    """Стабильный счётчик дней — для ротации разделов и географии."""
    return (today or dt.date.today()).toordinal()


def _rotate_sections(positions: list[Position], per_run, day: int) -> list[Position]:
    """Оставить окно из `per_run` разделов, сдвигая его день ото дня.

    per_run None/0/≥len → вернуть все позиции без изменений.
    """
    n = len(positions)
    if not per_run or per_run <= 0 or per_run >= n:
        return positions
    start = (day * per_run) % n
    idx = [(start + i) % n for i in range(per_run)]
    return [positions[i] for i in idx]


def _apply_geo_rotation(geo: Geography, groups: list, day: int) -> Geography:
    """Если задан geo_rotation — взять сегодняшнюю группу как primary.

    Ставим min_offers_threshold=0, чтобы НЕ разворачиваться в all_rf (гео-фокус
    на день). Пустой список групп → география без изменений (национальный режим).
    """
    if not groups:
        return geo
    group = groups[day % len(groups)]
    cities = group if isinstance(group, list) else [group]
    return Geography(primary=list(cities), fallback=[], min_offers_threshold=0)


def _load_known_ids(master_dir: Path) -> set[str]:
    """supplier_id из мастер-базы (suppliers.json), как строки."""
    sup = master_dir / "suppliers.json"
    if not sup.exists():
        return set()
    try:
        data = json.loads(sup.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return set()
    ids: set[str] = set()
    for s in data if isinstance(data, list) else []:
        sid = s.get("supplier_id")
        if sid is not None:
            ids.add(str(sid))
    return ids


def _result_to_jsonable(result: RunResult) -> dict:
    return {
        "summary": {
            "known_before": result.known_before,
            "unique_suppliers": result.unique_suppliers,
            "new_suppliers": result.new_suppliers,
            "total_offers": result.total_offers,
        },
        "results": [
            {
                "position": {
                    "section": r.position.section,
                    "params": r.position.params,
                },
                "tier": r.tier,
                "tiers_tried": r.tiers_tried,
                "cities_used": r.cities_used,
                "pages_fetched": r.pages_fetched,
                "new_suppliers": r.new_suppliers,
                "stopped_early": r.stopped_early,
                "page_stats": [
                    {
                        "page": s.page,
                        "offers": s.offers,
                        "suppliers_on_page": s.suppliers_on_page,
                        "new_suppliers": s.new_suppliers,
                    }
                    for s in r.page_stats
                ],
                "offers": [o.to_dict() for o in r.offers],
            }
            for r in result.results
        ],
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if not args.cookies.exists():
        print(f"Не найден файл cookies: {args.cookies}", file=sys.stderr)
        return 2
    if not args.config.exists():
        print(f"Не найден файл конфига: {args.config}", file=sys.stderr)
        return 2

    raw = _load_config(args.config)
    positions = _positions_from(raw)
    geography = _geography_from(raw)
    crawl = _crawl_from(raw)
    max_pages = args.max_pages if args.max_pages is not None else raw.get("max_pages", 3)

    # --- умный обход: ротация разделов и географии по дню ---
    day = _day_index()
    positions = _rotate_sections(positions, raw.get("sections_per_run"), day)
    geography = _apply_geo_rotation(geography, raw.get("geo_rotation", []) or [], day)

    known_ids = _load_known_ids(args.master)

    session = make_session(args.cookies)
    fetcher = Fetcher(
        session=session,
        delay_range=(args.delay_min, args.delay_max),
    )

    log.info(
        "позиций к обходу: %d, primary: %s, fallback: %s, известных поставщиков в базе: %d",
        len(positions), geography.primary, geography.fallback, len(known_ids),
    )
    try:
        result = run(
            positions, geography, fetcher,
            max_pages=max_pages, known_ids=known_ids, crawl=crawl,
        )
    except MaintenanceError as e:
        log.warning("Сайт на ночном обновлении: %s. Прогон пропущен, отчёты не трогаем.", e)
        return 3

    log.info(
        "ИТОГ: офферов=%d, уникальных поставщиков в прогоне=%d, "
        "из них НОВЫХ (не было в базе)=%d (в базе было %d)",
        result.total_offers, result.unique_suppliers,
        result.new_suppliers, result.known_before,
    )

    out_path = write_report(result, args.out)
    log.info("XLSX сохранён: %s", out_path)

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(_result_to_jsonable(result), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.info("JSON сохранён: %s", args.json_out)

    return 0


if __name__ == "__main__":
    sys.exit(main())
