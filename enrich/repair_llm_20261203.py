#!/usr/bin/env python3
"""Разовый ремонт после инцидента 2026-12-03 (биллинг LLM отвалился, часть
фрагментов помечена done с 0 позиций; сети с адаптерами прошли через LLM зря).

1) ХОРТС: откат 40 сожженных фрагментов (idx>=148) в state.
2) Сид накопительного учёта токенов фактическими числами из логов.
3) Удаление строк prices_items_llm.csv по ИНН сетей, покрытых адаптерами.
"""
import csv, glob, io, json, os, sys

csv.field_size_limit(sys.maxsize)
BAZA = "baza"

# 1) state: откат ХОРТС + учёт токенов
st_path = os.path.join(BAZA, "prices_items_llm_state.json")
st = json.load(open(st_path, encoding="utf-8"))
k = "7720721062/Прайс-лист АО_ХОРТС_Групп_Мск.xlsx"
before = len(st.get(k, []))
st[k] = [i for i in st.get(k, []) if i < 148]
print(f"ХОРТС: {before} -> {len(st[k])} фрагментов (сожженные откачены)")
st["__usage__"] = {"prompt": 1415220, "completion": 821344}  # факт: лог 23:33 + пилот
json.dump(st, open(st_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

# 2) чистим llm-строки сетей с адаптерами
adapters = {"mc_catalog.csv", "ag_price.csv", "mt_price.csv",
            "spk_catalog.csv", "ferrum_price.csv"}
inn_skip = set()
for d in glob.glob(os.path.join(BAZA, "prices", "*")):
    if not os.path.isdir(d):
        continue
    if any(os.path.exists(os.path.join(d, f)) for f in adapters):
        inn_skip.add(os.path.basename(d))
print("ИНН с адаптерами:", sorted(inn_skip))

csv_path = os.path.join(BAZA, "prices_items_llm.csv")
rows = list(csv.DictReader(io.open(csv_path, encoding="utf-8-sig"), delimiter=";"))
keep = [r for r in rows if r["ИНН"] not in inn_skip]
removed = len(rows) - len(keep)
cols = ["ИНН", "Поставщик", "Файл", "Стр", "rawName", "Марка", "Размер",
        "Цена", "Ед", "Цена2", "Ед2", "Модель"]
with io.open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=cols, delimiter=";", restval="")
    w.writeheader()
    w.writerows(keep)
print(f"prices_items_llm.csv: {len(rows)} -> {len(keep)} "
      f"(удалено {removed} строк сетей с адаптерами)")
