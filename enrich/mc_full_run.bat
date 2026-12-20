@echo off
REM ============================================================
REM  mc.ru (Metallservis) full catalog crawl, SPb.
REM  ~3400 pages, 3-4 hours. Progress on screen + log file.
REM  Resumable: if interrupted, just run again - continues
REM  from checkpoint (mc_state.json).
REM  Result: enrich\baza\prices\7810561960\mc_catalog.csv
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8

echo === MC.RU catalog crawl (3-4 hours) ===
echo Progress: [N] category +items. Log: enrich\mc_full_run.log
echo.

powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -u mc_catalog.py 2>&1 | Tee-Object -FilePath 'mc_full_run.log' -Append"

echo.
if errorlevel 1 (
  echo [!] Interrupted. Run this file again - it will resume.
) else (
  echo [ok] Crawl finished. Tell the agent to rebuild the base.
)
echo.
pause
