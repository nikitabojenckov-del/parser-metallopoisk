#!/usr/bin/env python3
"""
Глубокий обход онлайн-каталогов: BFS по страницам каталога в пределах домена.

Стартуем со страницы каталога из манифеста, идём по ссылкам-категориям
(приоритет — сортаментные слова: арматура, труба, лист…), рендерим каждую
страницу в Chromium. Страницы, где нашлось ≥ --min-prices цен («…руб/₽»),
сохраняем в baza/prices/<ИНН>/cat_NN.html и прописываем в манифест —
дальше их забирает llm_batch.

Состояние (очередь, посещённые) — в baza/prices/<ИНН>/crawl_state.json,
обрыв ничего не теряет: повторный запуск продолжит.

Запуск (из папки enrich):
  py -3 catalog_crawl.py --inn 7810611258 --max-pages 30
  py -3 catalog_crawl.py --inn 7802915100 --max-pages 40 --max-seconds 250
"""
import argparse, csv, io, json, re, sys, time
from pathlib import Path
from urllib.parse import urljoin, urlparse, urldefrag, unquote
from stateio import atomic_json_dump

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
PRICES = BAZA / "prices"
MANIFEST = BAZA / "prices_manifest.csv"

# Приоритет очереди: сортамент в тексте ссылки или в href.
GOOD_LINK = re.compile(
    r"(?i)(арматур|балк|брус|квадрат|круг|катанк|лист|полос|проволок|"
    r"угол(ок|ки)?\b|швеллер|шестигранник|труб|профнастил|профлист|рулон|"
    r"фланц|отвод|переход|тавр|двутавр|шпунт|рельс|шин[аы]\b|сетк|"
    r"armatur|balka|kvadrat|krug|list|polosa|provolok|ugol|shveler|"
    r"shestigran|trub|profna|profli|rulon|flanec|otvod|catalog|product)")
BAD_LINK = re.compile(
    r"(?i)(login|register|cart|basket|order|compare|favorite|search|"
    r"filter|auth|mailto:|tel:|javascript:|#popup|whatsapp|telegram|"
    r"vakansi|otzyv|blog|news|o-kompanii|about|contact|dostavka|oplata|"
    r"politic|soglas|rekvizit)")
# Цена — от 3 значимых цифр, исключая заглушки «0 руб.» / «по запросу».
PRICE_RE = re.compile(r"(?<![\d.,])(?!0(?:[.,]0+)?\s*(?:руб|₽))"
                      r"\d{3}[\d\s]{0,8}(?:[.,]\d+)?\s*(?:руб|₽)")


def page_prices(html):
    return len(PRICE_RE.findall(html))


def crawl(inn, start_url, max_pages, max_seconds, min_prices, timeout_s):
    from playwright.sync_api import sync_playwright
    from bs4 import BeautifulSoup

    out_dir = PRICES / inn
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = out_dir / "crawl_state.json"
    state = json.load(open(state_path, encoding="utf-8")) \
        if state_path.exists() else {"queue": [], "seen": [], "saved": []}
    if not state["queue"] and not state["seen"]:
        state["queue"] = [[0, start_url]]
    seen = set(state["seen"])
    saved = state["saved"]
    dom = urlparse(start_url).netloc.replace("www.", "")
    t_start = time.time()
    pages_done = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0 Safari/537.36",
                viewport={"width": 1400, "height": 900},
                locale="ru-RU", ignore_https_errors=True)
            page = ctx.new_page()

            while state["queue"] and pages_done < max_pages:
                if time.time() - t_start > max_seconds:
                    print("  … стоп по таймеру, очередь сохранена")
                    break
                state["queue"].sort(key=lambda x: x[0])
                _, url = state["queue"].pop(0)
                url = urldefrag(url)[0]
                if url in seen:
                    continue
                seen.add(url)
                try:
                    page.goto(url, timeout=timeout_s * 1000,
                              wait_until="domcontentloaded")
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except Exception:
                        pass
                    for _ in range(3):  # ленивая подгрузка
                        page.mouse.wheel(0, 3000)
                        page.wait_for_timeout(500)
                    # «Загрузить ещё»: каталоги с кнопкой-догрузкой вместо
                    # страниц. Жмём до 12 раз, пока кнопка видна.
                    for _ in range(12):
                        btn = page.query_selector(
                            "text=/загрузить ещ|показать ещ|load more/i")
                        if not btn:
                            break
                        try:
                            btn.click(timeout=2000)
                            page.wait_for_timeout(1500)
                        except Exception:
                            break
                    html = page.content()
                    links = page.eval_on_selector_all(
                        "a[href]",
                        "els => els.map(e => ({href: e.href, "
                        "text: (e.textContent||'').trim()}))")
                except Exception as e:
                    print(f"  ! {url[:70]}: {type(e).__name__}")
                    continue
                pages_done += 1
                n = page_prices(html)
                mark = ""
                if n >= min_prices:
                    fname = f"cat_{len(saved)+1:02d}.html"
                    (out_dir / fname).write_text(html, encoding="utf-8")
                    saved.append({"file": f"prices/{inn}/{fname}",
                                  "url": url, "prices": n})
                    mark = f"  ← СОХРАНЁН ({n} цен)"
                print(f"  [{pages_done}] {url[len('https://')+8 if url.startswith('https') else 0:][:75]}"
                      f" · цен {n}{mark}")
                # пополняем очередь
                for l in links:
                    href, text = (l.get("href") or "").strip(), \
                                 (l.get("text") or "").strip()
                    if not href or BAD_LINK.search(href):
                        continue
                    href = urldefrag(urljoin(url, href))[0]
                    hd = urlparse(href).netloc.replace("www.", "")
                    if hd != dom or href in seen:
                        continue
                    if any(href == q[1] for q in state["queue"]):
                        continue
                    prio = 0 if GOOD_LINK.search(text + " " + unquote(href)) else 5
                    if prio == 0 or len(state["queue"]) < 300:
                        state["queue"].append([prio, href])
                # состояние — после каждой страницы
                state["seen"] = sorted(seen)
                atomic_json_dump(state, state_path, indent=1)
        finally:
            browser.close()
    return saved, pages_done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", required=True)
    ap.add_argument("--max-pages", type=int, default=30)
    ap.add_argument("--max-seconds", type=int, default=250)
    ap.add_argument("--min-prices", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args()

    rows = [r for r in csv.DictReader(open(MANIFEST, encoding="utf-8-sig"),
                                      delimiter=";")]
    row = next((r for r in rows if r["ИНН"] == args.inn), None)
    if not row:
        sys.exit(f"ИНН {args.inn} нет в манифесте")
    start_url = row["URL прайса"] or row["Сайт"]
    print(f"{row['Поставщик']} · старт {start_url}")

    saved, pages_done = crawl(args.inn, start_url, args.max_pages,
                              args.max_seconds, args.min_prices, args.timeout)
    print(f"\nСтраниц обойдено: {pages_done}, с ценами сохранено: {len(saved)}")
    if saved:
        files = [s["file"] for s in saved]
        row["Тип"] = "каталог"
        row["Файлы"] = " | ".join(files)
        row["Заметка"] = f"глубокий обход, {len(saved)} стр. с ценами"
        cols = ["ИНН", "Поставщик", "Сайт", "Тип", "URL прайса", "Файлы",
                "Заметка"]
        with io.open(MANIFEST, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
            w.writeheader()
            w.writerows(rows)
        print("Манифест обновлён → llm_batch заберёт страницы")


if __name__ == "__main__":
    main()
