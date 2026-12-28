# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.8: the out-of-band reminder, EMERGENCY, roll calls that end early, the version note, and files the
other station already has under another name."""
import sys, os, json, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

def logs(ms, c):
    return [k.get("text", "") for e, k in ms.ev[c] if e == "log"]

def blob(seed, n):
    return bytes(np.random.default_rng(seed).integers(0, 256, n, dtype=np.uint8))

# ---- 1. the reminder
cfg = dict(call="W7QQQ", license_class="General", country="US")
T = lambda hz, mode="USB": H.tx_check(cfg, hz, mode)[0]
chk("in band: no reminder", T(7.078e6) == "ok")
chk("out of band: reminder", T(8.115e6) == "block")
cfg["emergency_until"] = -1
chk("EMERGENCY doesn't change that", T(8.115e6) == "block")
cfg["emergency_until"] = 0
cfg["send_ok"] = 8.115e6
chk("Send anyway: goes", T(8.115e6) == "ok")
chk("still quiet when the dial jitters", T(8.1152e6) == "ok")
chk("another frequency: reminder again", T(8.120e6) == "block")
chk("frequency can't be read: its own reminder", T(None) == "block")
cfg["send_ok"] = "unknown"
chk("Send anyway with no reading: goes", T(None) == "ok")
chk("... but only while there is no reading", T(8.115e6) == "block")
why = H.tx_check(dict(cfg, send_ok=None), 8.115e6, "USB")[1]
chk("the reason cites no rule numbers", "97." not in why and "RBR" not in why, why)
with tempfile.TemporaryDirectory() as d:
    H.CFG_PATH, old = os.path.join(d, "c.json"), H.CFG_PATH
    H.save_cfg(dict(cfg, send_ok=8.1e6, emergency_until=-1))
    sv = json.load(open(H.CFG_PATH))
    H.CFG_PATH = old
chk("never saved", "send_ok" not in sv and "emergency_until" not in sv)

e = H.Engine(cfg, lambda *a, **k: None)
now = 1000.0
for i in range(6):
    e.heard["W7A%s" % "ABCDEF"[i]] = (now, 5)
cfg["emergency_until"] = -1
d1 = max(e.turn_delay(now) for _ in range(200))
cfg["emergency_until"] = 0
e.heard.clear()
d2 = min(e.turn_delay(now) for _ in range(200))
chk("EMERGENCY: first in line", d1 < d2, "%.2f s at most, others %.2f s at least" % (d1, d2))

# ---- 2. the operator presses again after Cancel: the reminder comes back
ev = []
e = H.Engine(dict(call="W7QQQ"), lambda a, **k: ev.append(a))
e._prompt_once("block:x", "tx_blocked"); e._prompt_once("block:x", "tx_blocked")
e.cmd_prompt_again(); e._prompt_once("block:x", "tx_blocked")
chk("Cancel isn't final: the next press asks again", ev.count("tx_blocked") == 2)

# ---- 3. roll call
def roll(calls, reports):
    ms = S.MultiSim(["N0NCS"] + calls, 8, seed=4)
    for c in calls:
        ms.st[c].cfg["network"] = True
    ms.st["N0NCS"].cmd_rollcall("net", roster=["W7AAA", "W7BBB"], reports=reports)
    ms.run(300, stop=lambda: ms.events("N0NCS", "rollcall_done") and not any(ms.tx.values()))
    n = sum(1 for k in ms.events("N0NCS", "tx_frame") if k["type"] == "ROLLACK")
    return ms, ms.t, n
for rep in (True, False):
    ms, t0, n = roll([], rep)
    dn = ms.events("N0NCS", "rollcall_done")
    chk("nobody there (%s): ends early, nothing more transmitted" % ("with heard lists" if rep else "check-ins only"),
        len(dn) == 1 and n == 0 and any("ending it early" in l for l in logs(ms, "N0NCS")), "%.0f s" % t0)
    chk("   the missing list is right", dn and sorted(dn[0]["missing"]) == ["W7AAA", "W7BBB"])
    chk("   idle again", not ms.st["N0NCS"].rc_active and ms.st["N0NCS"].nb is None)
ms, t1, n = roll(["W7AAA", "W7CCC"], True)
dn = ms.events("N0NCS", "rollcall_done")
chk("stations there: runs in full and logs them", dn and "W7AAA" in dn[0]["heard"] and "W7CCC" in dn[0]["heard"] and n >= 1,
    (sorted(dn[0]["heard"]) if dn else None, "%.0f s" % t1))

# ---- 4. version note
ms = S.MultiSim(["W7AAA", "W7BBB"], 8, seed=3)
A, B = ms.st["W7AAA"], ms.st["W7BBB"]
A.cmd_connect("W7BBB", 0); ms.run(60, stop=lambda: A.state == "connected")
A.cmd_disconnect(ms.t)
ms.run(90, stop=lambda: A.state == "idle" and B.state == "idle")
chk("same version: no note", not any("runs" in l and "HF Courier" in l for c in ("W7AAA", "W7BBB") for l in logs(ms, c)))
def talk(tag_b):
    ms = S.MultiSim(["W7AAA", "W7BBB"], 8, seed=3)
    A, B = ms.st["W7AAA"], ms.st["W7BBB"]
    r = B._render
    def ren(frames, now=None):
        fs = [(f[0], f[1], f[2], f[3], f[4], f[5].replace(H.VER_TAG.encode(), tag_b)) for f in frames]
        return r(fs, now) if now is not None else r(fs)
    B._render = ren
    for _ in range(2):
        A.cmd_connect("W7BBB", ms.t); ms.run(60, stop=lambda: A.state == "connected")
        A.cmd_disconnect(ms.t); ms.run(90, stop=lambda: A.state == "idle" and B.state == "idle")
    return [l for l in logs(ms, "W7AAA") if "Use the same version" in l]
l1, l2 = talk(b""), talk(b"|V2.1.0")
chk("older station (says nothing): one line, once", len(l1) == 1 and "before 2.0.8" in l1[0], l1)
chk("newer station: one line, once", len(l2) == 1 and "2.1.0" in l2[0], l2)

# ---- 5. a file it has under another name
with tempfile.TemporaryDirectory() as d:
    big = blob(5, 1900)
    open(os.path.join(d, "old_name.txt"), "wb").write(big)
    e = H.Engine(dict(call="W7BBB", rx_dir=d), lambda *a, **k: None)
    chk("found by its contents, after a restart", e.have_contents(e._sha8(big)) == "old_name.txt")
    chk("other contents: not found", e.have_contents(e._sha8(big + b"x")) is None)
    os.remove(os.path.join(d, "old_name.txt"))
    chk("deleted from the folder: can be sent again", e.have_contents(e._sha8(big)) is None)
    open(os.path.join(d, "old_name.txt"), "wb").write(big)
    # direct, weak link
    ms = S.MultiSim(["W7AAA", "W7BBB"], 0, seed=3)
    A, B = ms.st["W7AAA"], ms.st["W7BBB"]
    A.cfg["rx_dir"], B.cfg["rx_dir"] = os.path.join(d, "none"), d
    A.cmd_connect("W7BBB", 0); ms.run(90, stop=lambda: A.state == "connected")
    A.cmd_send_file("new_name.txt", big)
    ms.run(400, stop=lambda: ms.events("W7AAA", "have_skip"))
    n = sum(k["plen"] for k in ms.events("W7AAA", "tx_frame") if k["type"] == "DATA")
    chk("live link: renamed copy stopped early", ms.events("W7AAA", "have_skip") and n < len(big) / 2 and
        not ms.events("W7BBB", "file"), (n, ms.t, A.state, logs(ms, "W7AAA")[-4:], logs(ms, "W7BBB")[-4:]))
    # a message with two files, one of them already there
    other = blob(6, 400)
    def msg(files, text):
        meta = dict(subj="Test", text=text, files=[dict(name=n_, size=len(b)) for n_, b in files])
        return b"M" + json.dumps(meta).encode() + b"\n" + b"".join(b for _, b in files)
    def routed(files, text, inner=None):
        ms = S.MultiSim(["W7AAA", "W7BBB"], 8, seed=9)
        A, B = ms.st["W7AAA"], ms.st["W7BBB"]
        A.cfg["rx_dir"], B.cfg["rx_dir"] = os.path.join(d, "none"), d
        A._hear("W7BBB", 8.0, 0.0); A.links[("W7AAA", "W7BBB")] = (8.0, 0.0)
        A._submit("W7BBB", inner or msg(files, text), "message: Test", 0.0)
        ms.run(600, stop=lambda: ms.events("W7BBB", "message") and A.state == "idle" and B.state == "idle")
        n = sum(k["plen"] for k in ms.events("W7AAA", "tx_frame") if k["type"] == "DATA")
        return ms, ms.events("W7BBB", "message"), n
    ms, m, n = routed([("renamed.txt", big), ("new.bin", other)], "Please read")
    chk("message: text and the new file arrive, the other stays behind",
        len(m) == 1 and m[0]["text"] == "Please read" and [f[0] for f in m[0]["files"]] == ["new.bin"]
        and m[0]["files"][0][1] == other and m[0]["had"] == [("renamed.txt", "old_name.txt")], "%d bytes on the air" % n)
    chk("message: counted as delivered", any(str(a.get("status", "")).startswith("D2D") for a in ms.st["W7AAA"].archive))
    chk("message: most of the airtime saved", n < 1200, n)
    ms, m, n = routed(None, None, inner=b"F" + bytes([11]) + b"renamed.txt" + big)
    chk("file on its own: said, not sent", len(m) == 1 and not m[0]["files"] and m[0]["had"] and n < 600, n)
    # an older station doesn't know the new answer: nothing breaks, the whole message goes
    real = H.Engine._have_tok
    H.Engine._have_tok = lambda s, it: real(s, it).rsplit(":", 1)[0] if real(s, it).count(":") > 1 else real(s, it)
    ms, m, n = routed([("renamed.txt", big)], "Old sender")
    H.Engine._have_tok = real
    chk("question from an older version: whole message goes", len(m) == 1 and m[0]["files"] and m[0]["files"][0][1] == big)

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
