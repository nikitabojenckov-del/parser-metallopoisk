@echo off
REM ============================================================
REM  Supplier funnel: Moscow (no 2GIS - key expired, EGRUL
REM  registry stream works). ~1-2 hours, mostly DaData (~7800
REM  companies) and site analysis. Progress on screen + log.
REM  DaData/2GIS caches make reruns free: if interrupted,
REM  just run again.
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8

echo === Voronka: Moscow (registry + DaData + sites) ===
echo Log: enrich\voronka-msk.log
echo.

powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -u run_voronka_msk.py 2>&1 | Tee-Object -FilePath 'voronka-msk.log' -Append"

echo.
if errorlevel 1 (
  echo [!] Interrupted. Run this file again - caches remember everything.
) else (
  echo [ok] Moscow funnel finished. Tell the agent to build base + prices.
)
echo.
pause
