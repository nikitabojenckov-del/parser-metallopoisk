#!/usr/bin/env python3
"""
Континенталь (<sub>.kontinental.ru) — детерминированный адаптер каталога.

Заменяет LLM-сбор 31.10 (baza/catalog_items.csv): товары категорий отдаются
сервером, цена подгружается JS — читаем после отрисовки (Playwright).
Пагинации нет, все товары категории на одной странице.

У товара: марка/поверхность/размер в атрибутах, цена «за шт» (с НДС),
вес шт в data-product-weight, склад в data-store — город склада из поддомена.
Чекпоинт на категорию: обрыв продолжает с места.

Запуск (из папки enrich):
  py -3 kontinental_catalog.py --sub spb --city Санкт-Петербург
  py -3 kontinental_catalog.py --fresh          # сбросить checkpoint
"""
import argparse, csv, io, json, random, re, time
from pathlib import Path
from stateio import atomic_json_dump

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

import voronka as V
import parse_prices as PP

requests.packages.urllib3.disable_warnings()

INN = "9722026269"
SUPPLIER = "Континенталь"
OUTDIR = V.BAZA_DIR / "prices" / INN

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
CAT_RE = re.compile(r'href="(/catalog/[^"]+/)"')
PRICE_RE = re.compile(r"([\d\s\u00a0]+[.,]?\d*)\s*РУБ", re.I)

# атрибут «Регион» в карточке → город склада (на любом поддомене
# показывают наличие и цены ВСЕХ складов сети — проверено 2026-12-04:
# лист СПб отдаёт строки по 10 регионам, включая ЕКБ, у которого
# своего поддомена нет)
REGION_CITY = {
    "СПБ": "Санкт-Петербург", "МСК": "Москва", "ЕКБ": "Екатеринбург",
    "НСК": "Новосибирск", "КРСК": "Красноярск", "КРД": "Краснодар",
    "САМАРА": "Самара", "ЧЕЛЯБИНСК": "Челябинск", "ТЮМЕНЬ": "Тюмень",
    "КАЗАНЬ": "Казань", "КРАСНОДАР": "Краснодар", "КОПЕЙСК": "Копейск",
}

# JS-выгрузка товаров категории после отрисовки цен
JS_ITEMS = """els => els.map(e => {
  const link = e.querySelector('a[href*="/catalog/"]');
  const attrs = {};
  e.querySelectorAll('p').forEach(p => {
    const s = p.querySelector('span');
    if (s) attrs[s.innerText.trim()] = p.innerText.replace(s.innerText, '').trim();
  });
  const inp = e.querySelector('input[data-product-weight]');
  const priceEl = e.querySelector('[id$="_cost_nds_text"]');
  return {
    href: link ? link.href : '',
    name: link ? link.innerText.replace(/\\s+/g, ' ').trim() : '',
    attrs,
    store: inp ? (inp.getAttribute('data-store') || '') : '',
    weight: inp ? (inp.getAttribute('data-product-weight') || '') : '',
    price: priceEl ? priceEl.innerText.trim() : '',
    pid: (e.id.match(/_(\\d+)$/) || [])[1] || ''
  };
})"""


def http_get(url):
    r = requests.get(url, headers={"User-Agent": UA}, timeout=30, verify=False)
    return r.text if r.status_code == 200 else ""


def cat_links(html):
    return sorted(set(CAT_RE.findall(html)))


def h1_of(soup):
    h = soup.find("h1")
    return re.sub(r"\s+", " ", h.get_text(" ", strip=True)) if h else ""


