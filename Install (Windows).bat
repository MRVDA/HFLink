@echo off
title HFLink - install
cd /d "%~dp0"
echo.
echo  HFLink installer for Windows
echo  ----------------------------
echo.

set "PY="
py -3.11 -c "import sys" >nul 2>&1 && set "PY=py -3.11"
if not defined PY py -3 -c "import sys; assert sys.version_info>=(3,9)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; assert sys.version_info>=(3,9)" >nul 2>&1 && set "PY=python"

if not defined PY (
    echo  Python 3.9 or newer was not found.
    echo.
    where winget >nul 2>&1
    if not errorlevel 1 (
        echo  Installing Python 3.11 with winget...
        winget install -e --id Python.Python.3.11 --accept-package-agreements --accept-source-agreements
        echo.
        echo  Python installed. Close this window and double-click this installer again.
    ) else (
        echo  Please install Python 3.11 from https://www.python.org/downloads/
        echo  During setup, tick "Add python.exe to PATH".
        start "" https://www.python.org/downloads/
    )
    echo.
    pause
    exit /b 1
)

echo  Using: %PY%
%PY% --version
echo.
echo  Installing the packages HFLink needs...
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo  *** Package install FAILED. Copy the messages above and ask for help. ***
    pause
    exit /b 1
)

echo.
echo  Checking...
%PY% -c "import numpy, scipy, sounddevice, reedsolo, serial, tkinter; print('  All packages OK')"
if errorlevel 1 (
    echo  *** Something is still missing - see the message above. ***
    pause
    exit /b 1
)

rem remember which Python to use for the start script
> "%~dp0.python.txt" echo %PY%

echo  Making the HFLink desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'HFLink.lnk')); $s.TargetPath='%~dp0Start HFLink (Windows).bat'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%~dp0hflink.ico'; $s.WindowStyle=7; $s.Description='HFLink'; $s.Save()" >nul 2>&1

echo.
echo  Done. Double-click the HFLink icon on your desktop (or "Start HFLink (Windows).bat") to run HFLink.
echo.
pause
