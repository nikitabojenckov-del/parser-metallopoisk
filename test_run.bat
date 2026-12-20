@echo off
REM Быстрый тестовый прогон: 1 страница на раздел (~16 запросов), отдельная тестовая папка.
REM Проверяет связку cookies -> парсинг -> накопление, не трогая рабочую мастер-базу.
setlocal
cd /d "%~dp0"
call ".venv\Scripts\activate.bat"

echo === Тестовый прогон: 1 страница на раздел (вся Россия) ===
python -m poiskmetalla.cli --config config.json --cookies cookies.json --out output\report_test.xlsx --json output\offers_test.json --max-pages 1 -v
set RC=%errorlevel%
if "%RC%"=="3" (
  echo.
  echo [i] Сайт сейчас на ночном обновлении ^("откроется утром"^). Данных нет — запусти тест днём.
  pause
  endlocal
  exit /b 0
)
if %RC% GEQ 1 (
  echo.
  echo [!] Прогон упал. Скорее всего просрочены cookies — обнови cookies.json ^(Cookie-Editor^).
  pause
  endlocal
  exit /b 1
)

python -m poiskmetalla.accumulate --offers output\offers_test.json --store output\master_test

echo.
echo [OK] Тест готов. Открой: output\master_test\suppliers.xlsx
echo      Если всё ок — дальше запускаем полный daily_run.bat и ставим расписание.
pause
endlocal
