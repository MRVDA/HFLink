# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Channel-plan simulation for 1.9.7 (prototype test, nothing in HF Courier changed).
Plan: 600 / 1200 / 1800 / 2400 Hz, 500 Hz each. Each receiver uses a steep bandpass for its
channel, then shifts it to 1500 Hz for the normal modem.
Scenarios per channel: alone; all four channels busy; FLAMP MFSK32 at 900 Hz; old radio
with a 2.4 kHz filter (300-2700). Also the original plan's channel 4 (2550 Hz) on the old radio.
Usage: python test_channels.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from scipy.signal import butter, sosfilt
import hfcourier as H

FS = H.FS
PLAN = [600, 1200, 1800, 2400]


def radio_filter(lo, hi):
    return butter(8, [lo, hi], btype="bandpass", fs=FS, output="sos")


RADIO_3K = radio_filter(200, 3000)
RADIO_24 = radio_filter(300, 2700)


def chan_filter(c):
    return butter(10, [c - 270, c + 270], btype="bandpass", fs=FS, output="sos")


def frames_stream(c, n, rng, lvl):
    """Back-to-back random HF Courier frames on channel c, about n samples long."""
    out = []
    tot = 0
    while tot < n:
        pay = bytes(rng.integers(0, 256, H.LEVELS[lvl]["maxp"], dtype=np.uint8))
        x = H.build_frame(H.T_DATA, lvl, 0, 3, int(rng.integers(0, 200)), 0, pay)
        x = H.shift_audio(x, c - 1500)
        gap = np.zeros(int(rng.uniform(0.1, 0.6) * FS))
        out += [x, gap]
        tot += len(x) + len(gap)
    return np.concatenate(out)[:n]


def mfsk32(center, n, rng):
    """FLAMP-style MFSK32: 16 tones, 31.25 Hz apart, 31.25 baud, continuous phase."""
    sym = int(FS / 31.25)
    k = rng.integers(0, 16, n // sym + 1)
    f = np.repeat(center + (k - 7.5) * 31.25, sym)[:n]
    ph = 2 * np.pi * np.cumsum(f) / FS
    return np.sin(ph).astype(np.float32)


def rms(x):
    return np.sqrt(np.mean(np.asarray(x, float) ** 2))


def trial(c, lvl, snr, rng, others=False, flamp=False, radio=RADIO_3K):
    pay = bytes(rng.integers(0, 256, H.LEVELS[lvl]["maxp"], dtype=np.uint8))
    x = H.build_frame(H.T_DATA, lvl, 0, 7, 9, 0, pay)
    x = H.shift_audio(x, c - 1500)
    p = rms(x)
    lead = int(rng.uniform(0.4, 1.0) * FS)
    sig = np.concatenate([np.zeros(lead), x, np.zeros(FS)])
    n = len(sig)
    if others:
        for o in PLAN:
            if o != c:
                s = frames_stream(o, n, rng, lvl)
                sig += s * (p / max(rms(s[s != 0]), 1e-9))
    if flamp:
        m = mfsk32(900, n, rng)
        sig += m * (p / rms(m))
    # noise: SNR measured in 2500 Hz, as everywhere in the HF Courier tests
    sig += rng.normal(0, p / np.sqrt(10 ** (snr / 10) * 2500 / (FS / 2)), n)
    sig = sosfilt(radio, sig)
    y = sosfilt(chan_filter(c), sig)
    sh = H.Shifter(1500 - c)
    r = H.Receiver()
    got = []
    for i in range(0, n, 800):
        got += r.feed(sh(y[i:i + 800]))
    return any(f.type == H.T_DATA and f.seq == 9 and f.payload == pay for f in got)


def rate(c, lvl, snr, trials, **kw):
    rng = np.random.default_rng(int(c * 7 + lvl * 101 + (snr + 50) * 13 + len(kw) * 17))
    return sum(trial(c, lvl, snr, rng, **kw) for _ in range(trials))


if __name__ == "__main__":
    T = int(os.environ.get("HFL_TRIALS", "6"))
    tests = [("alone, 3 kHz radio", {}),
             ("all 4 channels busy", dict(others=True)),
             ("FLAMP MFSK32 at 900 Hz", dict(flamp=True)),
             ("old radio, 2.4 kHz filter", dict(radio=RADIO_24))]
    for lvl, snrs in ((2, (-3, 3)), (5, (12, 20))):
        print("\nLevel HF%d (%s), frames decoded out of %d" % (lvl, "8-MFSK" if lvl < 4 else "OFDM QPSK 3/4", T))
        print("%-28s" % "" + "".join("%6d Hz %+3d dB" % (c, s) for c in PLAN for s in snrs[:1]))
        for name, kw in tests:
            cells = []
            for c in PLAN:
                cells.append(" ".join("%d/%d" % (rate(c, lvl, s, T, **kw), T) for s in snrs))
            print("%-28s %s" % (name, "   ".join("%-9s" % x for x in cells)), flush=True)
        print("%-28s %s   (original plan's channel 4, 2300-2800 Hz)" % (
            "2550 Hz on old 2.4k radio", " ".join("%d/%d" % (rate(2550, lvl, s, T, radio=RADIO_24), T)
                                                  for s in snrs)), flush=True)
        print("%-28s %s" % ("2550 Hz on 3 kHz radio", " ".join("%d/%d" % (rate(2550, lvl, s, T), T)
                                                               for s in snrs)), flush=True)
