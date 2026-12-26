#!/usr/bin/env python3
# HF Courier - test_answer.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.4: a called station answers within a few seconds even when its receiver is holding a weak
"maybe a frame" that never finishes (noise, or a frame cut up by network delays). Before, that held
the answer until the caller had given up (seen on two PCs over the home network)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H
import sim_test as S

ok = True
def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("%s %s %s" % ("OK  " if cond else "FAIL", name, extra))

def trial(stuck):
    ms = S.MultiSim(["W7AAA", "W7BBB"], 10, seed=5)
    A, B = ms.st["W7AAA"], ms.st["W7BBB"]
    if stuck:                                  # a weak, never-finishing candidate on B's receivers
        for r in B.rxs.values():
            of = r.feed
            def feed(x, r=r, of=of):
                out = of(x)
                if not any(c.get("junk") for c in r.cands):
                    r.cands.append(dict(pos=r.end, foff=0.0, pid=0, score=1.0, need=r.end + 10 ** 9, junk=True))
                return out
            r.feed = feed
    A.cmd_connect("W7BBB", 0.0)
    ms.run(60, stop=lambda: A.state == "connected")
    heard = [k for k in ms.events("W7BBB", "heard") if k["type"] == "CONREQ"]
    acks = [k for k in ms.events("W7BBB", "tx_frame") if k["type"] == "CONACK"]
    return A.state == "connected", ms.t, len(ms.events("W7AAA", "tx_frame"))

for stuck in (False, True):
    con, t, ntx = trial(stuck)
    chk("%s: connects on the first call" % ("stuck 'maybe a frame' on the called station" if stuck else "clean"),
        con and t < 20, "connected=%s after %.0f s, caller sent %d frame(s)" % (con, t, ntx))

# the caller with a stuck "maybe a frame" too: its retries must not wait for it
ms = S.MultiSim(["W7AAA", "W7BBB"], 10, seed=5, links=set())      # B can't hear A: A has to retry
A = ms.st["W7AAA"]
for r in A.rxs.values():
    of = r.feed
    def feed(x, r=r, of=of):
        out = of(x)
        if not any(c.get("junk") for c in r.cands):
            r.cands.append(dict(pos=r.end, foff=0.0, pid=0, score=1.0, need=r.end + 10 ** 9, junk=True))
        return out
    r.feed = feed
A.cmd_connect("W7BBB", 0.0)
ms.run(70, stop=lambda: A.state == "idle" and ms.t > 5)
n = len([k for k in ms.events("W7AAA", "tx_frame") if k["type"] == "CONREQ"])
chk("connecting: the caller's retries go out on time with a stuck weak signal",
    n == A.CONNECT_TRIES + 1 and ms.t < 60, "%d calls in %.0f s" % (n, ms.t))

print("ALL OK" if ok else "SOME FAILED")
