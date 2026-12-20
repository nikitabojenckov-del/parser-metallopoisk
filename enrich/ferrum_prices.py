#!/usr/bin/env python3
"""
Феррум (ferrum-n.ru) — адаптер прайсов сети.

У сети поддомены городов (barnaul.ferrum-n.ru, omsk.ferrum-n.ru, …),
на каждом страница /pricelist/ со ссылкой «СКАЧАТЬ ПРАЙСЛИСТ» → PDF
/upload/doc/<uuid>.pdf. PDF текстовый, мультиколоночный (3 таблицы в ряд) —
разбирается универсальным PDF-каналом parse_prices.parse_pdf (сетка слов).

Список поддоменов парсим с главной ferrum-n.ru каждый раз (могут добавиться).
Все позиции пишем на головной ИНН сети (5403020168, «Феррум» Новосибирск —
так запись одна в мастере и проходит фильтр экспорта), город — в «ГородСклада».
Юрлица городов свои (в шапке PDF), при желании смотрим там же.

Запуск (из папки enrich):
  py -3 ferrum_prices.py                 # все поддомены
  py -3 ferrum_prices.py --only barnaul  # один поддомен
"""
import io, re, sys, time
from pathlib import Path

import requests

import voronka as V
import parse_prices as PP

INN = "5403020168"            # «Феррум» Новосибирск (головная запись сети)
SUPPLIER = "Феррум"
MAIN = "https://ferrum-n.ru/"
OUTDIR = V.BAZA_DIR / "prices" / INN
OUT_CSV = OUTDIR / "ferrum_price.csv"
CACHE = OUTDIR / "ferrum_cache"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0 Safari/537.36",
      "Accept-Language": "ru"}

# поддомен -> город (для «ГородСклада»); неизвестные — сам поддомен
CITY = {"barnaul": "Барнаул", "chelyabinsk": "Челябинск",
        "habarovsk": "Хабаровск", "irkutsk": "Иркутск",
        "krasnoyarsk": "Красноярск", "novokuznetsk": "Новокузнецк",
        "omsk": "Омск", "tomsk": "Томск", "ufa": "Уфа",
        "vladivostok": "Владивосток", "novosibirsk": "Новосибирск"}


def subdomains():
    html = requests.get(MAIN, headers=UA, timeout=60, verify=False).text
    subs = sorted(set(re.findall(r"https?://([a-z0-9-]+)\.ferrum-n\.ru", html)))
    return [s for s in subs if s not in ("www",)]


def pdf_url(sub):
    html = requests.get(f"https://{sub}.ferrum-n.ru/pricelist/",
                        headers=UA, timeout=60, verify=False).text
    m = re.search(r'href="(/upload/doc/[^"]+\.pdf[^"]*)"', html, re.I)
    return ("https://" + sub + ".ferrum-n.ru" + m.group(1)) if m else None


def main():
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]
    OUTDIR.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(exist_ok=True)

    subs = subdomains()
    print(f"поддоменов: {len(subs)} — {', '.join(subs)}")
    if only:
        subs = [s for s in subs if s == only]
        if not subs:
            print("поддомен не найден:", only)
            return

    rows, stats = [], []
    for sub in subs:
        city = CITY.get(sub, sub)
        try:
            url = pdf_url(sub)
            if not url:
                print(f"  {city}: ссылка на PDF не найдена")
                continue
            r = requests.get(url, headers=UA, timeout=180, verify=False)
            r.raise_for_status()
            pdf_path = CACHE / f"ferrum_{sub}.pdf"
            pdf_path.write_bytes(r.content)
            k = len(rows)
            PP.parse_pdf(pdf_path, INN, SUPPLIER, rows)
            for row in rows[k:]:
                row["ГородСклада"] = city
            stats.append((city, len(rows) - k))
            print(f"  {city}: +{len(rows) - k} позиций "
                  f"({len(r.content) // 1024} КБ)")
        except Exception as e:
            print(f"  {city}: ОШИБКА {type(e).__name__} {str(e)[:100]}")
        time.sleep(2)

    import csv
    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена",
            "Ед", "Цена2", "Ед2", "Вес1м", "Происхождение", "ГородСклада"]
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    print(f"\nпозиций: {len(rows)} | городов: {len(stats)}")
    print("->", OUT_CSV)


if __name__ == "__main__":
    main()
