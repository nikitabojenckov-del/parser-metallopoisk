@echo off
REM ============================================================
REM  Сторож: проверка здоровья системы обогащения. Отчёт дописывается
REM  в enrich\storozh.log (UTF-8, дата/время в начале записи, append).
REM  Чужие файлы только читает: potok_logs\, state\dadata_*.cnt,
REM  baza\postavshiki_master.csv, potok_cities*.txt, Планировщик (schtasks /query).
REM  Ничего не запускает, не меняет и не удаляет.
REM
REM  Ручной прогон с отчётом в консоль:  storozh_run.bat --test
REM  Плановый запуск: Планировщик Windows, ежедневно в 09:00 (задача "Storozh Daily").
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >NUL
set PYTHONIOENCODING=utf-8

echo === Сторож: проверка системы ===
echo Отчёт: enrich\storozh.log
echo.

set "PY="
if exist "..\.venv\Scripts\python.exe" set "PY=..\.venv\Scripts\python.exe"
if not defined PY where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  echo [ОШИБКА] Python не найден: нет ..\.venv\Scripts\python.exe и команды py.
  exit /b 1
)

if /i "%PY%"=="..\.venv\Scripts\python.exe" (
  powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -X utf8 storozh.py %* 2>&1 | Tee-Object -FilePath 'storozh_run.log' -Append"
) else (
  py -3 -X utf8 storozh.py %* 2>&1 | powershell -NoProfile -Command "$input | Tee-Object -FilePath 'storozh_run.log' -Append"
)

if errorlevel 1 (
  echo [!] Сторож завершился с ошибкой — см. enrich\storozh_run.log
) else (
  echo [ok] Сторож отработал.
)

REM Без pause: задачу запускает Планировщик.
