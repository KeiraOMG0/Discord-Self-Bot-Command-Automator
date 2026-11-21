@echo off
cd /d "%~dp0"

:: Create the virtual environment if it doesn't exist
if exist venv (
    echo Virtual environment already exists. Skipping venv creation.
) else (
    echo Creating virtual environment...
    python -m venv venv
)

call venv\Scripts\activate.bat

echo Installing dependencies...
pip install -r requirements.txt

:: Create config.json from the template on first run
if not exist config.json (
    copy config.example.json config.json >nul
    echo.
    echo Created config.json - fill in your token and controller_id, then run start_bot.bat
    deactivate
    pause
    exit /b
)

echo Running main.py...
python main.py

deactivate
echo Script execution complete.
pause
