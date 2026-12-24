#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
    ./.venv/bin/python -c "import customtkinter" 2>/dev/null || ./.venv/bin/python -m pip install customtkinter==5.2.2
    ./.venv/bin/python hfcourier.py
else
    echo "HF Courier is not installed yet: double-click \"Install (Mac).command\" first."
    read -r -p "Press Enter to close..." _
fi
