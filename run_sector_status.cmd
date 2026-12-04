@echo off
setlocal

cd /d "%~dp0"

if not exist ".venv\Scripts\activate.bat" (
    echo Could not find .venv\Scripts\activate.bat.
    echo Create the virtual environment before running this launcher.
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 (
    echo Failed to activate the .venv virtual environment.
    pause
    exit /b 1
)

python "sector_status.py"
if errorlevel 1 pause
