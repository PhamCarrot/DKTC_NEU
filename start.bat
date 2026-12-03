@echo off
cd /d "%~dp0"
title DKTC_NEU (supervised)
.venv\Scripts\python.exe supervise.py --open-browser
pause
