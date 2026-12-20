@echo off
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUNBUFFERED=1
set PY=..\.venv\Scripts\python.exe
%PY% -u llm_price_extract.py --inn 7813280396 --file sanesta.xlsx --supplier Санеста >> llm-pilot.log 2>&1
%PY% -u llm_price_extract.py --inn 7825348232 --file alum.xlsx --supplier Севзапметалл >> llm-pilot.log 2>&1
%PY% -u llm_price_extract.py --inn 7810561960 --file price_piter_ch.xls --supplier Металлсервис >> llm-pilot.log 2>&1
%PY% -u llm_price_extract.py --inn 5402057207 --file pricelist.pdf --supplier Волхонка >> llm-pilot.log 2>&1
echo PILOT_DONE >> llm-pilot.log
