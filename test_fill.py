# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""File fill test: a station asks for a file by name; stations that have it in Received files
offer it, and the two best send different blocks at the same time (1500 Hz and 850 Hz).
Usage: python test_fill.py [snr] [size]"""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S


def fill_test(snr=6, size=2000, holders=("W7AAA", "W7BBB"), others=("N7CCC",), seed=3, limit=1800):
    calls = ["W7QQQ"] + list(holders) + list(others)
    blob = bytes(np.random.default_rng(seed).integers(0, 256, size, dtype=np.uint8))
    cfgs = {}
    for c in calls:
        d = tempfile.mkdtemp(prefix="hfl_%s_" % c)
        cfgs[c] = dict(rx_dir=d, network=True)        # 1.9.9: Get file holders need Network ON
        if c in holders:
            with open(os.path.join(d, "Bulletin_1214.b2s"), "wb") as f:
                f.write(blob)
    ms = S.MultiSim(calls, snr, cfgs=cfgs, seed=seed)
    R = ms.st["W7QQQ"]
    R.cmd_get_file("bulletin_1214.b2s", 0)
    w0 = time.time()
    ms.run(limit, stop=lambda: any(k["what"] in ("done", "failed") for k in ms.events("W7QQQ", "fill"))
           and not any(ms.tx.values()))
    ev = ms.events("W7QQQ", "fill")
    start = [k for k in ev if k["what"] == "start"]
    files = ms.events("W7QQQ", "file")
    ok = bool(files and files[0]["data"] == blob)
    end = [k for k in ev if k["what"] in ("done", "failed")]
    tx = {c: len(ms.events(c, "tx_frame")) for c in calls}
    print("fill %+d dB, %d bytes, %d holder(s): %s  from %s  fill %s  total %.0f s  tx %s  (cpu %.0f s)" % (
        snr, size, len(holders), "OK" if ok else "FAILED", start[0]["holders"] if start else None,
        ("%.0f s" % end[0]["secs"]) if end and end[0]["what"] == "done" else (end[0]["why"] if end else "?"),
        ms.t, tx, time.time() - w0), flush=True)
    return ok


if __name__ == "__main__":
    snr = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    size = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
    fill_test(snr, size)
    fill_test(snr, size, holders=("W7AAA",), others=("W7BBB", "N7CCC"))
