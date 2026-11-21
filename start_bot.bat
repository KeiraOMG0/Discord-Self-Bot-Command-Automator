@echo off
:: Run from the script's own folder so double-clicking works from anywhere
cd /d "%~dp0"

if not exist venv (
    echo No venv found - run setup.bat first.
    pause
    exit /b 1
)

call venv\Scripts\activate.bat

echo Running main.py...
python main.py

deactivate
echo Script execution complete.
pause