def parse_price(s):
    m = PRICE_RE.search(s or "")
    if not m:
        return None
    return PP.to_price(m.group(1).replace("\u00a0", " "))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sub", default="spb")
    ap.add_argument("--city", default="Санкт-Петербург")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=0)
    args = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    state_f = OUTDIR / f"kontinental_state_{args.sub}.json"
    rows_f = OUTDIR / f"kontinental_rows_{args.sub}.jsonl"
    out_csv = OUTDIR / f"kontinental_catalog_{args.sub}.csv"
    base = f"https://{args.sub}.kontinental.ru"
    t0 = time.time()

    state = {"done": [], "rows": []}
    if state_f.exists() and not args.fresh:
        state = json.load(open(state_f, encoding="utf-8"))
        print(f"продолжаю: категорий сделано {len(state['done'])}, "
              f"строк {len(state['rows'])}")
    done = set(state["done"])
    rows = state["rows"]
    seen = {(r["rawName"], r["Цена"], r.get("Поверхность") or "",
             r.get("ГородСклада") or "") for r in rows}

    # дерево категорий: статика, ссылки каталога на всех страницах.
    # Левое меню со всеми категориями есть на КАЖДОЙ странице, поэтому
    # листовая категория = страница с товарными блоками data-entity="item",
    # а не «мало ссылок» (меню делает ссылок много у всех)
    queue = ["/catalog/"]
    visited = set()
    cats = []
    while queue:
        path = queue.pop(0)
        if path in visited:
            continue
        visited.add(path)
        html = http_get(base + path)
        if 'data-entity="item"' in html:
            cats.append(path)           # листовая категория — её ссылки это
            continue                    # карточки товаров, их не обходим
        for l in cat_links(html):
            if l not in visited:
                queue.append(l)
    cats = sorted(set(cats))
    print(f"листовых категорий: {len(cats)} (всего страниц {len(visited)})",
          flush=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=UA, locale="ru-RU")
        for ci, path in enumerate(cats, 1):
            if path in done:
                continue
            if args.max_seconds and time.time() - t0 > args.max_seconds:
                print("… стоп по таймеру, checkpoint сохранён")
                break
            try:
                page.goto(base + path, wait_until="domcontentloaded",
                          timeout=45000)
                # ждём пока цены отрисуются (AJAX basket.php).
                # ВАЖНО: ждём заполнения ЛЮБОГО прайс-спана, а не первого —
                # первый товар категории может быть «по запросу» (пустой span),
                # из-за чего ожидание первого вечно падало (труба бесшовная
                # tmn/kopeisk, 2026-12-04).
                page.wait_for_function(
                    "Array.from(document.querySelectorAll('[id$=\"_cost_nds_text\"]'))"
                    ".some(e => e.innerText.trim().length > 0)",
                    timeout=60000)
            except Exception as e:
                print(f"[{ci}/{len(cats)}] ! {path} — {str(e)[:60]}")
                continue          # НЕ в done: повторим на следующем прогоне
            # Прожимаем «Показать ещё» до конца ленты. Без этого бралась
            # только первая порция: круглая труба tmn отдавала 112 из 720+,
            # а родительская сварная — 1053 после 17 кликов (2026-12-04,
            # заметил Никита). Родительская лента = полный подраздел,
            # дочерние страницы — фильтры её подмножества (дедуп по pid).
            last_n, stale, clicks = 0, 0, 0
            for clicks in range(1, 81):
                n = page.evaluate(
                    "document.querySelectorAll('[data-entity=\"item\"]').length")
                btn = page.query_selector(".show-more-btn")
                try:
                    visible = btn and btn.is_visible()
                except Exception:
                    visible = False
                if not visible:
                    break
                if n == last_n:
                    stale += 1
                    if stale >= 3:
                        break
                else:
                    stale = 0
                last_n = n
                try:
                    btn.click(timeout=3000)
                except Exception:
                    break
                page.wait_for_timeout(3000)
            page.wait_for_timeout(1500)   # дорисовка цен последней порции
            items = page.eval_on_selector_all(
                '[data-entity="item"]', JS_ITEMS)
            dom_items = len(items)
            dom_priced = sum(1 for it in items if it["price"])
            cat_ru = h1_of(BeautifulSoup(page.content(), "lxml"))
            got = 0
            for it in items:
                price = parse_price(it["price"])
                if not price:
                    continue
                # Имя: в тексте ссылки у листа только марка («AISI 304»),
                # размер/поверхность — в атрибутах; у труб ссылка — полное
                # имя. Дополняем короткие имена атрибутами, которых в них нет
                # (2026-12-04: дедуп по «марке без размера» схлопывал ленту
                # 879 позиций до 2!).
                size = it["attrs"].get("Толщина/Ширина/Длина") or ""
                surface = it["attrs"].get("Поверхность") or ""
                mark = it["attrs"].get("Марка стали") or ""
                base_name = it["name"] or mark
                if not base_name.strip():
                    continue
                name = base_name
                # короткое имя (только марка/тип, напр. «AISI 304») —
                # префиксуем разделом; длинные ссылки уже полные имена
                if cat_ru and len(base_name) <= 30 and \
                        cat_ru.lower() not in base_name.lower():
                    name = f"{cat_ru} {base_name}"
                for extra in (mark, size, surface):
                    if extra and extra != "-" and \
                            extra.lower() not in name.lower():
                        name += " " + extra
                # Регион — склад наличия этой строки; на сайте любого города
                # показывают ВСЕ склады сети, город берём из атрибута
                region = it["attrs"].get("Регион") or ""
                city = REGION_CITY.get(region.upper(),
                                       region.capitalize() or args.city)
                key = (name, f"{price:.2f}", surface, region)
                if key in seen:
                    continue
                seen.add(key)
                n0 = len(rows)
                PP.emit_row(rows, INN, SUPPLIER,
                            f"kontinental_catalog_{args.sub}",
                            name, price, unit="шт")
                if len(rows) > n0:
                    rows[-1]["ГородСклада"] = city
                    rows[-1]["URL"] = it["href"]
                    if mark:
                        rows[-1]["Марка"] = mark
                    elif base_name and len(base_name) <= 30:
                        rows[-1]["Марка"] = base_name
                    if size:
                        rows[-1]["Размер"] = size
                    if surface:
                        rows[-1]["Поверхность"] = surface
                    if it["weight"]:
                        rows[-1]["Вес1м"] = it["weight"]
                    got += 1
            done.add(path)
            state.update(done=sorted(done), rows=rows)
            atomic_json_dump(state, state_f)
            print(f"[{ci}/{len(cats)}] {path[:50]:52} лента {dom_items} "
                  f"(с ценой {dom_priced}), кликов {clicks}, +{got:<4} "
                  f"всего {len(rows)}", flush=True)
            time.sleep(random.uniform(0.8, 1.6))
        browser.close()

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена",
            "Ед", "Поверхность", "Вес1м", "ГородСклада", "URL"]
    # emit_row добавляет колонки (Происхождение, Цена2, Ед2) — дописываем
    # их в шапку, не роняя финальную запись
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
    # контроль полноты: распределение по складам — должны быть все регионы
    from collections import Counter
    print("по складам:", dict(Counter(r.get("ГородСклада", "?")
                                      for r in rows)))
    if len(done) < len(cats):
        print(f"НЕ ЗАКОНЧЕНО: {len(cats) - len(done)} категорий впереди — "
              f"запусти снова.")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
