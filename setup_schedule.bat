@echo off
REM Однократная установка ежедневного расписания (двойной клик по файлу).
REM Создаёт задачу Планировщика Windows, которая раз в день запускает daily_run.bat.

schtasks /Create /TN "PoiskMetalla Daily" /TR "%~dp0daily_run.bat" /SC DAILY /ST 10:30 /F

echo.
if errorlevel 1 (
  echo [!] Не удалось создать задачу. Попробуй запустить этот файл от имени администратора.
) else (
  echo [OK] Задача "PoiskMetalla Daily" создана — ежедневно в 10:30 ^(днём, когда сайт открыт^).
  echo      Дальше всё автоматически. Проверить: schtasks /Query /TN "PoiskMetalla Daily"
  echo      Удалить: schtasks /Delete /TN "PoiskMetalla Daily" /F
)
echo.
pause
