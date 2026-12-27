#!/usr/bin/env bash
# HF Courier installer for Linux (Mint, Ubuntu, Debian, Fedora, Arch, Raspberry Pi OS)
# Double-click and choose "Run in Terminal", or run:  bash install_linux.sh
[ -f "${0%/*}/linux_terminal.sh" ] && . "${0%/*}/linux_terminal.sh"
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
# 2.0.7: the newest NumPy and SciPy need a processor with SSE4.2 (most PCs since about 2011).
# On an older one they stop with "Illegal instruction", so it gets the last versions that work there.
old_cpu() { [ "$(uname -m)" = x86_64 ] && [ -r "${CPUINFO:-/proc/cpuinfo}" ] && ! grep -qw sse4_2 "${CPUINFO:-/proc/cpuinfo}"; }
older_packages() {
    echo " Older processor: installing the NumPy and SciPy versions that work on it..."
    ./.venv/bin/python -m pip install "numpy<2.4" "scipy<1.17"
}
if old_cpu; then
    older_packages || { echo " *** Package install FAILED"; pause_exit 1; }
fi
./.venv/bin/python -m pip install -r requirements.txt || { echo " *** Package install FAILED"; pause_exit 1; }
# whatever /proc/cpuinfo says: if they don't load, try the older ones
./.venv/bin/python -c "import numpy, scipy.signal" >/dev/null 2>&1 || older_packages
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

# 2.0.7: offer a shortcut on the desktop (Enter = yes)
desk="$(xdg-user-dir DESKTOP 2>/dev/null)"
[ -n "$desk" ] && [ "$desk" != "$HOME" ] || desk="$HOME/Desktop"
if [ -d "$desk" ]; then
    echo
    read -r -p " Would you like an HF Courier shortcut on your desktop? [Y/n] " ans
    case "$ans" in
        [nN]*) echo " No shortcut added." ;;
        *) if cp HFCourier.desktop "$desk/HFCourier.desktop" && chmod +x "$desk/HFCourier.desktop"; then
               # some desktops ask "allow launching?" unless the shortcut is marked trusted
               gio set "$desk/HFCourier.desktop" metadata::trusted true 2>/dev/null
               echo " Shortcut added to your desktop."
           else
               echo " Could not add the shortcut (HF Courier is still in your applications menu)."
           fi ;;
    esac
fi

echo
echo " Done. Start HF Courier from your applications menu (Ham Radio / Internet),"
echo " or double-click start_hfcourier.sh."
pause_exit 0
