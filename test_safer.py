# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.1 safer sending: "are you there?" probe instead of resending everything when an ACK is lost,
"busy" for a station calling during a link, "do you already have it?" for files on a live link,
and the "stand by" note when more files wait behind the cooldown."""
import sys
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

def logs(ms, c):
    return [k.get("text", "") for e, k in ms.ev[c] if e == "log"]

# ---- 1. lost ACK: the sender probes, the receiver repeats its ACK, nothing is resent
ms = S.MultiSim(["W7AAA", "W7BBB"], 8, seed=3)
B = ms.st["W7BBB"]
orig = B._render
drop = {"n": 1}
def render(frames, now=None):
    a = orig(frames, now)
    if drop["n"] and any(f[0] == H.T_ACK for f in frames):
        drop["n"] -= 1
        B._dropped = True
    return a
B._render = render
real_poll = B.poll_tx
def poll(now):
    a = real_poll(now)
    if a is not None and getattr(B, "_dropped", False):
        B._dropped = False
        B.tx_done(now)                 # it "transmitted", but nobody heard it
        return None
    return a
B.poll_tx = poll
A = ms.st["W7AAA"]
A.cmd_connect("W7BBB", 0)
ms.run(60, stop=lambda: A.state == "connected")
datas = []
A.cmd_send_text("Probe test message from W7AAA, please copy. " * 3)
ms.run(240, stop=lambda: ms.events("W7BBB", "chat") and not A.unacked)
la, lb = logs(ms, "W7AAA"), logs(ms, "W7BBB")
chk("lost ACK: sender asks 'are you there?'", any("asking if it's still there" in l for l in la))
chk("receiver answers the probe", any("asked if we're still here" in l for l in lb))
chk("message delivered once", len(ms.events("W7BBB", "chat")) == 1)
chk("no full resend needed", not any("No response, retry" in l for l in la), [l for l in la if "retry" in l][:2])

# ---- 2. busy: a third station calls during the link and is told
ms = S.MultiSim(["W7AAA", "W7BBB", "W7XYZ"], 8, seed=5)
A, B, C = ms.st["W7AAA"], ms.st["W7BBB"], ms.st["W7XYZ"]
A.cmd_connect("W7BBB", 0)
ms.run(60, stop=lambda: A.state == "connected")
A.cmd_send_text("long chat to keep the link busy " * 4)
C.cmd_connect("W7AAA", ms.t)
ms.run(120, stop=lambda: any("is busy" in l for l in logs(ms, "W7XYZ")) and C.state == "idle")
chk("A tells the caller it's busy", any("telling it we're busy" in l for l in logs(ms, "W7AAA")))
chk("caller hears 'busy' and stops calling", any("is busy" in l for l in logs(ms, "W7XYZ")) and C.state == "idle",
    C.state)
chk("A's own link carries on", A.state in ("connected", "disconnecting", "idle") and ms.events("W7BBB", "chat"))

# ---- 3. direct file on a live link: "do you already have it?" (2.0.2: HAVE frame rides with the file)
ms = S.MultiSim(["W7AAA", "W7BBB"], 10, seed=7)
A, B = ms.st["W7AAA"], ms.st["W7BBB"]
A.cmd_connect("W7BBB", 0)
ms.run(60, stop=lambda: A.state == "connected")
blob = bytes(np.random.default_rng(1).integers(0, 256, 600, dtype=np.uint8))
A.cmd_send_file("map.bin", blob)
t0 = ms.t
ms.run(400, stop=lambda: ms.events("W7BBB", "file") and not A.unacked and not A.msgq and A.cur is None)
chk("first time: file goes over", len(ms.events("W7BBB", "file")) == 1)
txs = [k for k in ms.events("W7AAA", "tx_frame")]
first = [k["type"] for k in txs if k["t"] >= t0][:6] if txs and "t" in txs[0] else []
chk("no waiting for an answer: HAVE goes out with the file", not any("HAVE?" in l for l in logs(ms, "W7AAA")))
big = bytes(np.random.default_rng(2).integers(0, 256, 1900, dtype=np.uint8))
A.cmd_send_file("big.bin", big)
ms.run(600, stop=lambda: len(ms.events("W7BBB", "file")) == 2 and not A.unacked and not A.msgq and A.cur is None)
nbig = sum(k["plen"] for k in ms.events("W7AAA", "tx_frame") if k["type"] == "DATA")
A.cmd_send_file("big.bin", big)
ms.run(300, stop=lambda: ms.events("W7AAA", "have_skip") or (not A.unacked and A.cur is None and not A.msgq))
ms.run(60, stop=lambda: not A.unacked and A.cur is None and not A.msgq)
nbig2 = sum(k["plen"] for k in ms.events("W7AAA", "tx_frame") if k["type"] == "DATA") - nbig
chk("second time at +10 dB: no second copy saved (a strong link may finish it in one turn)",
    len(ms.events("W7BBB", "file")) == 2, "%d of %d bytes went out" % (nbig2, len(big)))
# weak link, where it matters: a file takes many turns, so "have it" saves most of it
ms = S.MultiSim(["W7AAA", "W7BBB"], 0, seed=3)
A, B = ms.st["W7AAA"], ms.st["W7BBB"]
B.rx_fsha = {A._sha8(big)}                 # 2.0.8: the contents only (any name)
A.cmd_connect("W7BBB", 0)
ms.run(90, stop=lambda: A.state == "connected")
A.cmd_send_file("big.bin", big)
ms.run(400, stop=lambda: ms.events("W7AAA", "have_skip"))
ms.run(90, stop=lambda: not A.unacked and A.cur is None and not A.msgq)
nw = sum(k["plen"] for k in ms.events("W7AAA", "tx_frame") if k["type"] == "DATA")
chk("weak link (0 dB): 'have it' stops it early", ms.events("W7AAA", "have_skip") and nw < len(big) / 2,
    "%d of %d bytes" % (nw, len(big)))
chk("weak link: nothing delivered twice", not ms.events("W7BBB", "file"))

# ---- 4. stand by: more files behind the cooldown
e = H.Engine(dict(call="W7AAA", lim_cool_min=5.0), lambda *a, **k: None)
e.state, e.peer, e.want_disc, e.unacked = "connected", "W7BBB", True, False
e.last_file_tx = e.now_hint = 1000.0
e.fwdq.append(dict(next="W7BBB", hdr=dict(dst="W7BBB", src="W7AAA"), inner=b"F" + bytes(3000), oid="AB12", desc="x"))
e._item_is_file = lambda i: True
fr = e._session_turn(1000.0, after_peer=False)
disc = [f for f in fr if f[0] == H.T_DISC]
chk("disconnect carries 'stand by' with the cooldown time", disc and b"|SB:300" in disc[0][5], disc[0][5] if disc else None)
got = []
r = H.Engine(dict(call="W7BBB"), lambda ev, **k: got.append((ev, k)))
r.state, r.peer, r.sid, r.sess_ch = "connected", "W7AAA", 0, 2
class F: pass
f = F(); f.type, f.payload, f.sid, f.ch, f.snr, f.flags, f.seq, f.lvl, f.foff = H.T_DISC, disc[0][5], 0, 2, 5.0, 0, 0, 1, 0.0
r._on_frame(f, 2000.0)
sb = [k for ev, k in got if ev == "standby"]
chk("receiver shows 'Stand by for m:ss'", sb and sb[0]["call"] == "W7AAA" and sb[0]["secs"] == 300, sb)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
