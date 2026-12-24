#!/bin/bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then ./.venv/bin/python hfcourier.py --setup-ptt
else echo "Run \"Install (Mac).command\" first."; read -r -p "Press Enter..." _; fi
