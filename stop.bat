@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [StepChat] Virtual environment not found.
    pause
    exit /b 0
)
".venv\Scripts\python.exe" scripts\manage_server.py stop
ping -n 2 127.0.0.1 >nul
exit /b 0
