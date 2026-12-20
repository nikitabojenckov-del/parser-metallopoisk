# -*- coding: utf-8 -*-
"""Правка parse_prices.py: достановка единицы по порядку цен (GUESSUNIT).
Ничего не меняет, если хоть один якорь не найден ровно один раз."""
import sys, hashlib, io

P = sys.argv[1]
src = io.open(P, encoding="utf-8", newline="").read()
if "GUESSUNIT" in src:
    print("уже применено"); sys.exit(0)

EDITS = [
(  # 1. Counter
"import re, csv, io, sys, argparse, statistics, datetime\nfrom pathlib import Path",
"import re, csv, io, sys, argparse, statistics, datetime\nfrom collections import Counter\nfrom pathlib import Path",
),
(  # 2. справочник разрешённых файлов
'FILEUNIT = {"nerzzelezaria.xls": "шт"}',
'''FILEUNIT = {"nerzzelezaria.xls": "шт"}

# Файлы, где разрешено достанавливать единицу по порядку цен на листе
# (см. flush_page). Правило единицу выводит, а не читает, поэтому включается
# пофайлово и только после того, как файл просмотрен глазами.
#
# sanesta.xlsx: на листе 8734 три таблицы в ряд, у левой («Трубы
# тонкостенные», 6х1.0…25х2.0) подписи нет нигде. Её цены 117-815 руб.
# совпадают по порядку с соседней таблицей «Цена руб/м с НДС» (265-1224),
# а не с правой «Цена руб/тн с НДС» (199 000-299 000). Проверено вручную
# по всем 122 строкам, которые правило заполняет. Подтверждено Никитой
# 27.07.2026.
GUESSUNIT = {"sanesta.xlsx"}''',
),
(  # 3. параметр parse_grid
'''def parse_grid(pages, on_row):
    """Общий разбор таблицы по координатам ячеек — и PDF, и лист xlsx.
    page = {no, width, rows: [[ячейка…]…], bands?, grid?}.
    on_row(name, price, unit, ctx) — на каждую распознанную позицию."""''',
'''def parse_grid(pages, on_row, guess=False):
    """Общий разбор таблицы по координатам ячеек — и PDF, и лист xlsx.
    page = {no, width, rows: [[ячейка…]…], bands?, grid?}.
    on_row(name, price, unit, ctx) — на каждую распознанную позицию.
    guess — разрешить достановку единицы по порядку цен, см. flush_page."""''',
),
(  # 4. буфер страницы
"""        ucols, punit = [], ""
        blocks, own_hdr = None, False""",
"""        ucols, punit = [], ""
        blocks, own_hdr = None, False
        pageout = []""",
),
(  # 5. копим строки страницы и отдаём их через flush_page
'''                if nm:
                    on_row(nm, price, unit,
                           {"page": pno, "block": k, "section": sec, "mark": mk})''',
'''                if nm:
                    pageout.append((nm, price, unit,
                                    {"page": pno, "block": k, "section": sec,
                                     "mark": mk}))
        flush_page(pageout, on_row, guess)


def flush_page(pageout, on_row, guess):
    """Достановка единицы по порядку цен на том же листе.

    У Санесты на листе 8734 три таблицы в ряд: слева «Трубы тонкостенные»
    без подписи, в середине «Цена руб/м», справа «Цена руб/тн». Единица
    левой таблицы в файле не написана нигде, но она видна по самой цене:
    6х1.0 стоит 138 руб. — это метр, тонна на этом листе стоит 190-230
    тысяч. Берём единицу, только если цена попадает в диапазон ровно
    одной из подписанных на листе; если подходят две или ни одной —
    оставляем пусто.

    Правило единицу выводит, а не читает, поэтому включается не всюду, а
    только для файлов из GUESSUNIT — тех, что просмотрены глазами.
    """
    if guess and any(not u for _, _, u, _ in pageout):
        rng = {}
        for _, p, u, _ in pageout:
            if u:
                lo, hi = rng.get(u, (p, p))
                rng[u] = (min(lo, p), max(hi, p))
        for i, (nm, p, u, ctx) in enumerate(pageout):
            if u:
                continue
            fit = [k for k, (lo, hi) in rng.items() if lo / 3 <= p <= hi * 3]
            if len(fit) == 1:
                pageout[i] = (nm, p, fit[0], dict(ctx, unit_guess=True))
    for nm, p, u, ctx in pageout:
        on_row(nm, p, u, ctx)''',
),
(  # 6. включение по имени файла + строка в отчёт
'''def parse_spreadsheet(path, inn, supplier, rows):
    def on_row(name, price, unit, ctx):
        if price is None or not (1 <= price <= 5_000_000):
            return
        emit(rows, inn, supplier, path.name, name, price, unit, strict=True,
             mark_hint=ctx.get("mark", ""))
    parse_grid(sheet_pages(str(path)), on_row)''',
'''def parse_spreadsheet(path, inn, supplier, rows):
    guessed = []

    def on_row(name, price, unit, ctx):
        if price is None or not (1 <= price <= 5_000_000):
            return
        if ctx.get("unit_guess"):
            guessed.append(unit)
        emit(rows, inn, supplier, path.name, name, price, unit, strict=True,
             mark_hint=ctx.get("mark", ""))
    parse_grid(sheet_pages(str(path)), on_row,
               guess=path.name.lower() in GUESSUNIT)
    if guessed:
        by = ", ".join(f"{u} — {n}" for u, n in
                       sorted(Counter(guessed).items(), key=lambda t: -t[1]))
        print(f"  {path.name}: единица достановлена по порядку цен на листе "
              f"({by})")''',
),
]

for n, (a, b) in enumerate(EDITS, 1):
    if src.count(a) != 1:
        print("ОТМЕНА: якорь %d найден %d раз" % (n, src.count(a)))
        sys.exit(1)

for a, b in EDITS:
    src = src.replace(a, b, 1)

io.open(P, "w", encoding="utf-8", newline="").write(src)
print("готово, md5 =", hashlib.md5(src.encode("utf-8")).hexdigest())
