# -*- coding: utf-8 -*-
"""Ручная проверка гипотезы: базовая линия по выбранным «каталог?» до браузерного краула."""
import csv
import json
import shutil
from pathlib import Path

T = Path(__file__).resolve().parent
E = T.parent
B = E / "baza"

INNS = [
    "7743343593",  # ООО "СТАЛЬ-ГРУПП"            http://steel-groupp.ru/production/
    "7721822930",  # ООО "ТД СТАЛЬКОНТ"          https://stalkont.ru/catalog/
    "7728497221",  # ООО ПК "НАШ ПРОФИЛЬ"        https://ppkprofil.com/katalog/
    "7817096817",  # ООО "ПК ЭНЕРГОСЕРВИС"       https://pkeservice.ru/price.html
    "5404159846",  # ТПК РА ГРУПП                https://ragroup.ru/pricelist
    "5404457585",  # Трубосервис-Сибирь          https://truboservis.com/catalog/
    "5402007189",  # Эрго Сталь                  https://ergosteel.ru/catalog/
    "7805455490",  # АО "ТМТ"                    https://tmtpro.ru/catalog/
]

man_path = B / "prices_manifest.csv"
bak = T / "prices_manifest_before.csv"
if not bak.exists():
    shutil.copy2(man_path, bak)

man = {}
with open(man_path, encoding="utf-8-sig", newline="") as fh:
    for r in csv.DictReader(fh, delimiter=";"):
        man[(r.get("ИНН") or "").strip()] = r

state = json.load(open(B / "prices_items_llm_state.json", encoding="utf-8"))
state_cnt = {}
for k in state:
    if k == "__usage__":
        continue
    inn = k.split("/")[0]
    if inn in INNS:
        state_cnt[inn] = state_cnt.get(inn, 0) + 1

def count_by_inn(fname, col="ИНН"):
    res = {}
    p = B / fname
    if not p.exists():
        return res
    with open(p, encoding="utf-8-sig", newline="") as fh:
        r = csv.reader(fh, delimiter=";")
        try:
            h = next(r)
        except StopIteration:
            return res
        if col not in h:
            return res
        i = h.index(col)
        for row in r:
            inn = row[i].strip() if i < len(row) else ""
            if inn in INNS:
                res[inn] = res.get(inn, 0) + 1
    return res

llm_rows = count_by_inn("prices_items_llm.csv")
items_rows = count_by_inn("prices_items.csv")
export_rows = count_by_inn("prices_export.csv")

out = open(T / "baseline.txt", "w", encoding="utf-8")
print("=== БАЗОВАЯ ЛИНИЯ (до браузерного краула) ===", file=out)
for inn in INNS:
    r = man.get(inn, {})
    d = B / "prices" / inn
    files = sorted(p.name for p in d.iterdir()) if d.exists() else []
    print(f"\n{inn} | {r.get('Поставщик')}", file=out)
    print(f"  Тип: {r.get('Тип')} | Файлы: {(r.get('Файлы') or '(пусто)')[:90]}", file=out)
    print(f"  URL прайса: {r.get('URL прайса')}", file=out)
    print(f"  папка baza/prices/{inn}: файлов {len(files)} {files[:6]}", file=out)
    print(f"  state-ключей: {state_cnt.get(inn, 0)} | prices_items_llm строк: {llm_rows.get(inn, 0)}"
          f" | prices_items: {items_rows.get(inn, 0)} | prices_export: {export_rows.get(inn, 0)}", file=out)
print("\nTOTAL llm rows:", sum(llm_rows.values()), "| state keys:", sum(state_cnt.values()),
      "| items:", sum(items_rows.values()), "| export:", sum(export_rows.values()), file=out)
out.close()
print("baseline done")
