@echo off
title HF Courier Virtual Net
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% hfcourier_virtual_net.py
if errorlevel 1 pause
