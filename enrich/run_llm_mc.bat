@echo off
chcp 65001 >nul
cd /d %~dp0
echo === LLM-dobor kartochek Metallservisa (mc.ru) ===
echo Idoit cherez YandexGPT, prodolzhaet s mesta obryva.
echo.
..\.venv\Scripts\python.exe -X utf8 llm_batch.py --inn 7810561960
echo.
echo [ok] Gotovo. Skazhi agentu: perezapusti sborku bazy.
pause
