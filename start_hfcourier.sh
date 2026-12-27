#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
    ./.venv/bin/python -c "import customtkinter" 2>/dev/null || ./.venv/bin/python -m pip install customtkinter==5.2.2
    exec ./.venv/bin/python hfcourier.py
else
    [ -f linux_terminal.sh ] && [ -z "$HFC_TERM" ] && . ./linux_terminal.sh
    echo "HF Courier is not installed yet: run install_linux.sh first."
    read -r -p "Press Enter to close..." _
fi
