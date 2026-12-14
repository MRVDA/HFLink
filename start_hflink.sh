#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
    exec ./.venv/bin/python hflink.py
else
    echo "HFLink is not installed yet: run install_linux.sh first."
    read -r -p "Press Enter to close..." _
fi
