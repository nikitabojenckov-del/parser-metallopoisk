#!/usr/bin/env python3
"""Ручной перепрогон городов с починенным добором: Москва, затем Казань.
Запуск: ..\.venv\Scripts\python.exe -X utf8 rerun_cities.py
"""
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = HERE.parent / ".venv" / "Scripts" / "python.exe"

CITIES = [("Москва", "Москва"), ("Казань", "Республика Татарстан")]


def main():
    for city, region in CITIES:
        print(f"=== перепрогон {city} ===", flush=True)
        p = subprocess.run([str(PY), "-X", "utf8", "city_pipeline.py",
                            "--city", city, "--region", region], cwd=HERE)
        print(f"=== {city} rc={p.returncode} ===", flush=True)


if __name__ == "__main__":
    main()
