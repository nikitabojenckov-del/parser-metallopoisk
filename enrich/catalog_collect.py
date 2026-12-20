#!/usr/bin/env python3
"""
Браузерный сбор прайсов (Playwright, headless) — для JS-каталогов, где ссылки на
файлы/цены дорисовывает JavaScript и обычный fetch (price_discovery.py) их не видит.

Пример: Металлсервис — на mc.ru/price/spb ссылки на питерские XLS появляются только
после отработки скриптов; браузер их рендерит, дальше качаем как обычные файлы.

По каждому поставщику: рендерит главную и «глубокие» прайс-страницы (тот же набор
кандидатов, что и в price_discovery), собирает ссылки на файлы (xls/pdf/csv) и/или
страницу-каталог с ценами, качает в baza/prices/<ИНН>/, обновляет манифест.

Скачивание идёт через контекст браузера (page.context.request) — с теми же куками/
регионом, что видел рендер. Гонять ЛОКАЛЬНО (твой IP), Playwright уже установлен.

Запуск (Windows, из папки enrich):
  py -3 catalog_collect.py                 # все строки манифеста типа каталог/каталог?/нет
  py -3 catalog_collect.py --inn 7810561960
  py -3 catalog_collect.py --limit 15
  py -3 catalog_collect.py --headful       # показать окно браузера (отладка)
"""
import csv, io, time, random, argparse, urllib.parse
from collections import Counter
from playwright.sync_api import sync_playwright
import voronka as V
import price_discovery as PD

BAZA = PD.BAZA
OUT = PD.OUT
MANIFEST = BAZA / "prices_manifest.csv"
REGION_PROBE = ["/price/spb", "/price/piter", "/price/sankt-peterburg"]
GEN_PROBE = ["/price", "/prices", "/pricelist", "/price-list", "/prajs", "/opt", "/catalog"]
WAIT_MS = 3500


def candidates(base, home_html):
    dom = V.site_dom(base)
    links = PD.links_of(home_html, base)
    price_pages = [h for h, t in links if PD.PRICE_WORDS.search(t) and PD.same_site(h, dom)]
    cat_pages = [h for h, t in links if PD.CAT_WORDS.search(t) and PD.same_site(h, dom)]
    j = lambda p: urllib.parse.urljoin(base + "/", p.lstrip("/"))
    cand = [j(p) for p in REGION_PROBE] + price_pages + [j(p) for p in GEN_PROBE] + cat_pages
    seen = set()
    return [u for u in cand if PD.same_site(u, dom) and not (u in seen or seen.add(u))][:8]


def render(page, url):
    page.goto(url, timeout=35000, wait_until="domcontentloaded")
    page.wait_for_timeout(WAIT_MS)
    return page.content()


def dl(page, url, dest):
    """Скачивание через контекст браузера (общие куки/регион)."""
    resp = page.context.request.get(PD.enc_url(url), timeout=45000)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status}")
    dest.write_bytes(resp.body())
    return dest.stat().st_size


