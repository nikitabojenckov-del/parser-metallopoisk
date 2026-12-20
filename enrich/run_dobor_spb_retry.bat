@echo off
rem Догон 186 "не найдено" по СПб: spb-retry.csv -> spb-final4.csv
cd /d "%~dp0"
"..\.venv\Scripts\python.exe" dobor_saitov.py spb-retry.csv spb-final4.csv --loop > dobor-spb4.log 2>&1
