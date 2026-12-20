#!/usr/bin/env python3
"""
Волхонка (metallobazav.ru) — детерминированный адаптер каталога.

Заменяет LLM-сбор из pricelist.pdf (PDF от 13.09.2022 — цены протухшие,
аудит 2026-12-05). Живой источник — карточки каталога: цена в JSON-LD
("priceCurrency":"RUB","price":N), «Цена за тонну», город — СПб
(«Наличие, длина и доставка по Санкт-Пербургу и области»).

Структура сайта (Битрикс):
  /catalog/                 — разделы (69 верхнего уровня)
  /catalog/<cat>/           — листинг, 30 товаров/стр, пагинация ?PAGEN_1=N
  /catalog/<cat>/<slug>/    — карточка товара (JSON-LD Product + price)
На листинге цен НЕТ — цена только в карточке, поэтому обходим все карточки.

Чекпоинт: найденные карточки + скачанные карточки, обрыв продолжается.
Запуск (из папки enrich):
  py -3 volhonka_catalog.py            # полный обход
  py -3 volhonka_catalog.py --fresh    # сбросить checkpoint
  py -3 volhonka_catalog.py --max-seconds 3600
"""
import argparse, csv, io, json, random, re, time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from stateio import atomic_json_dump
import voronka as V
import parse_prices as PP

requests.packages.urllib3.disable_warnings()

INN = "5402057207"
SUPPLIER = "Волхонка"
BASE = "https://metallobazav.ru"
CITY = "Санкт-Петербург"
OUTDIR = V.BAZA_DIR / "prices" / INN

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

LINK_RE = re.compile(r'href="(/catalog/[^"#]*)"')
PAGEN_RE = re.compile(r'PAGEN_1=(\d+)')
H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
TAG_RE = re.compile(r"<[^>]+>")

# Цены в карточке — блоки Product__price: подпись («Цена за тонну»,
# «Цена за метр», «Цена за хлыст», голая «Цена») + data-raw-price.
# Шаблоны карточек разные: у полосы один оффер «за тонну», у арматуры —
# три (хлыст/метр/тонна), у голой «Цены» единицу подсказывает JSON-LD
# (unitText вида «1⁄2 тонны» = тонна). 2026-12-05
PRICE_BLK_RE = re.compile(
    r'Product__price-description">\s*(.*?)\s*</span>\s*'
    r'<span id="price"[^>]*data-raw-price="([\d.]+)"', re.S)
LD_OFFER_RE = re.compile(
    r'"unitText":\s*"([^"]+?)"\s*\}\s*,\s*"price":\s*"?([\d.]+)"?')

UNIT_MAP = [
    ("тонн", "тонна"), ("метр", "метр"), (" м)", "метр"),
    ("хлыст", "хлыст"), ("м2", "м²"), ("кв.м", "м²"), ("лист", "лист"),
    ("штук", "шт"), ("шт", "шт"),
]


def norm_unit(text):
    t = (text or "").lower()
    for key, unit in UNIT_MAP:
        if key in t:
            return unit
    return ""


def parse_card(html):
    """-> (price, unit, price2, unit2) или None. Основная цена — за тонну,
    если есть; вторая — за метр (полезно для пересчёта и сверки)."""
    offers = []                       # (unit, price)
    for desc, raw in PRICE_BLK_RE.findall(html):
        try:
            price = float(raw)
        except ValueError:
            continue
        if price <= 0:
            continue
        desc = TAG_RE.sub("", desc).strip()
        offers.append((desc, price))
    if not offers:
        return None
    # карта «цена -> единица» из JSON-LD (для голой подписи «Цена»)
    ld_units = {}
    for ut, pr in LD_OFFER_RE.findall(html):
        u = norm_unit(ut)
        if u:
            ld_units[round(float(pr), 2)] = u
    parsed = []                       # (unit, price)
    for desc, price in offers:
        u = norm_unit(desc)
        if not u:                     # голая «Цена» — смотрим JSON-LD
            u = ld_units.get(round(price, 2), "")
        if not u:
            u = "тонна" if price >= 20000 else "шт"
        parsed.append((u, price))
    ton = next((p for u, p in parsed if u == "тонна"), None)
    met = next((p for u, p in parsed if u == "метр"), None)
    if ton:
        main, munit = ton, "тонна"
    else:
        main, munit = parsed[0][1], parsed[0][0]
    p2, u2 = ("", "")
    if met and munit != "метр":
        p2, u2 = met, "метр"
    return main, munit, p2, u2


def http_get(url, tries=3):
    for t in range(tries):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=40,
                             verify=False)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404:
                return ""
        except Exception as e:
            if t == tries - 1:
                print(f"  ! {url[-60:]} — {str(e)[:50]}", flush=True)
        time.sleep(2 * (t + 1))
    return ""


