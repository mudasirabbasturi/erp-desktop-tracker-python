@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.pyw
) else (
    python main.pyw
)
if errorlevel 1 (
    echo.
    echo [Tracker exited with error %errorlevel%]
    pause
)
