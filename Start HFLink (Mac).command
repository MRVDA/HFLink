#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
    ./.venv/bin/python hflink.py
else
    echo "HFLink is not installed yet: double-click \"Install (Mac).command\" first."
    read -r -p "Press Enter to close..." _
fi
