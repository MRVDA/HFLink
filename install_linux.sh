#!/usr/bin/env bash
# HF Courier installer for Linux (Mint, Ubuntu, Debian, Fedora, Arch, Raspberry Pi OS)
# Double-click and choose "Run in Terminal", or run:  bash install_linux.sh
cd "$(dirname "$0")" || exit 1
echo
echo " HF Courier installer for Linux"
echo " --------------------------"

pause_exit() { echo; read -r -p " Press Enter to close..." _; exit "${1:-0}"; }

echo " Installing system packages (Python, tkinter, audio library). You may be asked for your password."
if command -v apt-get >/dev/null; then
    sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip python3-tk libportaudio2
elif command -v dnf >/dev/null; then
    sudo dnf install -y python3 python3-pip python3-tkinter portaudio
elif command -v pacman >/dev/null; then
    sudo pacman -S --needed --noconfirm python python-pip tk portaudio
else
    echo " Unknown package manager: please install python3, python3-venv, python3-tk and portaudio yourself."
fi

echo
echo " Creating a private Python environment in $(pwd)/.venv ..."
python3 -m venv .venv || { echo " *** Could not create the environment (is python3-venv installed?)"; pause_exit 1; }
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt || { echo " *** Package install FAILED"; pause_exit 1; }
./.venv/bin/python -c "import numpy, scipy, sounddevice, reedsolo, serial, tkinter; print('  All packages OK')" \
    || { echo " *** Something is still missing"; pause_exit 1; }

# allow serial ports (RTS/DTR PTT) without root
if getent group dialout >/dev/null && ! id -nG "$USER" | grep -qw dialout; then
    sudo usermod -aG dialout "$USER" && echo " Added $USER to the 'dialout' group (log out and back in once)."
fi

chmod +x start_hfcourier.sh
# desktop launcher
cat > HFCourier.desktop <<EOF
[Desktop Entry]
Type=Application
Name=HF Courier
Comment=HF ARQ chat and file transfer
Exec="$(pwd)/start_hfcourier.sh"
Path=$(pwd)
Icon=$(pwd)/hfcourier_icon.png
Terminal=false
Categories=HamRadio;Network;
EOF
chmod +x HFCourier.desktop
mkdir -p "$HOME/.local/share/applications" && cp HFCourier.desktop "$HOME/.local/share/applications/"

echo
echo " Done. Start HF Courier from your applications menu (Ham Radio / Internet),"
echo " or double-click start_hfcourier.sh."
pause_exit 0
