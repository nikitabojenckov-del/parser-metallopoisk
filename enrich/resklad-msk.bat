@echo off
REM ============================================================
REM  Resklad: Moscow - refetch sklad markers on finished funnel
REM  (new 3-level markers + LLM). Dry-run ONLY: prints diff of
REM  verdict flips, writes NOTHING to the csv. ~30-60 min,
REM  polite delays. Cyrillic lives in run_resklad_msk.py.
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >NUL
set PYTHONIOENCODING=utf-8

echo === Resklad Moscow dry-run, diff only ===
echo Log: enrichesklad-msk.log
echo.

powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -u run_resklad_msk.py 2>&1 | Tee-Object -FilePath 'resklad-msk.log'"

echo.
if errorlevel 1 (
  echo [!] Interrupted. Run again - cache remembers fetched sites.
) else (
  echo [ok] Dry-run done. Tell the agent - it will show the flips diff.
)
echo.
pause
