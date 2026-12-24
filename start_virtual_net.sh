#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then ./.venv/bin/python hfcourier_virtual_net.py
else echo "Run the installer first."; read -r -p "Press Enter..." _; fi
