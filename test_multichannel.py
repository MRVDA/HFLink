# HFLink - Copyright (C) 2026 MRVDA (github.com/MRVDA/HFLink)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.7 channel tests: two sessions at once on different channels, Get file from up to 4
stations, the passband check on an older radio. Usage: python test_multichannel.py"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from scipy.signal import ellip, sosfilt
import hflink as H
import sim_test as S

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-52s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def got_file(ms, c, data):
    return any(m.get("files") and m["files"][0][1] == data for m in ms.events(c, "message"))


def parallel_sessions(snr=8):
    calls = ["W7QQQ", "W7BBB", "N7CCC", "W7KKK"]
    rng = np.random.default_rng(2)
    d1 = bytes(rng.integers(0, 256, 2000, dtype=np.uint8))
    d2 = bytes(rng.integers(0, 256, 2000, dtype=np.uint8))
    ms = S.MultiSim(calls, snr, seed=12)
    for a in calls:
        for b in calls:
            if a != b:
                ms.st[a]._hear(b, snr, 0.0)
    ms.st["W7QQQ"].cmd_send_msg("W7BBB", "one", "", [("a.bin", d1)], 0)
    ms.run(4)
    ms.st["N7CCC"].cmd_send_msg("W7KKK", "two", "", [("b.bin", d2)], ms.t)
    chs = {}

    def watch():
        for c in ("W7QQQ", "N7CCC"):
            if ms.st[c].state == "connected":
                chs[c] = ms.st[c].sess_ch
        return got_file(ms, "W7BBB", d1) and got_file(ms, "W7KKK", d2)
    ms.run(1500, stop=watch)
    both = got_file(ms, "W7BBB", d1) and got_file(ms, "W7KKK", d2)
    t_both = ms.t
    check("two transfers at once, both delivered", both, "%.0f s, channels %s" % (
        t_both, {k: H.CH_NAMES[v] for k, v in chs.items()}))
    check("second transfer moved to another channel", len(set(chs.values())) == 2, str(chs))
    latched = [c for c in calls if any(e == "flamp" and k.get("on") for e, k in ms.ev[c])]
    check("two HFLink links at once are not taken for FLAMP", not latched, str(latched))
    # one alone, for comparison
    ms1 = S.MultiSim(calls[:2], snr, seed=12)
    ms1.st["W7QQQ"]._hear("W7BBB", snr, 0)
    ms1.st["W7QQQ"].cmd_send_msg("W7BBB", "one", "", [("a.bin", d1)], 0)
    ms1.run(900, stop=lambda: got_file(ms1, "W7BBB", d1))
    print("   (one transfer alone took %.0f s; two in a row would be about %.0f s)" % (ms1.t, 2 * ms1.t))


def fill(n_holders, js8ch, snr=6, size=2000, seed=3):
    holders = ["W7AAA", "W7BBB", "N7CCC", "W7KKK"][:n_holders]
    calls = ["W7QQQ"] + holders
    blob = bytes(np.random.default_rng(seed).integers(0, 256, size, dtype=np.uint8))
    cfgs = {}
    for c in calls:
        d = tempfile.mkdtemp(prefix="hfl_%s_" % c)
        cfgs[c] = dict(rx_dir=d, js8_channels=js8ch, network=True)   # 1.9.9: holders need Network ON
        if c in holders:
            with open(os.path.join(d, "Bulletin.b2s"), "wb") as f:
                f.write(blob)
    ms = S.MultiSim(calls, snr, cfgs=cfgs, seed=seed)
    ms.st["W7QQQ"].cmd_get_file("bulletin.b2s", 0)
    ms.run(1800, stop=lambda: any(k["what"] in ("done", "failed") for k in ms.events("W7QQQ", "fill"))
           and not any(ms.tx.values()))
    ev = ms.events("W7QQQ", "fill")
    st = [k for k in ev if k["what"] == "start"]
    end = [k for k in ev if k["what"] == "done"]
    ok = any(f["data"] == blob for f in ms.events("W7QQQ", "file"))
    return ok, (end[0]["secs"] if end else None), (st[0]["holders"] if st else [])


def fills():
    res = {}
    for n, j in ((1, False), (2, False), (4, True)):
        ok, secs, hs = fill(n, j)
        res[n] = secs
        check("Get file 2000 bytes from %d station(s)" % n, ok, "fill %s s, from %s" % (
            "%.0f" % secs if secs else "-", hs))
    if res.get(1) and res.get(4):
        print("   (4 stations: %.1fx faster than 1)" % (res[1] / res[4]))


def passband():
    """A radio with a 2.1 kHz filter (350-2450 Hz): channel 4 must drop out, 1-3 stay."""
    e = H.Engine(dict(call="W7QQQ", js8_channels=True))
    sos = ellip(8, 1, 60, [350, 2450], btype="bandpass", fs=H.FS, output="sos")
    rng = np.random.default_rng(1)
    zi = np.zeros((sos.shape[0], 2))
    t = 0.0
    while t < 90:
        y, zi = sosfilt(sos, rng.normal(0, 0.1, 800), zi=zi)
        e.feed(y, t)
        t += 0.1
    check("older radio (2.1 kHz filter): channel 4 left out", e.pb_off == {4}, "left out: %s" % sorted(e.pb_off))
    e2 = H.Engine(dict(call="W7QQQ", js8_channels=True))
    t = 0.0
    while t < 90:
        e2.feed(rng.normal(0, 0.1, 800), t)
        t += 0.1
    check("normal radio: all 4 channels kept", not e2.pb_off, str(sorted(e2.pb_off)))


if __name__ == "__main__":
    w = time.time()
    passband()
    parallel_sessions()
    fills()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad), " (%.0f s)" % (time.time() - w))
