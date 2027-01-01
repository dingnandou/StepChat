@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [StepChat] Environment not initialized. Please run install.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" scripts\manage_server.py start %*
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
