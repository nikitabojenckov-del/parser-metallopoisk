@echo off
REM ============================================================
REM  MC.RU retry: pages dropped on timeout/crash in the main
REM  crawl (coverage audit: slug has no rows, no card saved).
REM  Slugs are read from mc_retry_slugs.txt (cmd line too long).
REM  Appends to the same JSONL, rewrites catalog CSV at the end.
REM  ~20-30 min. Safe next to resklad (different files).
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >NUL
set PYTHONIOENCODING=utf-8

echo === MC.RU retry: failed pages from mc_retry_slugs.txt ===
echo Log: enrich\mc_retry_run.log
echo.

powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -u mc_catalog.py --urls-file mc_retry_slugs.txt 2>&1 | Tee-Object -FilePath 'mc_retry_run.log'"

echo.
if errorlevel 1 (
  echo [!] Interrupted. Run again - already fetched rows are kept.
) else (
  echo [ok] Retry finished. Tell the agent to rebuild the base.
)
echo.
pause
