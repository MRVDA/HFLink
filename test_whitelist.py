#!/usr/bin/env python3
# HF Courier - test_whitelist.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.4: the white list is an off-by-default checkbox; importing a roster never turns it on."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H
g = [dict(call="W7AAA"), dict(call="W7BBB")]
def e(**c): return H.Engine(H._wl_migrate(dict(call="W7QQQ", group=g, **c)), lambda a, **k: None)
ok = True
for name, cond in [
    ("default with a roster imported: everyone allowed", e().allowed("N7CCC")),
    ("old saved 'auto' with a roster: box off, everyone allowed", e(wl_mode="auto").allowed("N7CCC")),
    ("old saved 'roster': box on", not e(wl_mode="roster").allowed("N7CCC")),
    ("box on: roster station allowed", e(wl_on=True).allowed("W7AAA")),
    ("box on: unknown station turned away", not e(wl_on=True).allowed("N7CCC")),
    ("box on: also-allow works", e(wl_on=True, wl_extra="N7CCC").allowed("N7CCC"))]:
    ok &= bool(cond); print("OK  " if cond else "FAIL", name)
print("ALL OK" if ok else "SOME FAILED")
