#!/usr/bin/env python3
"""
Металлсервис (mc.ru) — краулер каталога через Playwright.

Зачем: XLS-файлы Металлсервиса частичные (чёрный полный, нержавейка/профиль почти
пустые — «по запросу»), а на сайте в каталоге всё расписано с актуальными ценами.
Краулер: переключает регион на Санкт-Петербург → собирает все листовые категории из
меню → рендерит каждую → снимает таблицу цен (Наименование/Размер/Марка/Длина/Цена).

Выход: baza/prices/7810561960/mc_catalog.csv (ИНН;Поставщик;Файл;rawName;Марка;Размер;Цена;Ед)
— формат совпадает с parse_prices, дальше идёт в общий импорт.

Гонять ЛОКАЛЬНО (твой IP), Playwright установлен.
Запуск (из папки enrich):
  py -3 mc_catalog.py --headful --limit 8   # обкатка: окно браузера, 8 категорий
  py -3 mc_catalog.py                        # полный обход (~293 стр, ~12-15 мин)
  py -3 mc_catalog.py --city "Санкт-Петербург"
"""
import re, csv, io, time, random, argparse
from pathlib import Path
from playwright.sync_api import sync_playwright
import voronka as V
import parse_prices as PP

INN = "7810561960"
SUPPLIER = "Металлсервис-Санкт-Петербург"
BAZA = V.BAZA_DIR
OUTDIR = BAZA / "prices" / INN
OUT_CSV = OUTDIR / "mc_catalog.csv"
BASE = "https://mc.ru"
# Регион зашит в URL: /region/speterburg/metalloprokat/<категория> → цены по СПб.
CITY_SLUG = "speterburg"
RBASE = f"{BASE}/region/{CITY_SLUG}"

PRICE_CELL = re.compile(r"^\s*\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?\s*$|^\s*\d{4,7}(?:[.,]\d{1,2})?\s*$")
HEADER_WORDS = re.compile(r"наименование|марка|размер|длина|цена|остаток|смц|регион", re.I)
# колонка региона/СМЦ: после неё идут цены, до неё — длина/размер (их за цену не считаем)
CITY_CELL = re.compile(r"петербург|москва|наличи|склад|отгруз", re.I)


def leaf_urls(page):
    """Слаги категорий из меню → URL с региональным префиксом (СПб-цены)."""
    page.goto(RBASE + "/metalloprokat/sortovoy", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    hrefs = page.eval_on_selector_all("a[href*='/metalloprokat/']", "els=>els.map(a=>a.href)")
    slugs, seen = [], set()
    for h in hrefs:
        m = re.search(r"/metalloprokat/([a-z0-9_]+)(?:$|[?#])", h, re.I)
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            slugs.append(m.group(1))
    return [f"{RBASE}/metalloprokat/{s}" for s in slugs]


def cat_unit(cat, price=0):
    """Единица по категории: прокат — тонна, профнастил — м², метизы/фитинги — шт, электрод — кг.
    Защита по величине: прокат почти всегда ≥30000 ₽/т, поэтому не-тонну ставим только для
    дешёвых позиций (<20000) — иначе проволока/лента за тонну не съедет в кг/шт."""
    s = cat.lower()
    cheap = bool(price) and price < 20000
    if not cheap:
        return "тонна"
    if re.search(r"profnastil|proflist|metallocherep|shtaket", s):
        return "м2"
    if re.search(r"bolt|gayk|gvozd|samorez|shurup|zaklep|flanec|flanc|otvod|perehod|"
                 r"troynik|zaglushk|krepezh|anker|dyubel|shpilk|shayb|khomut|skoba", s):
        return "шт"
    if re.search(r"elektrod", s):
        return "кг"
    return "тонна"


def child_slugs(page):
    """Слаги категорий, встреченные на текущей странице (для добора подразделов)."""
    hrefs = page.eval_on_selector_all("a[href*='/metalloprokat/']", "els=>els.map(a=>a.href)")
    out = []
    for h in hrefs:
        m = re.search(r"/metalloprokat/([a-z0-9_]+)(?:$|[?#])", h, re.I)
        if m:
            out.append(m.group(1))
    return out


def extract_rows(page):
    return page.eval_on_selector_all(
        "table tr",
        "trs=>trs.map(tr=>[...tr.querySelectorAll('th,td')]"
        ".map(c=>c.innerText.replace(/\\s+/g,' ').trim())).filter(r=>r.some(x=>x))")


def parse_table(table, rows, cat):
    for r in table:
        if not r or HEADER_WORDS.search(" ".join(r[:3])):
            continue
        # цены — ТОЛЬКО ячейки-числа ПОСЛЕ колонки региона/СМЦ (иначе длина 6000/11700 = «цена»)
        reg_i = next((i for i, c in enumerate(r) if CITY_CELL.search(c)), -1)
        pool = r[reg_i + 1:] if reg_i >= 0 else r[5:]
        prices = [p for p in (PP.to_price(c) for c in pool if PRICE_CELL.match(c)) if p]
        if not prices:            # нет числовой цены после региона → «заказ», пропускаем
            continue
        price = max(prices)       # «от 1т» — базовая розница
        name = r[0] if r else ""
        size = r[1] if len(r) > 1 else ""
        mark = r[2] if len(r) > 2 else ""
        raw = " ".join(x for x in (cat, name) if x)
        PP.emit_row(rows, INN, SUPPLIER, "mc_catalog", raw, price,
                    mark=mark if PP.MARK_RE.search(mark) else "", size=size, unit=cat_unit(cat, price))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", default="Санкт-Петербург")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--headful", action="store_true")
    args = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    rows = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        ctx = browser.new_context(user_agent=V.UA, locale="ru-RU",
                                  viewport={"width": 1400, "height": 950})
        page = ctx.new_page()
        print(f"регион в URL: /region/{CITY_SLUG}/ (СПб)")
        # очередь слагов: стартуем с меню, по ходу добираем подкатегории со страниц
        seen, queue = set(), []
        for u in leaf_urls(page):
            s = u.rstrip("/").split("/")[-1]
            if s not in seen:
                seen.add(s)
                queue.append(s)
        max_pages = args.limit or 900
        if args.limit:
            queue = queue[:args.limit]
        print(f"Стартовых категорий: {len(queue)} (подкатегории добираются по ходу)\n")
        empty = i = 0
        while queue and i < max_pages:
            s = queue.pop(0)
            i += 1
            u = f"{RBASE}/metalloprokat/{s}"
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(2800)
                table = extract_rows(page)
                kids = child_slugs(page)
            except Exception as e:
                print(f"[{i}] ! {s[:34]:36} {str(e)[:30]}")
                continue
            before = len(rows)
            parse_table(table, rows, s.replace("_", " "))
            got = len(rows) - before
            empty += (got == 0)
            if not args.limit:                      # рекурсивный добор новых подкатегорий
                for k in kids:
                    if k not in seen:
                        seen.add(k)
                        queue.append(k)
            print(f"[{i}] {s[:34]:36} +{got:<4} (очередь {len(queue)}, всего {len(rows)})", flush=True)
            time.sleep(random.uniform(1.2, 2.5))
        browser.close()

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена", "Ед"]
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nВсего позиций: {len(rows)}  (пустых категорий: {empty})")
    print("→", OUT_CSV)


if __name__ == "__main__":
    main()
