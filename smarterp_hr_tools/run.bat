@echo off
REM Double-click to start the assistant (first run creates .venv and installs packages).
cd /d "%~dp0"
if not exist .venv ( python -m venv .venv )
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
python -m smarterp_agents.chat %*
pause
