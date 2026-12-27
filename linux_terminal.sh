# 2.0.8: sourced at the top of the Linux scripts that need a window (password, questions).
# Double-clicked with "Run" there is no window, so open one and start the script again in it.
if [ -z "$HFC_TERM" ] && [ ! -t 0 ] && [ ! -t 1 ] && [ -n "$DISPLAY$WAYLAND_DISPLAY" ] && [ "$(uname -s)" = Linux ]; then
    hfc_self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
    for hfc_t in gnome-terminal mate-terminal xfce4-terminal konsole x-terminal-emulator lxterminal xterm; do
        command -v "$hfc_t" >/dev/null 2>&1 || continue
        case "$hfc_t" in
            gnome-terminal) "$hfc_t" -- env HFC_TERM=1 bash "$hfc_self" "$@" ;;
            mate-terminal|xfce4-terminal) "$hfc_t" -x env HFC_TERM=1 bash "$hfc_self" "$@" ;;
            lxterminal) "$hfc_t" -e "env HFC_TERM=1 bash \"$hfc_self\"" ;;
            *) "$hfc_t" -e env HFC_TERM=1 bash "$hfc_self" "$@" ;;
        esac && exit 0
    done
    command -v notify-send >/dev/null 2>&1 && notify-send "HF Courier" "Please choose Run in Terminal."
fi
