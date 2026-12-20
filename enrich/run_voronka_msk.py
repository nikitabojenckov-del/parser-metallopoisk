# -*- coding: utf-8 -*-
"""Обертка для bat: воронка Москвы без кириллицы в самом bat
(cmd.exe читает bat как CP866 и ломает русские аргументы).
Запуск: py -3 run_voronka_msk.py"""
import sys, runpy
from pathlib import Path

sys.argv = ["voronka.py", "--city", "Москва", "--region", "Москва", "--no-gis"]
runpy.run_path(str(Path(__file__).parent / "voronka.py"), run_name="__main__")
