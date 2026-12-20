# -*- coding: utf-8 -*-
"""Итог эксперимента: браузерный кроул 8 «каталог?» vs что было после обычной разведки."""
import csv
import json
from pathlib import Path

T = Path(__file__).resolve().parent
E = T.parent
B = E / "baza"

INNS = [
    ("7743343593", "ООО СТАЛЬ-ГРУПП"),
    ("7721822930", "ООО ТД СТАЛЬКОНТ"),
    ("7728497221", 'ООО ПК "НАШ ПРОФИЛЬ"'),
    ("7817096817", 'ООО ПК ЭНЕРГОСЕРВИС'),
    ("5404159846", "ТПК РА ГРУПП"),
    ("5404457585", "Трубосервис-Сибирь"),
    ("5402007189", "Эрго Сталь"),
    ("7805455490", 'АО "ТМТ"'),
]
IDS = [x[0] for x in INNS]

man = {}
with open(B / "prices_manifest.csv", encoding="utf-8-sig", newline="") as fh:
    for r in csv.DictReader(fh, delimiter=";"):
        man[(r.get("ИНН") or "").strip()] = r

# строки prices_items_llm.csv по этим ИНН
llm = {}
with open(B / "prices_items_llm.csv", encoding="utf-8-sig", newline="") as fh:
    r = csv.reader(fh, delimiter=";")
    h = next(r)
    ii = h.index("ИНН")
    for row in r:
        inn = row[ii].strip() if ii < len(row) else ""
        if inn in IDS:
            llm[inn] = llm.get(inn, 0) + 1

state = json.load(open(B / "prices_items_llm_state.json", encoding="utf-8"))

out = open(T / "after.txt", "w", encoding="utf-8")
print("=== ПОСЛЕ браузерного кроула (catalog_crawl.py) + LLM-извлечения (llm_batch.py) ===", file=out)
tot_html = tot_saved = tot_prices = tot_llm = 0
for inn, name in INNS:
    d = B / "prices" / inn
    files = sorted(p.name for p in d.iterdir()) if d.exists() else []
    cat = [f for f in files if f.startswith("cat_")]
    st_path = d / "crawl_state.json"
    saved_n = saved_prices = seen_n = 0
    if st_path.exists():
        st = json.load(open(st_path, encoding="utf-8"))
        seen_n = len(st.get("seen", []))
        saved_n = len(st.get("saved", []))
        saved_prices = sum(int(x.get("prices", 0)) for x in st.get("saved", []))
    keys = sum(1 for k in state if k != "__usage__" and k.startswith(inn + "/"))
    r = man.get(inn, {})
    tot_html += len(cat)
    tot_saved += saved_prices
    tot_prices += saved_prices
    tot_llm += llm.get(inn, 0)
    print(f"\n{inn} | {name}", file=out)
    print(f"  манифест: Тип={r.get('Тип')} | Файлы={len((r.get('Файлы') or '').split('|')) if (r.get('Файлы') or '').strip() else 0}"
          f" | Заметка: {(r.get('Заметка') or '')[:60]}", file=out)
    print(f"  файлов в папке: {len(files)} (cat_*.html: {len(cat)}; прочее: {[f for f in files if not f.startswith('cat_')]})",
          file=out)
    print(f"  обойдено страниц: {seen_n} | сохранено страниц с ценами: {saved_n} | "
          f"цен на сохранённых страницах: {saved_prices}", file=out)
    print(f"  state-ключей LLM: {keys} | строк в prices_items_llm.csv: {llm.get(inn, 0)}", file=out)

print(f"\nИТОГО по 8 ИНН: cat_*.html {tot_html} | сохранённых страниц цен {tot_saved} цен | "
      f"позиций извлечено LLM {tot_llm}", file=out)
out.close()
print("summary done")
