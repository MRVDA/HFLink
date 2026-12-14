@echo off
title HFLink Virtual Net
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% hflink_virtual_net.py
if errorlevel 1 pause
