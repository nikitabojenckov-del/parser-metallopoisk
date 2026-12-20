@echo off
REM ============================================================
REM  Ежедневный сбор базы поставщиков с poiskmetalla.ru
REM  + накопление мастер-базы (output\master\).
REM  Ставится в Планировщик задач Windows (см. SCHEDULE.md).
REM ============================================================
setlocal
cd /d "%~dp0"

REM Случайная задержка 0..30 мин — чтобы запуск не был каждый день
REM в одну и ту же секунду (меньше похоже на бота).
powershell -NoProfile -Command "Start-Sleep -Seconds (Get-Random -Minimum 0 -Maximum 1800)"

call ".venv\Scripts\activate.bat"

echo [%date% %time%] START >> output\daily.log

python -m poiskmetalla.cli --config config.json --cookies cookies.json --out output\report.xlsx --json output\offers.json >> output\daily.log 2>&1
set RC=%errorlevel%
if "%RC%"=="3" (
  echo [%date% %time%] Сайт на ночном обновлении — прогон пропущен >> output\daily.log
  endlocal
  exit /b 0
)
if %RC% GEQ 1 (
  echo [%date% %time%] RUN FAILED - проверь cookies/лог >> output\daily.log
  echo FAILED %date% %time% - обнови cookies.json ^(Cookie-Editor^) > output\LAST_RUN_FAILED.txt
  endlocal
  exit /b 1
)
if exist output\LAST_RUN_FAILED.txt del output\LAST_RUN_FAILED.txt

python -m poiskmetalla.accumulate --offers output\offers.json --store output\master >> output\daily.log 2>&1

echo [%date% %time%] DONE >> output\daily.log
endlocal
