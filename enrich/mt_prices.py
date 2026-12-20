#!/usr/bin/env python3
"""
Металлоторг (metallotorg.ru) — адаптер прайса.

У Металлоторга есть Excel-эндпоинт: /excel-index.php отдаёт ОДНИМ запросом
полный прайс сети (~37 тыс. строк) со ВСЕМИ филиалами — колонка «Филиал».
Колонки: Металл | Размер | Длина | Прочее (ГОСТ) | Вес 1 шт | На складе (т) |
Цена 1 шт | Цена <5т | Цена 5-15т | Цена >15т | Филиал.

Базовая цена — «Цена < 5 т.» (мелкооптовый порог, как «от 1т» у mc.ru).
Город склада кладём в строку («ГородСклада») — export подхватывает из строки.

Запуск (из папки enrich):
  py -3 mt_prices.py            # скачать + разобрать → baza/prices/3625015817/mt_price.csv
  py -3 mt_prices.py --no-dl    # разобрать уже скачанный xlsx
"""
import io, re, sys
from pathlib import Path

import openpyxl
import requests

import voronka as V
import parse_prices as PP

INN = "3625015817"          # ООО "МЕТАЛЛОТОРГ" (головной, СПб)
SUPPLIER = "Металлоторг"
URL = "https://metallotorg.ru/excel-index.php?cat=&fil=0&nm=&razm="
OUTDIR = V.BAZA_DIR / "prices" / INN
XLSX = OUTDIR / "metallotorg_price.xlsx"
OUT_CSV = OUTDIR / "mt_price.csv"

UA = {"User-Agent": V.UA, "Accept-Language": "ru"}


def to_num(s):
    """'56 400' / '56400' / '116522.54' → float; пусто → None."""
    if s is None:
        return None
    t = re.sub(r"[\s\u00a0]", "", str(s)).replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


def main():
    no_dl = "--no-dl" in sys.argv
    OUTDIR.mkdir(parents=True, exist_ok=True)

    if not no_dl:
        print("скачиваю", URL)
        r = requests.get(URL, headers=UA, timeout=120, verify=False)
        r.raise_for_status()
        XLSX.write_bytes(r.content)
        print(f"  {len(r.content) // 1024} КБ -> {XLSX.name}")

    wb = openpyxl.load_workbook(XLSX, read_only=True)
    ws = wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    hdr = [str(c).strip() if c else "" for c in next(it)]
    print("шапка:", hdr)
    ci = {name: hdr.index(name) for name in
          ("Металл", "Размер", "Длина", "Прочее", "Цена < 5 т.", "Филиал")}

    rows, skipped = [], 0
    for r in it:
        metal = str(r[ci["Металл"]] or "").strip()
        size = str(r[ci["Размер"]] or "").strip().rstrip(".")
        length = str(r[ci["Длина"]] or "").strip()
        misc = str(r[ci["Прочее"]] or "").strip()
        city = str(r[ci["Филиал"]] or "").strip()
        price = to_num(r[ci["Цена < 5 т."]])
        if not metal or not price:
            skipped += 1
            continue
        # Длина: числовая («11,7») — как есть; «бухта_Промсорт-Урал» — производитель
        parts = [metal, size]
        if length:
            parts.append(f"L={length}" if re.match(r"^[\d.,]+$", length)
                         else length.replace("_", " "))
        if misc:
            parts.append(misc)
        raw = " ".join(p for p in parts if p)
        n = len(rows)
        PP.emit_row(rows, INN, SUPPLIER, "mt_price", raw, price, size=size, unit="тонна")
        if len(rows) > n and city:
            rows[-1]["ГородСклада"] = city
    wb.close()

    import csv
    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена", "Ед",
            "Цена2", "Ед2", "Вес1м", "Происхождение", "ГородСклада"]
    with io.open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    cities = Counter(r.get("ГородСклада", "") for r in rows)
    print(f"\nпозиций: {len(rows)} (пропущено без цены/имени: {skipped})")
    print(f"филиалов: {len(cities)} | топ: {cities.most_common(8)}")
    print("->", OUT_CSV)


if __name__ == "__main__":
    main()
