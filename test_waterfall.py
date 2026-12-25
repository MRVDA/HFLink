#!/usr/bin/env python3
# HF Courier - test_waterfall.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.2: the waterfall's colours stay steady through a transmission (no bright yellow afterwards)."""
import numpy as np
import hfcourier as H

ok = True
def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("%s %s %s" % ("OK  " if cond else "FAIL", name, extra))

class W:                                   # the waterfall parts of the main window, without a screen
    WF_SMOOTH = H.App.WF_SMOOTH
    _wf_level = H.App._wf_level
    _wf_smooth_row = H.App._wf_smooth_row
    _wf_skip_row = H.App._wf_skip_row
    _wf_image = H.App._wf_image
    def __init__(self, smooth):
        self.cfg = dict(wf_smooth=smooth, js8_channels=False)
        self.engine = None
        self.wf = np.zeros((110, int(round((H.WF_HI - H.WF_LO) / (H.FS / 1024)))))
    def push(self, raw, tx=False):         # same steps as the window's _poll
        skip = self._wf_skip_row(raw, tx)
        row = raw if skip else self._wf_smooth_row(raw)
        if skip:
            self._wf_prev = None
        self.wf = np.roll(self.wf, 1, 0); self.wf[0] = row
        sk = getattr(self, "wf_skip", None)
        if sk is None or len(sk) != self.wf.shape[0]:
            sk = self.wf_skip = np.zeros(self.wf.shape[0], bool)
        self.wf_skip = np.roll(sk, 1); self.wf_skip[0] = skip
        return self._wf_image(400)

rng = np.random.default_rng(1)
nb = W("Medium").wf.shape[1]
noise = lambda: -40 + rng.normal(0, 3, nb)        # band noise
muted = lambda: -150 + rng.normal(0, 1, nb)       # radio's receive audio while keyed

for smooth in ("Off", "Medium", "High"):
    for how in ("our own transmission", "another program transmitting (no PTT flag)"):
        w = W(smooth)
        for _ in range(110):
            img = w.push(noise())
        before = img[:10].astype(float).mean()
        for _ in range(40):                        # ~20 s of transmitting
            w.push(muted(), tx=(how == "our own transmission"))
        img = w.push(noise())
        for _ in range(4):
            img = w.push(noise())
        after = img[:5].astype(float).mean()
        chk("%s, %s: colours back to normal right after" % (smooth, how),
            abs(after - before) < 0.25 * before + 3, "before %.0f after %.0f" % (before, after))
        chk("%s, %s: the transmission shows as a dark band" % (smooth, how),
            img[10:40].astype(float).mean() < 0.3 * before + 3)

print("ALL OK" if ok else "SOME FAILED")
