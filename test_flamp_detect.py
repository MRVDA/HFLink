# HFLink - Copyright (C) 2026 MRVDA (github.com/MRVDA/HFLink)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Prototype: automatic FLAMP (MFSK32) detection -> channels 1 and 2 off while it's heard.
Nothing in HFLink is changed; this tests the detector and the channel on/off rule.

Detector (receive only): every 32 ms, a 256-point FFT (31.25 Hz bins = MFSK32's tone spacing).
In each window it looks inside FLAMP's range (center +/- 315 Hz) for one strong tone.
Over the last 8 s it says "FLAMP" when:
  * most windows have a single strong tone well above the noise,
  * those tones spread across the MFSK32 width (>= 11 of the 16 tone spots),
  * almost none fall outside MFSK32's 16 tones (so two HFLink channels side by side don't count),
  * and the tones sit around FLAMP's center.
Channels 1-2 go off on detection and come back after HOLD_S seconds without it."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hflink as H

FS = H.FS
WIN = 256                       # 32 ms
HOLD_S = 60.0
LOOK_S = 8.0


class FlampDetector:
    def __init__(self, center=900.0):
        self.set_center(center)
        self.hist = []          # per window: tone index (0-15), -1 = none, -2 = tone outside MFSK32
        self.buf = np.zeros(0)
        self.last_seen = -1e9
        self.ch12_off = False
        self.noise = None

    def set_center(self, c):
        self.center = c
        self.tones = c + (np.arange(16) - 7.5) * 31.25
        self.lo, self.hi = c - 340, c + 340

    def feed(self, x, now):
        self.buf = np.concatenate([self.buf, x])
        w = np.hanning(WIN)
        f = np.fft.rfftfreq(WIN, 1 / FS)
        band = (f >= self.lo) & (f <= self.hi)
        while len(self.buf) >= WIN:
            seg, self.buf = self.buf[:WIN], self.buf[WIN:]
            p = np.abs(np.fft.rfft(seg * w)) ** 2
            pb = p[band]
            med = np.median(p[(f > 250) & (f < 3000)])
            self.noise = med if self.noise is None else 0.98 * self.noise + 0.02 * med
            k = int(np.argmax(pb))
            pk = pb[max(0, k - 1):k + 2].sum()
            fk = f[band][k]
            strong = pk > 6.5 * self.noise and pk > 0.4 * pb.sum()
            if not strong:
                self.hist.append(-1)
            else:
                d = np.abs(self.tones - fk)
                self.hist.append(int(np.argmin(d)) if d.min() <= 16 else -2)
        n = int(LOOK_S * FS / WIN)
        self.hist = self.hist[-n:]
        if len(self.hist) == n and self._is_flamp():
            self.last_seen = now
        was = self.ch12_off
        self.ch12_off = now - self.last_seen < HOLD_S
        return None if was == self.ch12_off else ("OFF" if self.ch12_off else "ON")

    def _is_flamp(self):
        h = np.array(self.hist)
        tone = h[h >= 0]
        if len(tone) < 0.5 * len(h):               # a single strong tone most of the time
            return False
        if np.sum(h == -2) > 0.1 * len(h):          # tones outside the MFSK32 grid: not FLAMP
            return False
        cnt = np.bincount(tone, minlength=16)
        if np.sum(cnt >= 2) < 12:                   # spread across the MFSK32 width
            return False
        if cnt.max() > 0.25 * len(tone):            # no single steady tone (CW, carriers)
            return False
        return abs(np.mean(tone) - 7.5) < 2.5       # centered on FLAMP's spot


