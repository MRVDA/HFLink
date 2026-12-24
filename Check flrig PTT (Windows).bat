@echo off
title HF Courier - check flrig PTT
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% hfcourier.py --setup-ptt
if errorlevel 1 pause
