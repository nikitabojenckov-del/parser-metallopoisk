@echo off
rem Добор сайтов СПб, луп: spb-final2.csv -> spb-final3.csv (с сохранением после каждого прохода)
cd /d "%~dp0"
"..\.venv\Scripts\python.exe" dobor_saitov.py spb-final2.csv spb-final3.csv --loop > dobor-spb3.log 2>&1