def collect(page, r):
    inn = (r.get("ИНН") or "").strip()
    name = r.get("Поставщик") or r.get("Название", "")
    base = PD.norm_base(r.get("Сайт"))
    res = {"ИНН": inn, "Поставщик": name, "Сайт": base,
           "Тип": "нет", "URL прайса": "", "Файлы": "", "Заметка": "браузер"}
    if not base:
        res["Тип"] = "нет сайта"
        return res
    try:
        home = render(page, base)
    except Exception as e:
        res["Тип"] = "недоступен"
        res["Заметка"] = "браузер: " + str(e)[:50]
        return res

    dom = V.site_dom(base)
    files = []
    best_url, best_px, best_html = "", 0, ""
    for u in candidates(base, home):
        try:
            html = render(page, u)
        except Exception:
            continue
        cf = [(h, t) for h, t in PD.links_of(html, u)
              if PD.FILE_RE.search(h) and PD.same_site(h, dom) and not PD.NOTPRICE.search(h + " " + t)]
        files += cf
        px = PD.price_hits(html)
        if px > best_px:
            best_url, best_px, best_html = u, px, html
        time.sleep(random.uniform(0.8, 1.8))
        if files and best_px >= 5:
            break

    # приоритет прайс-именам, дедуп по url
    priceish = [ft for ft in files if PD.PRICEISH.search(ft[0] + " " + ft[1])]
    order = priceish or files
    seen, uniq = set(), []
    for h, t in order:
        if h not in seen:
            seen.add(h)
            uniq.append((h, t))

    folder = OUT / (inn or __import__("re").sub(r"\W+", "_", name)[:30])
    saved = []
    if uniq:
        folder.mkdir(parents=True, exist_ok=True)
        for h, t in uniq[:8]:
            try:
                time.sleep(random.uniform(0.6, 1.5))
                dest = folder / PD.safe_name(h)
                dl(page, h, dest)
                saved.append(str(dest.relative_to(BAZA)).replace("\\", "/"))
            except Exception as e:
                res["Заметка"] += f"; fail {PD.safe_name(h)}:{str(e)[:22]}"
        res["Тип"] = "файл" if saved else "файл?"
        res["URL прайса"] = uniq[0][0]
        res["Файлы"] = " | ".join(saved)
    elif best_url and best_px >= 5:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "price_page.html").write_text(best_html, encoding="utf-8", errors="ignore")
        saved.append(str((folder / "price_page.html").relative_to(BAZA)).replace("\\", "/"))
        res["Тип"] = "каталог"
        res["URL прайса"] = best_url
        res["Файлы"] = " | ".join(saved)
        res["Заметка"] = f"браузер: цен на странице ~{best_px}"
    elif best_url:
        res["Тип"] = "каталог?"
        res["URL прайса"] = best_url
        res["Заметка"] = "браузер: страница есть, цен/файлов не нашли"
    else:
        res["Тип"] = "нет"
        res["Заметка"] = "браузер: прайс не найден"
    return res


def load_manifest():
    if not MANIFEST.exists():
        return []
    return list(csv.DictReader(io.open(MANIFEST, encoding="utf-8-sig"), delimiter=";"))


def pick(args):
    rows = load_manifest()
    if args.inn:
        want = set(args.inn)
        return [r for r in rows if (r.get("ИНН") or "").strip() in want]
    # по умолчанию — то, что fetch не добрал: каталог/каталог?/нет/недоступен
    todo = {"каталог", "каталог?", "нет", "недоступен", "файл?"}
    rows = [r for r in rows if (r.get("Тип") or "").strip() in todo and (r.get("Сайт") or "").strip()]
    return rows[:args.limit] if args.limit else rows


def save_manifest(rows_by_inn):
    rows = load_manifest()
    cols = ["ИНН", "Поставщик", "Сайт", "Тип", "URL прайса", "Файлы", "Заметка"]
    for r in rows:
        upd = rows_by_inn.get((r.get("ИНН") or "").strip())
        if upd:
            r.update(upd)
    with io.open(MANIFEST, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", nargs="*", default=[])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--headful", action="store_true", help="показать окно браузера")
    args = ap.parse_args()

    rows = pick(args)
    if not rows:
        print("Нечего собирать (пуст манифест или фильтр). Сначала прогони price_discovery.py.")
        return
    print(f"Браузерный сбор: {len(rows)} поставщиков\n")
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headful)
        ctx = browser.new_context(
            user_agent=V.UA, locale="ru-RU",
            viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        for i, r in enumerate(rows, 1):
            res = collect(page, r)
            results[(res["ИНН"] or "").strip()] = {k: res[k] for k in
                                                   ("Тип", "URL прайса", "Файлы", "Заметка")}
            print(f"[{i}/{len(rows)}] {res['Тип']:10} {res['Поставщик'][:30]:32} "
                  f"{(res['Файлы'] or res['URL прайса'] or res['Заметка'])[:56]}", flush=True)
            time.sleep(random.uniform(2.0, 4.0))
        browser.close()

    save_manifest(results)
    print("\nИтог по типам:", dict(Counter(v["Тип"] for v in results.values())))
    print("Манифест обновлён:", MANIFEST)


if __name__ == "__main__":
    main()
