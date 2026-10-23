#!/usr/bin/env bash
# Works in Termux (Android), Linux and macOS.   Usage:  bash run.sh
cd "$(dirname "$0")"
[ -d venv ] || python -m venv venv || python3 -m venv venv
source venv/bin/activate
pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "MediGuardian is starting. Open http://127.0.0.1:${MG_PORT:-5000} in your browser."
python app.py
