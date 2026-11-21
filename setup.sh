#!/bin/bash
cd "$(dirname "$0")" || exit 1

VENV_DIR="./venv"

if [ -d "$VENV_DIR" ]; then
    echo -e "\e[1;35m Virtual environment found. \e[0m"
else
    echo -e "\e[1;34m No venv found! Creating a new one... \e[0m"
    python3 -m venv "$VENV_DIR"
fi

source "$VENV_DIR/bin/activate"

echo -e "\e[1;33m Installing dependencies... \e[0m"
pip install -r requirements.txt

# Create config.json from the template on first run
if [ ! -f config.json ]; then
    cp config.example.json config.json
    echo -e "\e[1;32m Created config.json - fill in your token and controller_id, then run ./setup.sh again. \e[0m"
    deactivate
    exit 0
fi

echo -e "\e[1;36m Starting your self-bot... \e[0m"
python3 main.py

deactivate
echo -e "\e[1;31m Self-bot stopped. Run ./setup.sh to restart. \e[0m"
