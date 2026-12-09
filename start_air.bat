@echo off
title AIR Bot Dashboard - Port 8051
cd /d "%~dp0"
echo Starting AIR-only bot dashboard at http://localhost:8051
python air_main.py
pause
