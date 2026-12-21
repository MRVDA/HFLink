# UVLink - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/UVLink)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Dark, low-glare themes. STOP is always red and the transmit light looks the same in every theme."""

# name: (group, background, panel, accent, accent2, text)
THEMES = {
    "Rose":          ("Ladies",    "#211A22", "#2C222D", "#C98BA6", "#A89BC9", "#E8DCE4"),
    "Lavender dusk": ("Ladies",    "#1C1A26", "#26233A", "#B4A3E0", "#8FB3C9", "#E2DEF0"),
    "Teal garden":   ("Ladies",    "#16201F", "#1F2B2A", "#7FBFB2", "#D9A7A0", "#DDE8E5"),
    "Brass":         ("Gentlemen", "#161B24", "#1F2633", "#C9A45C", "#7D93B0", "#E0E3E8"),
    "Hunter green":  ("Gentlemen", "#141A16", "#1C241F", "#6F9A7A", "#C9A45C", "#DFE6E0"),
    "Mahogany":      ("Gentlemen", "#1E1614", "#2A1E1B", "#B5714E", "#C9B38A", "#EAE0D8"),
    "Olive drab":    ("Tactical",  "#121410", "#1B1E17", "#7E8B5A", "#B39B72", "#D9DBCF"),
    "Desert":        ("Tactical",  "#17150F", "#221F17", "#C2A878", "#8C7B5A", "#E6DFCF"),
    "Maritime":      ("Tactical",  "#0F151B", "#172029", "#5F7F99", "#9AA8B5", "#D7DEE5"),
    "Night (red)":   ("Tactical",  "#0A0000", "#160404", "#9E1F1F", "#7A1818", "#C83A3A"),
}
DEFAULT = "Olive drab"
GROUPS = ["Ladies", "Gentlemen", "Tactical"]


def _mix(a, b, t):
    a = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def palette(name):
    g, bg, panel, acc, acc2, text = THEMES.get(name, THEMES[DEFAULT])
    night = name.startswith("Night")
    if night:
        acc = "#4A0C0C"
    return {
        "bg": bg, "panel": panel, "panel2": _mix(panel, text, 0.08), "accent": acc, "accent2": acc2,
        "text": text, "muted": _mix(text, bg, 0.45), "on_accent": "#E04848" if night else bg,
        "stop": "#5A0E0E" if night else "#C0392B", "stop_text": "#E04848" if night else "#FFFFFF",
        "tx": "#B02E2E" if night else "#FFD34D", "rx": _mix(panel, text, 0.25),
        "warn_bg": _mix(bg, acc2, 0.18), "warn_border": acc2, "emerg": "#9E1F1F" if night else "#C0392B",
        "entry": _mix(bg, panel, 0.5),
    }


def names_grouped():
    out = []
    for g in GROUPS:
        out += ["%s · %s" % (g, n) for n, v in THEMES.items() if v[0] == g]
    return out
