@echo off
title AsthmaGuard SIMULATION
cd /d "%~dp0"
python -m pip install --quiet pyserial cryptography
start "" http://localhost:8000
python server.py --simulate --demo
pause
