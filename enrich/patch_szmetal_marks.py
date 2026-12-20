#!/usr/bin/env python3
"""Севзапметалл, alum.xlsx: марка АД31Т у анодированного профиля указана
в заголовке секции («ТРУБА ПРОФИЛЬНАЯ анодиров.», «ПОЛОСА АНОДИР. АД31Т»),
а не в строке товара — парсер её терял, в CSV уходили пустые «Марка».

Лист «АНОДИР_ПРОФИЛЬ» весь АД31Т: каждая секция, где марка названа явно
(«ПОЛОСА АНОДИР. АД31Т», «ТАВР анодир. АД31Т», «труба круглая анод. АД31Т»),
называет именно её. Поэтому строкам анодированного профиля без марки —
их наименования начинаются с цвета анодировки «б/цвет С.», «золото З.»,
«бронза Б.» — проставляем Марка=АД31Т.

Пороги («без покрытия»), рифлёные листы («Квинтет»), проволока, пластиковые
заглушки и фиксаторы марки в файле не имеют — их не трогаем.

Запуск (из папки enrich):  py -3 patch_szmetal_marks.py
Скрипт идемпотентен: уже заполненные марки не перезаписывает.
"""
import csv, io, re, sys
from pathlib import Path

try:
    import voronka as V
    BAZA = V.BAZA_DIR
except Exception:
    BAZA = Path(__file__).resolve().parent / "baza"

ANOD = re.compile(r"^(б/цвет\s+С\.|золото\s+З\.|бронза\s+Б\.)", re.I)
MARK = "АД31Т"


def patch(path):
    rows = list(csv.reader(io.open(path, encoding="utf-8-sig"), delimiter=";"))
    head, body = rows[0], rows[1:]
    i_name = head.index("rawName") if "rawName" in head else head.index("Наименование")
    i_mark, i_file = head.index("Марка"), head.index("Файл")
    n = 0
    for r in body:
        if len(r) <= max(i_name, i_mark, i_file):
            continue
        if "alum.xlsx" in r[i_file] and not r[i_mark].strip() \
                and ANOD.match(r[i_name].strip()):
            r[i_mark] = MARK
            n += 1
    if n:
        with io.open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
            w.writerows([head] + body)
    print(f"{path.name}: проставлено марок {MARK}: {n}")


if __name__ == "__main__":
    for fname in ("prices_items.csv", "prices_items_llm.csv", "prices_export.csv"):
        p = BAZA / fname
        if p.exists():
            patch(p)
