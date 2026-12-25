# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.1: a weak station (-5 dB) next to strong ones (+5 to +10 dB), at today's realistic spreads.
Get file from three holders (one weak) and a roll call with one weak check-in among strong ones."""
import os, sys, tempfile
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))


class Mixed(S.MultiSim):
    """Everyone hears everyone, but each station arrives at its own SNR (noise set for the weakest)."""
    def __init__(self, calls, snrs, **kw):
        self.snrs = snrs
        base = min(snrs.values())
        super().__init__(calls, base, **kw)
        self.gain = {c: 10 ** ((snrs.get(c, base) - base) / 20.0) for c in calls}
        for c, e in self.st.items():
            real = e.poll_tx
            def poll(now, real=real, c=c):
                a = real(now)
                return None if a is None else a * self.gain[c]
            e.poll_tx = poll


home = tempfile.mkdtemp()
data = bytes(np.random.default_rng(8).integers(0, 256, 2000, dtype=np.uint8))
pth = os.path.join(home, "map.b2s")
open(pth, "wb").write(data)
calls = ["W7AAA", "W7BBB", "N7CCC", "W7QQQ"]          # W7QQQ asks; N7CCC is the weak one
snrs = {"W7AAA": 8.0, "W7BBB": 6.0, "N7CCC": -5.0, "W7QQQ": 8.0}
cfgs = {c: dict(network=True, shared=[pth], rx_dir=os.path.join(home, c, "received")) for c in calls}
cfgs["W7QQQ"]["shared"] = []
ms = Mixed(calls, snrs, cfgs=cfgs, seed=11)
Q = ms.st["W7QQQ"]
for c in calls:
    for o in calls:
        if o != c:
            ms.st[c].heard[o] = (0.0, snrs[o])
Q.cmd_get_file("map.b2s", 0.0)
ms.run(600, stop=lambda: [k for k in ms.events("W7QQQ", "fill") if k.get("what") in ("done", "failed")])
done = [k for k in ms.events("W7QQQ", "fill") if k.get("what") == "done"]
start = [k for k in ms.events("W7QQQ", "fill") if k.get("what") == "start"]
files = [k for k in ms.events("W7QQQ", "file") if k.get("name") == "map.b2s"]
chk("Get file finishes with a weak holder among strong ones", done and files and files[0]["data"] == data,
    "%.0f s, holders %s" % (done[0]["secs"], start[0]["holders"]) if done and start else "")

# roll call: three strong check-ins and one weak one
calls = ["N0NCS", "W7AAA", "W7BBB", "W7XYZ", "N7CCC"]
snrs = {"N0NCS": 8.0, "W7AAA": 10.0, "W7BBB": 8.0, "W7XYZ": 5.0, "N7CCC": -5.0}
cfgs = {c: dict(network=True) for c in calls}
cfgs["N0NCS"] = dict(network=True, roster=calls[1:], open_slots=7)
ms = Mixed(calls, snrs, cfgs=cfgs, seed=12)
ms.st["N0NCS"].cmd_rollcall("net roll call")
ms.run(300, stop=lambda: ms.events("N0NCS", "rollcall_done") and not any(ms.tx.values()))
d = ms.events("N0NCS", "rollcall_done")
heard = d[0]["heard"] if d else {}
chk("strong check-ins all logged", all(c in heard for c in ("W7AAA", "W7BBB", "W7XYZ")), sorted(heard))
chk("weak check-in (-5 dB) logged next to +5..+10 dB ones", "N7CCC" in heard)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
