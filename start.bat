@echo off
cd /d "%~dp0"
title DKTC_NEU (supervised)
start "" http://localhost:8788
.venv\Scripts\python.exe supervise.py
pause