def collect_cards(state, state_f):
    """BFS по разделам и страницам пагинации -> множество URL карточек.

    Карточка = ссылка глубиной 2 внутри /catalog/ (/<cat>/<slug>/);
    разделы и страницы ?PAGEN_1=N обходим, карточки только запоминаем.
    Прогресс в state["bfs"] — обрыв продолжается с места.
    """
    bfs = state.setdefault("bfs", {"queue": ["/catalog/"],
                                   "seen": [], "cards": []})
    queue = list(bfs["queue"])
    seen_pages = set(map(tuple, bfs["seen"]))
    cards = set(bfs["cards"])
    n = 0
    while queue:
        page = queue.pop(0)
        key = page.split("?")[0]
        pagen = PAGEN_RE.search(page)
        page_id = (key, pagen.group(1) if pagen else "1")
        if page_id in seen_pages:
            continue
        seen_pages.add(page_id)
        html = http_get(BASE + page)
        if html:
            for link in LINK_RE.findall(html):
                path = urlsplit(link).path
                if not path.startswith("/catalog/"):
                    continue
                depth = path.rstrip("/").count("/")  # /catalog/=1, cat=2, card=3
                if depth >= 3:
                    cards.add(path if path.endswith("/") else path + "/")
                else:
                    for m in PAGEN_RE.findall(link):
                        queue.append(f"{path}?PAGEN_1={m}")
                    queue.append(path)
        n += 1
        if n % 25 == 0:
            bfs.update(queue=queue, seen=[list(x) for x in seen_pages],
                       cards=sorted(cards))
            atomic_json_dump(state, state_f)
            print(f"  BFS: страниц {len(seen_pages)}, очередь {len(queue)}, "
                  f"карточек {len(cards)}", flush=True)
        time.sleep(random.uniform(0.4, 0.9))
    bfs.update(queue=[], seen=[list(x) for x in seen_pages],
               cards=sorted(cards))
    return sorted(cards), len(seen_pages)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--max-cards", type=int, default=0,
                    help="тест: обработать только N карточек")
    args = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    state_f = OUTDIR / "volhonka_state.json"
    out_csv = OUTDIR / "volhonka_catalog.csv"
    t0 = time.time()

    state = {"cards": [], "done": [], "rows": []}
    if state_f.exists() and not args.fresh:
        state = json.load(open(state_f, encoding="utf-8"))
        print(f"продолжаю: карточек в плане {len(state['cards'])}, "
              f"скачано {len(state['done'])}, строк {len(state['rows'])}",
              flush=True)

    if not state["cards"]:
        print("собираю ссылки карточек (BFS по разделам)...", flush=True)
        cards, pages = collect_cards(state, state_f)
        state["cards"] = cards
        atomic_json_dump(state, state_f)
        print(f"карточек найдено: {len(cards)} (страниц обойдено {pages})",
              flush=True)

    cards = state["cards"]
    done = set(state["done"])
    rows = state["rows"]
    seen = {(r["rawName"], r["Цена"], r.get("Ед", "")) for r in rows}

    todo = [c for c in cards if c not in done]
    if args.max_cards:
        todo = todo[:args.max_cards]
    n_noprice = 0
    for i, path in enumerate(todo, 1):
        if args.max_seconds and time.time() - t0 > args.max_seconds:
            print("… стоп по таймеру, checkpoint сохранён")
            break
        html = http_get(BASE + path)
        got_card = parse_card(html) if html else None
        if not got_card:
            n_noprice += 1
        else:
            price, unit, price2, unit2 = got_card
            h1 = H1_RE.search(html)
            name = TAG_RE.sub("", h1.group(1)).strip() if h1 else ""
            name = re.sub(r"\s+", " ", name)
            key = (name, f"{price:.2f}", unit)
            if name and key not in seen:
                seen.add(key)
                n0 = len(rows)
                PP.emit_row(rows, INN, SUPPLIER, "volhonka_catalog",
                            name, price, unit=unit)
                if len(rows) > n0:
                    rows[-1]["ГородСклада"] = CITY
                    rows[-1]["URL"] = BASE + path
                    if price2:
                        rows[-1]["Цена2"] = f"{price2:.2f}"
                        rows[-1]["Ед2"] = unit2
        done.add(path)
        if i % 100 == 0 or i == len(todo):
            state.update(done=sorted(done), rows=rows)
            atomic_json_dump(state, state_f)
            print(f"[{len(done)}/{len(cards)}] строк {len(rows)}, "
                  f"без цены {n_noprice}  {path[-50:]}", flush=True)
        time.sleep(random.uniform(0.4, 0.9))

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена",
            "Ед", "Поверхность", "Вес1м", "ГородСклада", "URL"]
    extra = []
    for r in rows:
        for k in r:
            if k not in cols and k not in extra:
                extra.append(k)
    cols += extra
    with io.open(out_csv, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nпозиций: {len(rows)} -> {out_csv}")
    # контроль полноты: сколько карточек дали строку, разбивка по единицам
    print(f"карточек скачано {len(done)} из {len(cards)}, "
          f"принято позиций {len(rows)}, без цены {n_noprice}")
    from collections import Counter
    print("единицы:", dict(Counter(r.get("Ед", "?") for r in rows)))
    if len(done) < len(cards):
        print(f"НЕ ЗАКОНЧЕНО: {len(cards) - len(done)} карточек впереди — "
              f"запусти снова.")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
