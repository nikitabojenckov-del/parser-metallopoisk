@echo off
REM ============================================================
REM  SPK catalog crawl: spb.spk.ru, metal sections only.
REM  Checkpoint resume: if interrupted, just run again.
REM  ~30-50 min. Log: enrich\spk_run.log
REM ============================================================
setlocal
cd /d "%~dp0"
chcp 65001 >NUL
set PYTHONIOENCODING=utf-8

echo === SPK catalog crawl (spb.spk.ru) ===
echo Log: enrich\spk_run.log
echo.

powershell -NoProfile -Command "& '..\.venv\Scripts\python.exe' -u spk_catalog.py 2>&1 | Tee-Object -FilePath 'spk_run.log'"

echo.
if errorlevel 2 (
  echo [!] Not finished - run again, checkpoint resumes.
) else if errorlevel 1 (
  echo [!] Interrupted. Run again - checkpoint resumes.
) else (
  echo [ok] SPK finished. Tell the agent to rebuild the base.
)
echo.
pause
