#!/usr/bin/env python3
"""
Санеста-Металл (sanesta.xlsx) — детерминированный разбор вместо LLM.

Аудит 2026-12-05: LLM-выгрузка (1016 строк в prices_items.csv) теряла марку
(58 строк) и происхождение (624 строки пустые), из-за чего реальные варианты
«Импорт»/«отеч» схлопывались в псевдодубли (249 групп имя+ед).

Структура файла: 6 листов-складов (8734, 8732, 8732_Москва, 3262/10704,
9940/9941, ТУ 14-3Р-197-2001) + «прайс на резку» (услуги, 2010 — пропускаем).
На листе 1-3 ценовых блока в строке, блок = колонки
[размер | сталь | базовая цена | флаг «Импорт»/«РМРС»]. Единица — в шапке
блока («Цена руб/м с НДС» / «Цена руб/тн с НДС»), раздел — в шапке колонки
или листа («ТРУБЫ БЕСШОВНЫЕ холоднодеформированные по ГОСТ 8734-75…»).

Выход: baza/prices/7813280396/sanesta_xlsx.csv
Запуск (из папки enrich):  py -3 sanesta_xlsx.py
"""
import csv, io, re
from pathlib import Path

import openpyxl

import voronka as V
import parse_prices as PP

INN = "7813280396"
SUPPLIER = "Санеста-Металл"
SRC = V.BAZA_DIR / "prices" / INN / "sanesta.xlsx"
OUT = V.BAZA_DIR / "prices" / INN / "sanesta_xlsx.csv"
SKIP_SHEETS = {"прайс на резку"}          # услуги резки, файл 2010 года

SIZE_RE = re.compile(
    r"^(?:Ду\s*)?\d+(?:[.,]\d+)?\s*[авп]?\s*[хx*](?!\d{2}Н)\s*\d", re.I)
MARK_RE = re.compile(
    r"^(ст\.?\s?\w+|0\dГ2С|09Г2С|[0-9]{2}Х[0-9А-ЯA-Z]+|10ХСНД|"
    r"[0-9]{2}Г2С|Ст\s?\d|AISI|08X18Н10Т|12Х18Н10Т|17Г1С|ЭИ-\d+|"
    r"[0-9]{2}Х[0-9]{2}[А-ЯA-Z]*)", re.I)
ORIGIN_RE = re.compile(r"^(Импорт|РМРС|Китай|Италия|РФ|EN\s|с\s+РТ)", re.I)
UNIT_HINT = re.compile(r"руб\s*/\s*(м|тн?|т)\b", re.I)
UNIT_CELL = {"тн": "тонна", "т": "тонна", "т.": "тонна",
             "м": "метр", "м.": "метр"}
HEADER_HINT = re.compile(r"ТРУБ|ГОСТ|ТУ\s*14", re.I)
PRICE_MIN, PRICE_MAX = 50, 3_000_000
# единица, если шапки нет: трубные позиции дешевле 20 000 ₽ — это метры,
# тонна трубы стоит 60 000+ (тонкостенные 8734 без шапки единицы, 2026-12-05)
UNIT_BY_PRICE = 20000
SPAN = 6      # ширина блока данных справа от размера


def cell_str(v):
    return re.sub(r"\s+", " ", str(v)).strip() if v is not None else ""


def to_price_any(s):
    """Цены Санесты бывают за метр (138 ₽) — PP.to_price отсекает <1000."""
    s = s.replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        v = float(s)
        return v if PRICE_MIN <= v <= 5_000_000 else None
    except ValueError:
        return None


