@echo off
title AsthmaGuard dashboard
cd /d "%~dp0"
echo Installing / checking Python packages...
python -m pip install --quiet pyserial cryptography
echo.
echo Starting AsthmaGuard (close the Arduino Serial Monitor first)...
start "" http://localhost:8000
python server.py --port auto --demo
pause
