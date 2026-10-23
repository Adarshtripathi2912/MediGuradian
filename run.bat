@echo off
REM Windows laptop:  double-click or run  run.bat
cd /d "%~dp0"
if not exist venv python -m venv venv
call venv\Scripts\activate
pip install -q -r requirements.txt
if not exist .env copy .env.example .env
echo MediGuardian is starting. Open http://127.0.0.1:5000 in your browser.
python app.py
