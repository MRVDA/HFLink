#!/usr/bin/env bash
{
[ -f "${0%/*}/linux_terminal.sh" ] && . "${0%/*}/linux_terminal.sh"            
here="$(cd "$(dirname "$0")" && pwd)"
ver_of_zip() { unzip -p "$1" '*hfcourier.py' 2>/dev/null | grep -m1 '^VERSION' | cut -d'"' -f2; }
key() { echo "$1" | grep -o '[0-9]\+' | awk '{printf "%05d.", $1}'; }
installed="$(grep -m1 '^VERSION' "$here/hfcourier.py" 2>/dev/null | cut -d'"' -f2)"
rows=()
for z in "$HOME"/Downloads/HFCourier*.zip; do
  [ -e "$z" ] || continue
  v="$(ver_of_zip "$z")"; rows+=("$(key "${v:-0}")|${v:-?}|$z")
done
[ ${#rows[@]} -eq 0 ] && { echo "No HF Courier zip found in ~/Downloads"; read -r -p "Press Enter..." _; exit 1; }
IFS=$'\n' rows=($(printf '%s\n' "${rows[@]}" | sort -r)); unset IFS
echo; echo "Installed now: HF Courier ${installed:-?}"; echo
i=1; for r in "${rows[@]}"; do
  v="$(echo "$r" | cut -d'|' -f2)"; z="$(echo "$r" | cut -d'|' -f3)"
  m=""; [ "$v" = "$installed" ] && m="  (installed)"
  printf "  %d) %-12s %s%s\n" "$i" "$v" "$(basename "$z")" "$m"; i=$((i+1))
done
echo; read -r -p "Which one to install? (number, Enter = cancel) " n
[ -z "$n" ] && { echo "Nothing installed."; exit 0; }
r="${rows[$((n-1))]}"; [ -z "$r" ] && { echo "No such number."; exit 1; }
v="$(echo "$r" | cut -d'|' -f2)"; z="$(echo "$r" | cut -d'|' -f3)"
if [ -n "$installed" ] && [[ "$(key "$v")" < "$(key "$installed")" ]]; then
  read -r -p "$v is OLDER than the installed $installed. Install it anyway? (y/N) " ok
  [[ "$ok" =~ ^[yY] ]] || { echo "Nothing installed."; exit 0; }
fi
tmp=$(mktemp -d); unzip -q -o "$z" -d "$tmp"
chmod -R u+rwX "$tmp" 2>/dev/null
src=$(dirname "$(find "$tmp" -name hfcourier.py | head -1)")
[ -f "$src/hfcourier.py" ] || { echo "That zip does not contain hfcourier.py"; exit 1; }
(cd "$src" && find . -mindepth 1 -maxdepth 1 ! -name .venv ! -name .python.txt -exec cp -R {} "$here/" \;)
# HF Courier update (settings are kept)                 
rm -rf "$tmp"; chmod +x "$here"/*.sh "$here"/*.command 2>/dev/null
echo "HF Courier is now version $(grep -m1 '^VERSION' "$here/hfcourier.py" | cut -d'"' -f2)"
read -r -p "Press Enter to close..." _
exit 0
# Lists the HF Courier zips in ~/Downloads and installs the one you choose over this folder.
# Settings, roster and received files are kept (they live in your home folder).
# 2.0.6: the script is one { ... } block, so bash reads all of it before it runs: it copies a new
# apply_update.sh over itself. The line above the rm line is padded so an older copy of this script
# (which bash keeps reading at the same place) finishes with the same last steps. chmod -R u+rwX
# repairs zips whose folder couldn't be opened on Linux/Mac (2.0.4-2.0.6 builds before the fix).
}
