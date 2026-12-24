@echo off
title HF Courier - apply update
cd /d "%~dp0"
echo Close HF Courier before updating.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update_hfcourier.ps1"
echo.
pause