def parse_sheet(sh, city):
    grid = [[cell_str(v) for v in row] for row in sh.iter_rows(values_only=True)]
    nrows = len(grid)
    if not nrows:
        return []
    ncols = max(len(r) for r in grid)
    grid = [r + [""] * (ncols - len(r)) for r in grid]

    def header_for(col, row):
        """Раздел для колонки: ближайший выше в самой колонке, затем по листу."""
        same_col = [grid[r][col] for r in range(row)
                    if HEADER_HINT.search(grid[r][col])]
        if same_col:
            return same_col[-1]
        sheet_wide = [grid[r][c] for r in range(row) for c in range(ncols)
                      if HEADER_HINT.search(grid[r][c])]
        return sheet_wide[-1] if sheet_wide else ""

    def unit_for(col, row, block):
        # 1) явная колонка «ед.» внутри блока
        for v in block:
            u = UNIT_CELL.get(v.lower())
            if u:
                return u
        # 2) шапка «Цена руб/…» выше по соседним колонкам
        for r in range(row - 1, -1, -1):
            for c in range(max(0, col - 1), min(ncols, col + 3)):
                m = UNIT_HINT.search(grid[r][c])
                if m:
                    return "метр" if m.group(1).lower() == "м" else "тонна"
        return ""

    rows = []
    STEEL_FULL = re.compile(r"^(0\d|\d{2})Х\d{2}Н\d{0,2}Т?$", re.I)
    for r in range(nrows):
        for c in range(ncols - 2):
            size = grid[r][c]
            mark = ""
            if SIZE_RE.match(size):
                block = grid[r][c + 1: c + 1 + SPAN]
            elif STEEL_FULL.match(size):
                # переставленная строка 9940/9941: марка, затем размер и цена
                mark = size
                nxt = next((grid[r][k] for k in range(c + 1, min(ncols, c + 4))
                            if SIZE_RE.match(grid[r][k])), "")
                if not nxt:
                    continue
                size = nxt
                block = [grid[r][k] for k in range(c + 1, min(ncols, c + 2 + SPAN))]
            else:
                continue
            price = flag = ""
            for v in block:
                if v == size:
                    continue
                if not price:
                    p = to_price_any(v)
                    if p:
                        price = p
                        continue
                if not mark and MARK_RE.match(v):
                    mark = v
                    continue
                if not flag and ORIGIN_RE.match(v):
                    flag = v
            if not price:
                continue
            unit = unit_for(c, r, block) or \
                ("метр" if price < UNIT_BY_PRICE else "тонна")
            section = header_for(c, r)
            # регистр в шапках гуляет: «ТУ 14-3р-55-2001» vs «ТУ 14-3Р-55-2001»
            section = re.sub(r"(ТУ\s*14-3)р", r"\1Р", section)
            name = f"{section} {size}".strip()
            rows.append((name, mark, size, price, unit, flag, city))
    return rows


def main():
    wb = openpyxl.load_workbook(SRC, read_only=True)
    all_rows, seen = [], set()
    for sh in wb.worksheets:
        if sh.title.strip().lower() in SKIP_SHEETS:
            print(f"лист {sh.title!r} пропущен (услуги)")
            continue
        city = "Москва" if "москва" in sh.title.lower() else "Санкт-Петербург"
        got = parse_sheet(sh, city)
        print(f"лист {sh.title!r}: {len(got)} позиций ({city})")
        all_rows += got

    out = []
    for name, mark, size, price, unit, flag, city in all_rows:
        key = (name, mark, f"{price:.2f}", unit, flag, city)
        if key in seen:
            continue
        seen.add(key)
        n0 = len(out)
        PP.emit_row(out, INN, SUPPLIER, "sanesta_xlsx", name, price,
                    mark=mark, size=size, unit=unit)
        if len(out) > n0:
            out[-1]["ГородСклада"] = city
            if flag:
                out[-1]["Происхождение"] = flag

    cols = ["ИНН", "Поставщик", "Файл", "rawName", "Марка", "Размер", "Цена",
            "Ед", "Цена2", "Ед2", "Вес1м", "Происхождение", "ГородСклада"]
    with io.open(OUT, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter=";")
        w.writeheader()
        w.writerows(out)
    from collections import Counter
    print(f"\nпозиций: {len(out)} -> {OUT}")
    print("единицы:", dict(Counter(r["Ед"] for r in out)))
    print("происхождение:", dict(Counter(r["Происхождение"] or "пусто"
                                          for r in out)))
    print("без марки:", sum(1 for r in out if not r["Марка"].strip()))
    dup = Counter((r["rawName"], r["Марка"], r["Ед"], r["Происхождение"])
                  for r in out)
    d = {k: v for k, v in dup.items() if v > 1}
    print("дубли имя+марка+ед+происх:", len(d))


if __name__ == "__main__":
    main()
