#!/usr/bin/env python3
"""
Рендер онлайн-каталогов (JS-сайты) через headless Chromium (Playwright).

Для строк манифеста с типом «каталог?» открывает URL прайса в настоящем
браузере, ждёт отрисовки, прокручивает страницу вниз (подгрузка ленивых
блоков), сохраняет итоговый HTML в baza/prices/<ИНН>/catalog.html и
обновляет манифест: тип → «каталог», файл → сохранённый путь.

Запуск (из папки enrich):
  py -3 catalog_fetch.py                      # все «каталог?» из манифеста
  py -3 catalog_fetch.py --inn 7842068482     # одна компания
  py -3 catalog_fetch.py --timeout 45         # дольше ждать тяжёлые сайты
"""
import argparse, csv, io, re, sys, time
from pathlib import Path

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"
PRICES = BAZA / "prices"
MANIFEST = BAZA / "prices_manifest.csv"

PRICEISH = re.compile(r"(?<![\d.,])(?!0(?:[.,]0+)?\s*(?:руб|₽))"
                      r"\d{3}[\d\s]{0,8}(?:[.,]\d+)?\s*(?:руб|₽)")


def render(url, timeout_s):
    """Открыть страницу в Chromium, вернуть (html, title)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0 Safari/537.36",
                viewport={"width": 1400, "height": 900},
                locale="ru-RU",
                ignore_https_errors=True)
            page = ctx.new_page()
            page.goto(url, timeout=timeout_s * 1000, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            # Прокрутка вниз: многие каталоги подгружают товары лениво.
            for _ in range(6):
                page.mouse.wheel(0, 3000)
                page.wait_for_timeout(700)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            # Ссылки на файлы, видимые только после рендера (JS-каталоги
            # часто прячут «Скачать прайс» за скриптами).
            links = page.eval_on_selector_all(
                "a[href]",
                "els => els.map(e => ({href: e.href, text: (e.textContent||'').trim()}))")
            return page.content(), page.title(), links
        finally:
            browser.close()


FILE_HREF = re.compile(r"(?i)\.(xlsx?|pdf|csv|docs?|zip)(?:[?#]|$)")
FILE_TEXT = re.compile(r"(?i)прайс|price|скачать|расценк")
# Служебные документы, которые не являются прайсом никогда.
FILE_SKIP = re.compile(r"(?i)politic|politik|policy|конфиденц|oferta|оферт|"
                       r"согласи|uslov|услови|rekvizit|реквизит|so_ut|соут")
# Google-таблицы/документы в режиме export — это тоже файл прайса.
GFILE = re.compile(r"(?i)docs\.google\.com/(spreadsheets|document)/.*/export")


def pick_file_links(links, page_url):
    """Из ссылок страницы выбрать кандидатов в прайс-файлы."""
    out, seen = [], set()
    for l in links:
        href = (l.get("href") or "").strip()
        if not href or href in seen:
            continue
        text = l.get("text") or ""
        if FILE_SKIP.search(href) or FILE_SKIP.search(text):
            continue
        if (FILE_HREF.search(href) or GFILE.search(href)
                or (FILE_TEXT.search(text) and FILE_TEXT.search(href))):
            seen.add(href)
            # Google-export без формата → просим xlsx явно.
            if GFILE.search(href) and "format=" not in href:
                href += ("&" if "?" in href else "?") + "format=xlsx"
            out.append(href)
    return out


def download(url, dest, timeout_s):
    import requests
    r = requests.get(url, timeout=timeout_s, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/126.0 Safari/537.36"})
    r.raise_for_status()
    if len(r.content) < 200:
        raise ValueError(f"подозрительно маленький файл ({len(r.content)} б)")
    dest.write_bytes(r.content)
    return len(r.content)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inn", nargs="*", default=None)
    ap.add_argument("--timeout", type=int, default=35)
    args = ap.parse_args()

    rows = [r for r in csv.DictReader(open(MANIFEST, encoding="utf-8-sig"),
                                      delimiter=";")]
    todo = [r for r in rows if r["Тип"] == "каталог?"
            and (not args.inn or r["ИНН"] in args.inn)]
    if not todo:
        print("Нет строк «каталог?» к обработке")
        return
    print(f"К рендеру: {len(todo)}")

    for r in todo:
        inn, url = r["ИНН"], r["URL прайса"]
        print(f"\n{r['Поставщик']} · {url}")
        t0 = time.time()
        try:
            html, title, links = render(url, args.timeout)
        except Exception as e:
            print(f"  ! не открылось: {type(e).__name__}: {str(e)[:120]}")
            r["Заметка"] = f"рендер не удался: {str(e)[:80]}"
            continue
        out_dir = PRICES / inn
        out_dir.mkdir(parents=True, exist_ok=True)
        # 1) На странице нашлись файлы прайса — скачиваем и переводим строку
        #    в канал «файл» (это надёжнее, чем разбор страницы).
        file_links = pick_file_links(links, url)
        saved = []
        for fl in file_links[:4]:
            name = fl.split("?")[0].rstrip("/").rsplit("/", 1)[-1] or "file"
            from urllib.parse import unquote
            name = unquote(name)[:120]
            if "." not in name:  # ссылка вида .../export — даём нормальное имя
                name = "price_googlesheet.xlsx" if "google" in fl \
                    else name + ".bin"
            try:
                n = download(fl, out_dir / name, args.timeout)
                saved.append(f"prices/{inn}/{name}")
                print(f"  + файл {name} ({n//1024} КБ)")
            except Exception as e:
                print(f"  ! файл {name}: {str(e)[:80]}")
        if saved:
            r["Тип"] = "файл"
            r["Файлы"] = " | ".join(saved)
            r["Заметка"] = "файл найден рендером каталога"
        else:
            # 2) Файлов нет — сохраняем отрендеренную страницу как есть.
            out = out_dir / "catalog.html"
            out.write_text(html, encoding="utf-8")
            n_prices = len(PRICEISH.findall(html))
            print(f"  {len(html)//1024} КБ, цен вида «руб/₽»: {n_prices}, "
                  f"{time.time()-t0:.0f} с · «{title[:60]}»")
            r["Тип"] = "каталог"
            r["Файлы"] = f"prices/{inn}/catalog.html"
            r["Заметка"] = f"рендер Chromium, цен ~{n_prices}"
        # Манифест сохраняем после каждой строки — обрыв ничего не теряет.
        cols = ["ИНН", "Поставщик", "Сайт", "Тип", "URL прайса", "Файлы", "Заметка"]
        with io.open(MANIFEST, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
            w.writeheader()
            w.writerows(rows)


if __name__ == "__main__":
    main()
