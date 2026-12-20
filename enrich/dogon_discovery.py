#!/usr/bin/env python3
"""Догон разведки прайсов по отстающим городам (СПб+пригороды, Иркутск, Новосибирск).

В манифесте этих городов заметно меньше, чем поставщиков в мастер-базе
(разведка СПб была пилотной). Прогоняет price_discovery --all --append
по списку городов; уже разведанные ИНН перезаписываются (заодно подтягивается
новое правило «файл+каталог»). Запускать фоном, лог — через Start-Process.
"""
import subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = ROOT.parent / ".venv" / "Scripts" / "python.exe"
CITIES = ["Санкт-Петербург", "Колпино", "Пушкин", "Ломоносов", "Иркутск", "Новосибирск"]

cmd = [str(PY), "-X", "utf8", "-u", str(ROOT / "price_discovery.py"),
       "--all", "--append", "--city", *CITIES]
print("запуск:", " ".join(cmd), flush=True)
sys.exit(subprocess.call(cmd, cwd=ROOT))
