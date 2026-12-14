@echo off
title HFLink - apply update
cd /d "%~dp0"
echo Close HFLink before updating.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update_hflink.ps1"
echo.
pause
