@echo off
rem Stage Python edition - launcher
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
    py -3.12 main.py
) else (
    python main.py
)
pause
