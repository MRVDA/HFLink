#!/usr/bin/env bash
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then exec ./.venv/bin/python hfcourier.py --setup-ptt
else [ -f linux_terminal.sh ] && . ./linux_terminal.sh; echo "Run install_linux.sh first."; read -r -p "Press Enter..." _; fi
