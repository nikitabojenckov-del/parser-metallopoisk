@echo off
REM ============================================================
REM  Ручной запуск сбора ПРЯМО СЕЙЧАС (без случайной паузы).
REM  Для первого/полного прогона. Копит в output\master.
REM  Расписание ставится отдельно через daily_run.bat (SCHEDULE.md).
REM ============================================================
setlocal
cd /d "%~dp0"
call ".venv\Scripts\activate.bat"

echo === Полный сбор поставщиков (вся Россия, умный обход) ===
echo Идёт прогон, это может занять несколько минут...
echo.

python -m poiskmetalla.cli --config config.json --cookies cookies.json --out output\report.xlsx --json output\offers.json --master output\master -v
set RC=%errorlevel%

if "%RC%"=="3" (
  echo.
  echo [i] Сайт сейчас на ночном обновлении. Запусти днём.
  pause
  endlocal
  exit /b 0
)
if %RC% GEQ 1 (
  echo.
  echo [!] Прогон упал. Скорее всего просрочены cookies - обнови cookies.json.
  pause
  endlocal
  exit /b 1
)

echo.
echo === Занос в мастер-базу ===
python -m poiskmetalla.accumulate --offers output\offers.json --store output\master

echo.
echo [OK] Готово. Открой:  output\master\suppliers.xlsx
pause
endlocal
