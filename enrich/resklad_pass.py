#!/usr/bin/env python3
"""Повторный resklad-проход по пройденным городам после чистки err-кэша сайтов:
переанализирует вычищенные домены и обновляет мастер-базу."""
import subprocess, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"
sys.path.insert(0, str(HERE))
import city_pipeline as CP

for city in ["москва", "казань", "нижний новгород", "санкт-петербург",
               "новосибирск", "челябинск", "екатеринбург", "иркутск"]:
    print(f"=== resklad {city} ===", flush=True)
    r = subprocess.run([str(PY), "-X", "utf8", "resklad.py", city, "--write"],
                       cwd=HERE)
    print(f"rc={r.returncode}", flush=True)
    n = CP.sync_master(city)
    print(f"мастер после {city}: {n} строк", flush=True)
CP.git_commit("resklad-проход: 8 городов — переанализ сгоревших «недоступен» сайтов")
print("=== готово ===")
