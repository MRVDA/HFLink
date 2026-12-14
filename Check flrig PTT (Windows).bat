@echo off
title HFLink - check flrig PTT
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% hflink.py --setup-ptt
if errorlevel 1 pause
