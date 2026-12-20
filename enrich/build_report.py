# -*- coding: utf-8 -*-
"""Отчёт по прогону воронки: voronka_<город>.csv → <город>.xlsx.

Листы: Сводка (счётчики формулами) / Поставщики (сорт. по выручке) /
Кандидаты / Перекупы / Архив реестра. Скрытый лист «Данные» держит все строки
для COUNTIF-сводки.

    py -3 build_report.py voronka_новосибирск.csv novosibirsk.xlsx
"""
import csv
import sys
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

SHOW = ["Вердикт", "Название", "Источник", "Почему", "ИНН", "Статус",
        "Выручка, млн", "Штат", "Е-Металл", "23met", "В скелете 46.72",
        "ОКВЭДов", "Непроф.%", "Точек", "Тёзок", "Адреса", "Сайт",
        "Телефоны", "E-mail (сайт)", "Руководитель"]
WIDTHS = {"Название": 34, "Почему": 46, "Адреса": 40, "Сайт": 26,
          "Телефоны": 30, "E-mail (сайт)": 26, "Руководитель": 28,
          "Источник": 12, "Статус": 11, "Вердикт": 18}

HFILL = PatternFill("solid", fgColor="1F3864")
HFONT = Font(name="Arial", bold=True, color="FFFFFF", size=10)
BASE = Font(name="Arial", size=10)
TITLE = Font(name="Arial", bold=True, size=14)
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
VERD_FILL = {
    "поставщик": PatternFill("solid", fgColor="E2EFDA"),
    "кандидат": PatternFill("solid", fgColor="FFF2CC"),
    "перекуп?": PatternFill("solid", fgColor="FCE4D6"),
    "реестр: не подтверждён": PatternFill("solid", fgColor="F2F2F2"),
}


def num(s):
    try:
        return float(str(s).replace(" ", "").replace(",", "."))
    except (ValueError, TypeError):
        return -1.0


def sheet_rows(ws, rows, title_fill=None):
    ws.append(SHOW)
    for ci, h in enumerate(SHOW, 1):
        c = ws.cell(1, ci)
        c.font, c.fill, c.alignment, c.border = HFONT, HFILL, Alignment(vertical="center", wrap_text=True), BORDER
        ws.column_dimensions[get_column_letter(ci)].width = WIDTHS.get(h, 14)
    for r in rows:
        vals = []
        for h in SHOW:
            v = r.get(h, "")
            if h in ("Выручка, млн", "Штат", "ОКВЭДов", "Точек", "Тёзок") and v not in ("", None):
                v = num(v) if h == "Выручка, млн" else (int(v) if str(v).isdigit() else v)
            vals.append(v)
        ws.append(vals)
        ri = ws.max_row
        fill = VERD_FILL.get(r.get("Вердикт", ""))
        for ci in range(1, len(SHOW) + 1):
            cell = ws.cell(ri, ci)
            cell.font, cell.border = BASE, BORDER
            if fill and ci == 1:
                cell.fill = fill
            if SHOW[ci - 1] == "Выручка, млн" and isinstance(cell.value, float) and cell.value >= 0:
                cell.number_format = "#,##0"
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(SHOW))}{ws.max_row}"


def main():
    src, out = sys.argv[1], sys.argv[2]
    with open(src, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    city = (rows[0].get("Город") if rows else "") or "город"

    def by(v):
        rs = [r for r in rows if r.get("Вердикт") == v]
        return sorted(rs, key=lambda r: -num(r.get("Выручка, млн")))

    postav, kand = by("поставщик"), by("кандидат")
    perekup = by("перекуп?")
    arhiv = [r for r in rows if r.get("Вердикт") == "реестр: не подтверждён"]

    wb = Workbook()
    sv = wb.active
    sv.title = "Сводка"

    # скрытый лист «Данные» — источник для COUNTIF
    data = wb.create_sheet("Данные")
    data.append(["Вердикт", "Название", "ИНН", "Город"])
    for r in rows:
        data.append([r.get("Вердикт", ""), r.get("Название", ""), r.get("ИНН", ""), r.get("Город", "")])
    data.sheet_state = "hidden"

    sv["A1"] = f"База поставщиков металлопроката — {city}"
    sv["A1"].font = TITLE
    sv["A3"] = "Класс"
    sv["B3"] = "Кол-во"
    for c in ("A3", "B3"):
        sv[c].font, sv[c].fill = HFONT, HFILL
    order = [("Поставщики (склады, цель)", "поставщик"),
             ("Кандидаты (на доразметку)", "кандидат"),
             ("Перекупы (сохранены, флаг)", "перекуп?"),
             ("Архив реестра (не подтв.)", "реестр: не подтверждён"),
             ("Отсев (не профиль)", "не то")]
    ri = 4
    for label, verd in order:
        sv[f"A{ri}"] = label
        sv[f"B{ri}"] = f'=COUNTIF(Данные!$A:$A,"{verd}")'
        sv[f"A{ri}"].font = BASE
        sv[f"B{ri}"].font = BASE
        ri += 1
    sv[f"A{ri}"] = "Всего строк"
    sv[f"B{ri}"] = "=COUNTA(Данные!$A:$A)-1"
    sv[f"A{ri}"].font = Font(name="Arial", bold=True)
    sv[f"B{ri}"].font = Font(name="Arial", bold=True)
    sv.column_dimensions["A"].width = 34
    sv.column_dimensions["B"].width = 12
    sv[f"A{ri+2}"] = ("Финслой активен: штат>5→склад, оборотка<50млн→перекуп, выручка≥1млрд→поставщик. "
                      "Метки заказчика — высший закон (см. rules.md).")
    sv[f"A{ri+2}"].font = Font(name="Arial", italic=True, size=9, color="808080")

    sheet_rows(wb.create_sheet("Поставщики"), postav)
    sheet_rows(wb.create_sheet("Кандидаты"), kand)
    sheet_rows(wb.create_sheet("Перекупы"), perekup)
    sheet_rows(wb.create_sheet("Архив реестра"), arhiv)

    wb.save(out)
    print(f"Готово: {out} | поставщиков {len(postav)}, кандидатов {len(kand)}, "
          f"перекупов {len(perekup)}, архив {len(arhiv)}")


if __name__ == "__main__":
    main()
