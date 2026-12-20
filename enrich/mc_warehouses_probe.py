#!/usr/bin/env python3
"""Скан сохранённых карточек mc.ru: какие склады (строки таблицы «Предприятие»)
встречаются — основа для карты склад→город мультигородской выгрузки."""
import re, sys, collections
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import mc_catalog as M
from bs4 import BeautifulSoup


def tables_of(html):
    """HTML → таблицы в формате mc_catalog: [[(текст, colspan), ...], ...]."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for t in soup.find_all("table"):
        tbl = []
        for tr in t.find_all("tr"):
            row = []
            for c in tr.find_all(["td", "th"]):
                txt = re.sub(r"\s+", " ", c.get_text(" ", strip=True))
                try:
                    span = int(c.get("colspan") or 1)
                except ValueError:
                    span = 1
                row.append((txt, span))
            if row:
                tbl.append(row)
        if tbl:
            out.append(tbl)
    return out


wh = collections.Counter()
files = sorted(M.OUTDIR.glob("mc_leaf_*.html"))
print(f"карточек: {len(files)}", flush=True)
for i, f in enumerate(files):
    try:
        html = f.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        continue
    if "Предприятие" not in html:      # нет таблицы складов — пропуск быстро
        continue
    if i % 200 == 0:
        print(f"  ...{i}/{len(files)}", flush=True)
    for tbl in tables_of(html):
        meta = M.table_meta(tbl)
        if not meta or meta.get("mode") != "city":
            continue
        for row in tbl[meta["start"]:]:
            cell = (row[0][0] if row and row[0] else "").strip()
            if cell and not M.HEADER_WORDS.search(cell):
                wh[re.sub(r"\s+", " ", cell)] += 1

print(f"уникальных складов: {len(wh)}")
for name, n in wh.most_common(60):
    print(f"  {n:5}  {name}")
