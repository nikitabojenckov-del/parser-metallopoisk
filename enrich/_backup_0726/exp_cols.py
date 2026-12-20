# -*- coding: utf-8 -*-
"""Опыт: делим страницу PDF на колонки по пустым вертикальным коридорам."""
import sys, pdfplumber

def rows_of(page, ytol=2.0):
    ws = page.extract_words(x_tolerance=1.5, y_tolerance=2)
    rows = {}
    for w in ws:
        k = round(w["top"] / ytol)
        rows.setdefault(k, []).append(w)
    return [sorted(v, key=lambda w: w["x0"]) for _, v in sorted(rows.items())]

def gutters(rows, page_w, min_w=12.0, min_share=0.92):
    """Вертикальные коридоры: x, где почти ни в одной строке нет букв."""
    step = 2.0
    n = int(page_w / step) + 1
    hit = [0] * n
    for r in rows:
        for w in r:
            for i in range(int(w["x0"] / step), min(int(w["x1"] / step) + 1, n)):
                hit[i] += 1
    total = max(1, len(rows))
    free = [h / total <= (1 - min_share) for h in hit]
    cuts, i = [], 0
    while i < n:
        if free[i]:
            j = i
            while j < n and free[j]:
                j += 1
            if (j - i) * step >= min_w and i > 0 and j < n:
                cuts.append(((i + j) / 2) * step)
            i = j
        else:
            i += 1
    return cuts

p = sys.argv[1]
pages = [int(x) - 1 for x in sys.argv[2].split(",")]
with pdfplumber.open(p) as pdf:
    for pi in pages:
        page = pdf.pages[pi]
        rr = rows_of(page)
        cuts = gutters(rr, page.width)
        print(f"=== стр {pi+1}  ширина {page.width:.0f}  строк {len(rr)}  коридоры {[round(c) for c in cuts]}")
        bounds = [0] + cuts + [page.width + 1]
        for r in rr[:14]:
            cells = []
            for a, b in zip(bounds, bounds[1:]):
                t = " ".join(w["text"] for w in r if a <= (w["x0"] + w["x1"]) / 2 < b)
                cells.append(t)
            print("   | " + " || ".join(c[:38] for c in cells))
        print()
