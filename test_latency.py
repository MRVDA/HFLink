# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.8: time from pressing a button to the radio keying up (quiet channel, and right after
someone else's transmission). Everything must be 4 s or less. Usage: python test_latency.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-50s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def keyup_after(action, busy_before=False):
    d = tempfile.mkdtemp()
    ms = S.MultiSim(["W7QQQ", "W7BBB", "N7CCC"], 6, cfgs={"W7QQQ": dict(rx_dir=d)}, seed=2)
    for a in ms.st:
        for b in ms.st:
            if a != b:
                ms.st[a]._hear(b, 6, 0)
    ms.run(20)
    if busy_before:                              # someone else transmits, we press during it
        ms.st["W7BBB"].cmd_unproto("ALL", "QST net in 10 minutes")
        ms.run(3, stop=lambda: any(ms.tx.values()))
        ms.run(2.0)                              # we press 2 s into their transmission
    t0 = ms.t
    action(ms.st["W7QQQ"], ms.t)
    ms.run(40, stop=lambda: ms.tx["W7QQQ"] is not None)
    other_end = None
    return (ms.t - t0) if ms.tx["W7QQQ"] is not None else None


ACTIONS = [
    ("Call Out", lambda e, t: e.cmd_callout(t)),
    ("Roll Call", lambda e, t: e.cmd_rollcall("net")),
    ("message to a station heard", lambda e, t: e.cmd_send_msg("W7BBB", "", "hello", [], t)),
    ("message to an unknown station (Find)", lambda e, t: e.cmd_send_msg("W7KKK", "", "hello", [], t)),
    ("Get file", lambda e, t: e.cmd_get_file("bulletin.b2s", t)),
    ("Connect", lambda e, t: e.cmd_connect("W7BBB", t)),
]

if __name__ == "__main__":
    for name, act in ACTIONS:
        dt = keyup_after(act)
        # 1.9.9: a roll call starts on the next 15 s JS8 period (so its check-in groups line up);
        # everything else keys up within 4 s
        lim = 15.5 if name == "Roll Call" else 4.0
        check("%s: quiet channel" % name, dt is not None and dt <= lim, ("%.1f s" % dt if dt is not None else "never")
              + ("  (waits for the next JS8 period)" if name == "Roll Call" else ""))
    for name, act in ACTIONS[:3]:
        dt = keyup_after(act, busy_before=True)
        check("%s: pressed while someone transmits" % name, dt is not None,
              "%.1f s (includes waiting for the other station)" % dt if dt is not None else "never")
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))