# ---------------------------------------------------------------- band signals
def mfsk32(center, n, rng, foff=0.0):
    sym = int(FS / 31.25)
    k = rng.integers(0, 16, n // sym + 1)
    fr = np.repeat(center + foff + (k - 7.5) * 31.25, sym)[:n]
    return np.sin(2 * np.pi * np.cumsum(fr) / FS)


def hflink_traffic(ch_center, n, rng, levels=(1, 2, 5)):
    out, tot = [], 0
    while tot < n:
        lvl = int(rng.choice(levels))
        pay = bytes(rng.integers(0, 256, H.LEVELS[lvl]["maxp"], dtype=np.uint8))
        x = H.shift_audio(H.build_frame(H.T_DATA, lvl, 0, 3, 1, 0, pay), ch_center - 1500)
        x = x / np.sqrt(np.mean(x ** 2))
        g = np.zeros(int(rng.uniform(0.3, 1.5) * FS))
        out += [x, g]
        tot += len(x) + len(g)
    return np.concatenate(out)[:n]


def js8(center, n, rng):          # 8-GFSK, 6.25 Hz spacing, 6.25 baud (JS8 Normal)
    sym = FS * 16 // 100
    k = rng.integers(0, 8, n // sym + 1)
    fr = np.repeat(center + k * 6.25, sym)[:n]
    return np.sin(2 * np.pi * np.cumsum(fr) / FS)


def psk31(center, n, rng):
    sym = FS * 32 // 1000
    b = np.repeat(np.cumprod(np.where(rng.random(n // sym + 1) < 0.5, -1, 1)), sym)[:n]
    t = np.arange(n) / FS
    return b * np.sin(2 * np.pi * center * t)


def cw(center, n, rng):
    t = np.arange(n) / FS
    key = np.repeat(rng.random(n // 480 + 1) < 0.5, 480)[:n]
    return key * np.sin(2 * np.pi * center * t)


def olivia8_500(center, n, rng):  # 8 tones, 62.5 Hz apart, 31.25 baud
    sym = int(FS / 31.25)
    k = rng.integers(0, 8, n // sym + 1)
    fr = np.repeat(center + (k - 3.5) * 62.5, sym)[:n]
    return np.sin(2 * np.pi * np.cumsum(fr) / FS)


def noise_for(snr, n, rng):
    """Noise so a unit-power signal has this SNR in 2500 Hz."""
    return rng.normal(0, np.sqrt(1 / (10 ** (snr / 10) * 2500 / (FS / 2))), n)


def run(segments, rng, center=900.0, step=0.1):
    """segments: list of (seconds, label, signal function(n) -> audio incl. noise)."""
    d = FlampDetector(center)
    t = 0.0
    events = []
    timeline = []
    for secs, label, gen in segments:
        n = int(secs * FS)
        x = gen(n)
        m = int(step * FS)
        start = t
        for i in range(0, n, m):
            ev = d.feed(x[i:i + m], t)
            if ev:
                events.append((round(t, 1), ev, label))
            t += step
        timeline.append((start, t, label))
    return events, timeline


if __name__ == "__main__":
    rng = np.random.default_rng(7)
    S = 6                                          # dB, a typical HF signal
    q = lambda n: noise_for(S, n, rng)

    print("1) Things that are NOT FLAMP (channels 1-2 must stay on)")
    cases = [
        ("noise only", lambda n: q(n)),
        ("HFLink traffic on channel 1 (600 Hz)", lambda n: hflink_traffic(600, n, rng) + q(n)),
        ("HFLink traffic on channel 2 (1200 Hz)", lambda n: hflink_traffic(1200, n, rng) + q(n)),
        ("HFLink on channels 1 AND 2 at once", lambda n: hflink_traffic(600, n, rng) + hflink_traffic(1200, n, rng) + q(n)),
        ("HFLink slow mode (HF1) on ch 1 + ch 2", lambda n: hflink_traffic(600, n, rng, (1,)) + hflink_traffic(1200, n, rng, (1,)) + q(n)),
        ("JS8Call at 900 Hz", lambda n: js8(900, n, rng) + q(n)),
        ("PSK31 at 900 Hz", lambda n: psk31(900, n, rng) + q(n)),
        ("CW at 900 Hz", lambda n: cw(900, n, rng) + q(n)),
    ]
    for label, gen in cases:
        ev, _ = run([(180, label, gen)], rng)
        print("   %-42s %s" % (label, "false alarm at %s s" % ev[0][0] if ev else "OK, stayed on"))

    print("\n2) FLAMP MFSK32 at 900 Hz: how fast channels 1-2 turn off, by signal strength")
    for snr in (15, 6, 0, -3, -6, -9):
        ev, _ = run([(5, "quiet", lambda n: noise_for(snr, n, rng)),
                     (60, "FLAMP", lambda n: mfsk32(900, n, rng, rng.uniform(-10, 10)) + noise_for(snr, n, rng))], rng)
        off = [e for e in ev if e[1] == "OFF"]
        print("   SNR %+3d dB: %s" % (snr, ("off after %.1f s of FLAMP" % (off[0][0] - 5)) if off else "NOT detected"))

    print("\n3) A FLAMP transfer with gaps, mixed with other traffic, then quiet (one timeline)")
    def flamp_with_gaps(n):
        out = np.zeros(n)
        i = 0
        while i < n:
            on = int(rng.uniform(15, 40) * FS)
            out[i:i + on] = mfsk32(900, min(on, n - i), rng, 4)
            i += on + int(rng.uniform(2, 8) * FS)   # gaps between blocks / reports
        return out
    segs = [(60, "HFLink on ch1+ch2, JS8 at 1900", lambda n: hflink_traffic(600, n, rng) + hflink_traffic(1200, n, rng)
             + js8(1900, n, rng) + q(n)),
            (180, "FLAMP transfer with gaps + JS8 at 1900", lambda n: flamp_with_gaps(n) + js8(1900, n, rng) + q(n)),
            (120, "quiet again", lambda n: q(n)),
            (60, "HFLink on ch1+ch2 again", lambda n: hflink_traffic(600, n, rng) + hflink_traffic(1200, n, rng) + q(n))]
    ev, tl = run(segs, rng)
    for a, b, label in tl:
        print("   %5.0f-%4.0f s  %s" % (a, b, label))
    for t, e, label in ev:
        print("   at %5.1f s: channels 1-2 %s  (during: %s)" % (t, e, label))

    print("\n4) FLAMP moved to 1100 Hz in Settings")
    ev, _ = run([(5, "quiet", q), (40, "FLAMP at 1100", lambda n: mfsk32(1100, n, rng) + q(n))], rng, center=1100.0)
    print("   detector set to 1100 Hz:", "off after %.1f s" % (ev[0][0] - 5) if ev else "NOT detected")
    ev, _ = run([(5, "quiet", q), (40, "FLAMP at 1100", lambda n: mfsk32(1100, n, rng) + q(n))], rng, center=900.0)
    print("   detector left at 900 Hz:", "detected anyway" if ev else "not detected (the setting matters)")

    print("\n5) Olivia 8/500 at 900 Hz (another 500 Hz-wide data mode in the same spot)")
    ev, _ = run([(60, "Olivia", lambda n: olivia8_500(900, n, rng) + q(n))], rng)
    print("   ", "channels 1-2 off at %.1f s" % ev[0][0] if ev else "not treated as FLAMP")
