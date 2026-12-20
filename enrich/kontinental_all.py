#!/usr/bin/env python3
"""Континенталь: обход всех региональных поддоменов (мультигород).

Каждый поддомен со своим чекпоинтом (kontinental_state_<sub>.json) —
обрыв/таймаут продолжает с места. rc=2 «не закончено» — до трёх подходов.
Запуск (из папки enrich):  py -3 kontinental_all.py
"""
import subprocess, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"

# 2026-12-04: обходим ТОЛЬКО spb — на сайте любого поддомена лента
# показывает наличие и цены ВСЕХ складов сети (атрибут «Регион»:
# СПБ/МСК/ЕКБ/НСК/САМАРА/КАЗАНЬ/КРАСНОДАР/ЧЕЛЯБИНСК/ТЮМЕНЬ/КРСК).
# Обход 10 поддоменов давал 10x дублей одних и тех же строк.
SUBS = [
    ("spb", "Санкт-Петербург"),
]

for n, (sub, city) in enumerate(SUBS, 1):
    print(f"\n===== [{n}/{len(SUBS)}] {city} ({sub}) =====", flush=True)
    t0 = time.time()
    rc = 0
    for attempt in range(3):
        p = subprocess.run([str(PY), "-u", "-X", "utf8",
                            "kontinental_catalog.py",
                            "--sub", sub, "--city", city], cwd=HERE)
        rc = p.returncode
        if rc != 2:
            break
    print(f"===== {city}: rc={rc}, {int((time.time()-t0)//60)} мин =====",
          flush=True)

print("\nВСЕ ПОДДОМЕНЫ КОНТИНЕНТАЛЬ ОБОЙДЕНЫ — запусти "
      "build_prices_export + export_pricebase_web")
