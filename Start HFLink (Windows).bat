@echo off
title HFLink
cd /d "%~dp0"
set "PY=py -3.11"
if exist ".python.txt" set /p PY=<".python.txt"
%PY% -c "import customtkinter" 2>nul || %PY% -m pip install customtkinter==5.2.2
%PY% hflink.py
if errorlevel 1 (
    echo.
    echo  HFLink stopped with an error ^(see above^).
    echo  If packages are missing, double-click "Install (Windows).bat" first.
    pause
)
