#!/bin/bash
# HFLink installer for macOS - double-click in Finder.
cd "$(dirname "$0")" || exit 1
echo
echo " HFLink installer for macOS"
echo " --------------------------"

PY=""
for p in /Library/Frameworks/Python.framework/Versions/3.1*/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 python3; do
    if command -v "$p" >/dev/null 2>&1 && "$p" -c "import sys, tkinter; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
        PY="$p"; break
    fi
done

if [ -z "$PY" ]; then
    echo " Python 3 with tkinter was not found."
    echo " Install Python 3.11 or newer from python.org (it includes tkinter),"
    echo " then double-click this installer again."
    open "https://www.python.org/downloads/macos/"
    read -r -p " Press Enter to close..." _
    exit 1
fi

echo " Using: $PY ($("$PY" --version))"
"$PY" -m venv .venv || { echo " *** Could not create the environment"; read -r -p " Press Enter..." _; exit 1; }
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt || { echo " *** Package install FAILED"; read -r -p " Press Enter..." _; exit 1; }
./.venv/bin/python -c "import numpy, scipy, sounddevice, reedsolo, serial, tkinter; print('  All packages OK')" \
    || { echo " *** Something is still missing"; read -r -p " Press Enter..." _; exit 1; }
chmod +x "Start HFLink (Mac).command"

echo
echo " Done. Double-click \"Start HFLink (Mac).command\" to run HFLink."
echo " The first time, macOS asks for microphone access: click Allow, or HFLink can't hear the radio."
read -r -p " Press Enter to close..." _
