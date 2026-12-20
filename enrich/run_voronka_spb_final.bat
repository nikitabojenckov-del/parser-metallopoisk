@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUNBUFFERED=1
"..\.venv\Scripts\python.exe" -u voronka.py --city Санкт-Петербург --region Санкт-Петербург --no-catalog > voronka-spb-final.log 2>&1
