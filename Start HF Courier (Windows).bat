@echo off
title HF Courier
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% -c "import customtkinter" 2>nul || %PY% -m pip install customtkinter==5.2.2
%PY% hfcourier.py
if errorlevel 1 (
    echo.
    echo  HF Courier stopped with an error ^(see above^).
    echo  If packages are missing, double-click "Install (Windows).bat" first.
    pause
)
