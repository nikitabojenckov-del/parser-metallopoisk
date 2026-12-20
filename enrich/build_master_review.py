# -*- coding: utf-8 -*-
"""Обзор мастер-базы для ручной ревизии: postavshiki_master.csv → master_review.xlsx.

Лист «Сводка» (города × классы) + лист «Все» с фильтрами и пустой колонкой
«Правка» — пометь в ней правильный класс, пришли обратно, оформлю метками.

    py -3 build_master_review.py baza/postavshiki_master.csv master_review.xlsx
"""
import csv
import sys
from collections import Counter, defaultdict
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

SHOW = ["Правка", "Вердикт", "Завод", "Название", "Город", "Источник", "Почему", "ИНН",
        "Статус", "Выручка, млн", "Штат", "Е-Металл", "23met", "Точек",
        "Города сети", "Сайт", "Телефоны", "Руководитель"]
WIDTHS = {"Правка": 14, "Завод": 8, "Название": 34, "Почему": 44, "Города сети": 34,
          "Сайт": 24, "Телефоны": 26, "Руководитель": 26, "Вердикт": 12, "Город": 16}


def is_zavod(r):
    ok = (r.get("Осн.ОКВЭД") or "").strip()
    return "да" if ok.startswith("24.") or "завод" in (r.get("Почему") or "").lower() else ""
HFILL = PatternFill("solid", fgColor="1F3864")
HFONT = Font(name="Arial", bold=True, color="FFFFFF", size=10)
PRAV = PatternFill("solid", fgColor="FFF2CC")   # колонка «Правка» — жёлтая, редактируемая
BASE = Font(name="Arial", size=10)
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
VFILL = {"поставщик": "E2EFDA", "кандидат": "FFF2CC", "перекуп?": "FCE4D6", "обработка": "DEEAF6"}


def num(s):
    try:
        return float(str(s).replace(" ", "").replace(",", "."))
    except (ValueError, TypeError):
        return -1.0


def main():
    src, out = sys.argv[1], sys.argv[2]
    with open(src, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    order = {"поставщик": 0, "кандидат": 1, "перекуп?": 2, "обработка": 3}
    rows.sort(key=lambda r: (r.get("Город") or "я", order.get(r.get("Вердикт"), 9),
                             -num(r.get("Выручка, млн"))))

    wb = Workbook()
    sv = wb.active
    sv.title = "Сводка"
    sv["A1"] = "Мастер-база поставщиков — обзор для ревизии"
    sv["A1"].font = Font(name="Arial", bold=True, size=14)
    piv = defaultdict(Counter)
    for r in rows:
        piv[r.get("Город") or "—"][r.get("Вердикт") or "—"] += 1
    classes = ["поставщик", "кандидат", "перекуп?", "обработка"]
    sv.append([])
    hdr = ["Город"] + classes + ["Всего"]
    sv.append(hdr)
    for ci in range(1, len(hdr) + 1):
        cell = sv.cell(3, ci)
        cell.font, cell.fill = HFONT, HFILL
    for city in sorted(piv, key=lambda c: -sum(piv[c].values())):
        cnt = piv[city]
        sv.append([city] + [cnt.get(k, 0) for k in classes] + [sum(cnt.values())])
    sv.column_dimensions["A"].width = 22
    for col in "BCDEF":
        sv.column_dimensions[col].width = 12
    sv.freeze_panes = "A4"

    ws = wb.create_sheet("Все")
    ws.append(SHOW)
    for ci, h in enumerate(SHOW, 1):
        cell = ws.cell(1, ci)
        cell.font, cell.fill = HFONT, HFILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(ci)].width = WIDTHS.get(h, 13)
    for r in rows:
        vals = []
        for h in SHOW:
            if h == "Правка":
                vals.append("")
            elif h == "Завод":
                vals.append(is_zavod(r))
            elif h == "Выручка, млн":
                v = num(r.get(h))
                vals.append(v if v >= 0 else "")
            else:
                vals.append(r.get(h, ""))
        ws.append(vals)
        ri = ws.max_row
        for ci in range(1, len(SHOW) + 1):
            cell = ws.cell(ri, ci)
            cell.font, cell.border = BASE, BORDER
            if ci == 1:
                cell.fill = PRAV
            if SHOW[ci - 1] == "Вердикт":
                hex_ = VFILL.get(r.get("Вердикт", ""))
                if hex_:
                    cell.fill = PatternFill("solid", fgColor=hex_)
            if SHOW[ci - 1] == "Выручка, млн" and isinstance(cell.value, float):
                cell.number_format = "#,##0"
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(SHOW))}{ws.max_row}"

    # легенда
    lg = ws.max_row + 2
    ws.cell(lg, 2, "Как править: впиши в жёлтую колонку «Правка» правильный класс "
                   "(поставщик / кандидат / перекуп / обработка / не то) и пришли файл — оформлю метками.")
    ws.cell(lg, 2).font = Font(name="Arial", italic=True, size=9, color="808080")

    wb.save(out)
    print(f"Готово: {out} | строк {len(rows)}, городов {len(piv)}")


if __name__ == "__main__":
    main()
