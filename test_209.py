# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.9: damaged copies combined, voices on the frequency, false check-ins, the fast roll call, busy rules."""
import random
import struct
import binascii
import sys
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, c, extra=""):
    global ok
    ok &= bool(c)
    print(("OK   " if c else "FAIL ") + name + ((" | " + str(extra)) if extra != "" else ""), flush=True)
def texts(ms, c):
    return [k["text"] for k in ms.events(c, "log")]
FS = H.FS
random.seed(9)

# ---- 1. damaged copies: a repeat has a new header (block number, report) but the same data
def tries(q, seed, n=5):
    """How many sends until the block is through, with a voice q dB over the signal (99 = never, -1 = wrong data)."""
    r, rng = H.Receiver(), np.random.default_rng(seed)
    pay = bytes(rng.integers(0, 256, 98, dtype=np.uint8))
    for k in range(n):
        x = H.build_frame(H.T_DATA, 1, 0, 7, 9 + k, 130 - k, pay)
        s = np.concatenate([np.zeros(int(rng.uniform(.3, 1.2) * FS)), x, np.zeros(6 * FS)])
        s = s + rng.normal(0, S.noise_sigma(8), len(s)) + S.voice_qrm(len(s), rng, rng.uniform(-100, 100)) * (
            H.AMP_FSK / np.sqrt(2)) * 10 ** (q / 20)
        for i in range(0, len(s), 800):
            for f in r.feed(s[i:i + 800]):
                if f.type == H.T_DATA and f.payload is not None:
                    return k + 1 if f.payload == pay else -1
    return 99
t = [tries(12, 100 + i) for i in range(16)]
chk("voice 12 dB over us: most blocks get through within 5 sends", sum(0 < x <= 5 for x in t) >= 12, t)
chk("   nothing wrong accepted", -1 not in t)

# ---- 2. a transfer with a voice at the other end only
got = []
for seed in range(4):
    random.seed(seed)
    ms = S.MultiSim(["W7AAA", "W7BBB"], 8, seed=seed, qrm={"W7BBB": 11})
    A, B = ms.st["W7AAA"], ms.st["W7BBB"]
    for e in (A, B):
        e.cfg.update(network=True, lim_path_snr="off")
    A.cmd_connect("W7BBB", 0); ms.run(120, stop=lambda: A.state == "connected")
    A.cmd_send_file("t.bin", bytes(np.random.default_rng(seed).integers(0, 256, 500, dtype=np.uint8)))
    ms.run(600, stop=lambda: ms.events("W7BBB", "file") or A.state == "idle")
    got.append(bool(ms.events("W7BBB", "file")))
chk("file gets through in one link with a voice 11 dB over us at the other end", sum(got) >= 3, got)
chk("status shows both directions", A.status().get("them") is not None or A.state == "idle", (A.status()["snr"], A.status()["them"]))

# ---- 3. "heard you, but damaged" doesn't count toward giving up; too many in a row pauses the file
def frame(t, sid, seq=0, ch=2, snr=8.0, aux=0, payload=b""):
    return H.Frame(type=t, lvl=1, flags=0, sid=sid, seq=seq, plen=len(payload), aux=aux, snr=snr, foff=0.0, ppos=0,
                   bitmap=0, chunks=[], o2snr=None, nsamp=0, payload=payload, fmt=0, combined=False, ch=ch)
ev = []
e = H.Engine(dict(call="W7AAA", network=True, lim_path_snr="off"), lambda a, **k: ev.append((a, k)))
e.state, e.peer, e.sid = "connected", "W7BBB", 5
e.peer_report = (2.0, 0.0); e.link_snr = 8.0
e.cmd_send_file("t.bin", bytes(300))
e.cur = None; e._session_turn(1.0, False)
e.retries = 3
e._on_frame(frame(H.T_NAK, 5, aux=H.snr_byte(-4)), 2.0)
chk("a damaged-data answer resets the count", e.retries == 0 and e._naks == 1)
chk("   and the log says how it hears us", any("damaged (it hears us at -4.0 dB)" in k.get("text", "") for a, k in ev))
for i in range(H.NAK_MAX - 1):
    e._on_frame(frame(H.T_NAK, 5, aux=H.snr_byte(-4)), 3.0 + i)
chk("%d in a row: the file pauses" % H.NAK_MAX, e.want_disc and e.cur is None)

# ---- 4. a file in an open link follows the both-ways minimum
ev = []
e = H.Engine(dict(call="W7AAA", network=True, lim_path_snr=-3.0), lambda a, **k: ev.append((a, k)))
e.state, e.peer, e.sid, e.link_snr, e.peer_report = "connected", "W7BBB", 5, 8.0, (-6.0, 0.0)
e.cmd_send_file("t.bin", bytes(300)) if hasattr(e, "cmd_send_file") else None
e.cmd_send_msg("W7BBB", "hi", "text", [("a.bin", bytes(300))], 1.0)
chk("too weak at the other end: the attachment waits in the Outbox", any("too weak to start" in k.get("text", "") for a, k in ev)
    and len(e.fwdq) == 1)
e.cmd_send_msg("W7BBB", "", "just text", [], 2.0)
chk("   a plain text still goes", len(e.link_items) == 1)

# ---- 5. false check-ins
for c in "K7VDA N0NCS VE7ABC W1AW/7 VE7/W7AAA 2E0ABC 3DA0XYZ GB75RS E51AB WM8Q GB100ABC".split():
    if not H.looks_like_call(c):
        chk("real callsign shape " + c, False)
chk("noise isn't a callsign", not any(H.looks_like_call(c) for c in ("K43MEK6M97", "5LJ1MAKETR", "GP8YZF4GIQ", "123", "ABC")))
e = H.Engine(dict(call="W7AAA", network=True, callout_after_missed=True), lambda a, **k: None)
e._nb_result(dict(call="K43MEK6M97", status="WS 7PS9Z", snr=-26.0, freq=1492.0), via_monitor=True)
e._nb_result(dict(call="W7QQQ", status="", snr=-26.0, freq=1492.0), via_monitor=True)
chk("neither reaches Stations heard", not e.heard and not e.roster)
e._nb_result(dict(call="W7QQQ", status="", snr=-12.0, freq=1492.0), via_monitor=True)
chk("one unknown station: heard, but no automatic Call Out", "W7QQQ" in e.heard and e.hidden_rc is None)
e._nb_result(dict(call="W7RRR", status="", snr=-12.0, freq=1562.0), via_monitor=True)
chk("two different ones: a roll call we missed", e.hidden_rc is not None)
rng = np.random.default_rng(1); n = 0
for _ in range(60000):
    b = rng.bytes(12)
    z = H.nb_unpack(b + struct.pack(">H", binascii.crc_hqx(b, 0xFFFF)))
    n += bool(z and not z[0].startswith("#") and H.looks_like_call(z[0]))
chk("random data looks like a callsign less than 2.5% of the time (was 42%)", n / 60000 < 0.025, "%.2f%%" % (n / 600))
x = H.nb_build("W7AAA", "OK", 3)
hits = 0
for i in range(20):
    s = np.concatenate([np.zeros(FS), x, np.zeros(4 * FS)]) ; r_ = np.random.default_rng(i)
    s = s + r_.normal(0, np.sqrt(np.mean(x[2000:-2000] ** 2) / (10 ** (-1.7) * 2500 / 4000)), len(s))
    hits += any(q.get("call") == "W7AAA" and q["snr"] >= H.NB_MIN_SNR for q in H.nb_decode(s))
chk("weak real check-ins (-17 dB) still count", hits >= 5, "%d of 20" % hits)

# ---- 6. fast roll call
def roll(here, listed, snr=8, seed=4, group=(), **kw):
    random.seed(seed)
    ms = S.MultiSim(["N0NCS"] + here, snr, seed=seed, **kw)
    for c in ms.st:
        ms.st[c].cfg.update(network=True, group=[dict(call=g) for g in group])
    ms.st["N0NCS"].cmd_rollcall("", roster=listed)
    ms.run(400, stop=lambda: ms.events("N0NCS", "rollcall_done") and not any(ms.tx.values()))
    return ms, ms.events("N0NCS", "rollcall_done")[0]
R = ["W7A%s%s" % (chr(65 + i // 26), chr(65 + i % 26)) for i in range(49)]
ms, d = roll(["W7AAA"], ["W7AAA"])
chk("two stations: under 30 s", ms.t < 30 and list(d["heard"]) == ["W7AAA"], "%.0f s" % ms.t)
ms, d = roll(["W7AAC", "W7AAH"], R, group=R)
chk("49 listed, two on: under 45 s", ms.t < 45 and len(d["heard"]) == 2, "%.0f s" % ms.t)
chk("   each checked in once and was confirmed", all("N0NCS" in ms.st[c].logged_by and len(ms.events(c, "tx_frame")) == 1
                                                     for c in ("W7AAC", "W7AAH")))
chk("   everyone gets the list of who's on", {r[0] for r in ms.st["W7AAC"].net_now_rows(ms.t)} == {"N0NCS", "W7AAH"}
    and {r[0] for r in ms.st["N0NCS"].net_now_rows(ms.t)} == {"W7AAC", "W7AAH"})
chk("   the list doesn't fill Stations heard with people who aren't on", "W7AAD" not in ms.st["W7AAC"].roster)
ms, d = roll([], R)
chk("nobody on: over in 15 s, one transmission", ms.t < 15 and not d["heard"] and len(ms.events("N0NCS", "tx_frame")) == 1, "%.0f s" % ms.t)
ms, d = roll(R[:20], R, snr=5, group=R)
chk("20 at once: all logged, under 2.5 min", ms.t < 150 and len(d["heard"]) == 20, "%.0f s, %d" % (ms.t, len(d["heard"])))
ms, d = roll([R[0], R[14]], R, group=R)              # places 1 and 15: the same spot
chk("two on the same spot: both logged on another try", len(d["heard"]) == 2, "%.0f s" % ms.t)
ms, d = roll(["W7AAA", "W7BBB"], R, qrm={"N0NCS": 8})
chk("a voice at net control: still logs both", len(d["heard"]) == 2, "%.0f s" % ms.t)
e = H.Engine(dict(call="N0NCS", slow_pc=True), lambda a, **k: None)
e.cmd_rollcall(""); chk("Slow PC: 7 spots, channel 2 only", b"F7," in e.ctrlq[-1][2])
e = H.Engine(dict(call="N0NCS"), lambda a, **k: None); e.ch_link_seen[1] = 0.0; e.now_feed = 5.0
e.cmd_rollcall(""); chk("someone's transfer on channel 1: 7 spots, channel 2 only", b"F7," in e.ctrlq[-1][2])

# older kinds of roll call still work both ways
random.seed(4)
ms = S.MultiSim(["N0NCS", "W7AAA", "W7BBB"], 8, seed=4)
for c in ms.st:
    ms.st[c].cfg["network"] = True
ms.st["N0NCS"].cmd_rollcall("net", roster=["W7AAA"], reports=True, fast=False)
ms.run(300, stop=lambda: ms.events("N0NCS", "rollcall_done") and not any(ms.tx.values()))
chk("a roll call from an older version is answered as before", set(ms.events("N0NCS", "rollcall_done")[0]["heard"]) == {"W7AAA", "W7BBB"})

# Network OFF: asks; a late yes still counts
random.seed(4)
ms = S.MultiSim(["N0NCS", "W7AAA"], 8, seed=4)
ms.st["N0NCS"].cmd_rollcall("", roster=["W7AAA"])
ms.run(40, stop=lambda: "checkin" in ms.st["W7AAA"].asks)
chk("Network OFF: asks first, sends nothing", "checkin" in ms.st["W7AAA"].asks and not ms.events("W7AAA", "tx_frame"))
ms.run(30); ms.st["W7AAA"].cmd_answer("checkin", True, ms.t); ms.run(40)
chk("   a yes 30 s later: net control still logs it", [k["call"] for k in ms.events("N0NCS", "rollcall_late")] == ["W7AAA"])

# roll call and Call Out with JS8Call running on some stations (an imitation: 15 s a message, all of them hear it)
class FakeJ:
    connected, ptt = True, False
    def __init__(s):
        s.inbox, s.spots, s.q, s.sent, s.tx_starts, s.tx_ends = H.deque(), H.deque(), [], [], 0, 0
    def send(s, t):
        s.sent.append(t); s.q.append(t)
def js8_net(calls, on, start, secs, links=None):
    random.seed(3)
    ms = S.MultiSim(calls, 5, seed=5, links=links)
    J = {c: FakeJ() for c in on}; pend = []
    for c in calls:
        ms.st[c].cfg["network"] = True
        if c in J:
            ms.st[c].js8 = J[c]
    def step():
        for c, j in J.items():
            if j.q and not j.ptt:
                pend.append((ms.t + 15, c, j.q.pop(0))); j.ptt = True; j.tx_starts += 1
        for x in [x for x in pend if x[0] <= ms.t]:
            pend.remove(x); J[x[1]].ptt = False; J[x[1]].tx_ends += 1
            for c, j in J.items():
                if c != x[1]:
                    j.inbox.append(dict(frm=x[1], text="%s: %s" % (x[1], x[2]), snr=-5))
        return False
    start(ms); ms.run(secs, stop=step)
    return ms, J
N = "N0NCS"
near = [frozenset((N, "W7AAA")), frozenset((N, "W7BBB"))]           # W7CCC is reached only through JS8
ms, J = js8_net([N, "W7AAA", "W7BBB", "W7CCC"], [N, "W7BBB", "W7CCC"],
                lambda m: m.st[N].cmd_rollcall("", roster=["W7AAA", "W7BBB", "W7CCC"]), 170, links=near)
d = ms.events(N, "rollcall_done")
chk("roll call: our own modem first, then JS8", J[N].sent == ["@HFC HFC?"] and set(d[0]["heard"]) == {"W7AAA", "W7BBB"}, J[N].sent)
chk("   the JS8-only station is in the same list", set(d[-1]["heard"]) == {"W7AAA", "W7BBB", "W7CCC"} and d[-1].get("final"))
chk("   the one logged already doesn't answer again", not J["W7BBB"].sent and J["W7CCC"].sent == ["N0NCS HFC"], (J["W7BBB"].sent, J["W7CCC"].sent))
ms, J = js8_net([N, "W7AAA", "W7DDD"], [N, "W7DDD"], lambda m: m.st[N].cmd_callout(0.0), 60)
chk("Call Out: both ways, heard once each", [k["type"] for k in ms.events(N, "tx_frame")] == ["CALLOUT", "JS8"]
    and len(ms.events("W7AAA", "callout")) == 1 and len(ms.events("W7DDD", "callout")) == 1)
ms = S.MultiSim([N, "W7DDD"], 5, seed=5)                           # hears JS8, doesn't send it
D = ms.st["W7DDD"]; D.cfg.update(network=True, js8_enabled=False); D.js8 = FakeJ()
D.js8.inbox.append(dict(frm=N, text="N0NCS: @HFC HFC?", snr=-5))
ms.run(50)
chk("JS8 sending off: a JS8 roll call is answered on our own modem", [k["call"] for k in ms.events(N, "checkin")] == ["W7DDD"] and not D.js8.sent)

# ---- 7. busy rules
L = {frozenset(p) for p in (("W7AAA", "W7BBB"), ("W7BBB", "W7CCC"))}          # W7CCC can't hear W7AAA
random.seed(2)
ms = S.MultiSim(["W7AAA", "W7BBB", "W7CCC"], 10, seed=2, links=L)
A, B, C = (ms.st[c] for c in ("W7AAA", "W7BBB", "W7CCC"))
for e in (A, B, C):
    e.cfg["network"] = True
A.cmd_connect("W7BBB", 0); ms.run(60, stop=lambda: A.state == "connected")
A.cmd_send_file("t.bin", bytes(np.random.default_rng(1).integers(0, 256, 1500, dtype=np.uint8)))
ms.run(20); C.cmd_op_press(); C.cmd_callout(ms.t)
ms.run(400, stop=lambda: ms.events("W7BBB", "file"))
chk("hearing only one side of a transfer: waits", not ms.events("W7CCC", "tx_frame") and ms.events("W7BBB", "file"))
chk("   asks right away, and says who", any("transfer" in k["why"] and k["secs"] < 3 for k in ms.events("W7CCC", "busy_wait")),
    ms.events("W7CCC", "busy_wait"))
chk("   the log says why", any(t.startswith("Waiting: ") for t in texts(ms, "W7CCC")), [t for t in texts(ms, "W7CCC") if "Waiting" in t])
A.cmd_disconnect(ms.t); ms.run(60, stop=lambda: ms.events("W7CCC", "tx_frame"))
chk("   goes by itself when the transfer is over, and the question closes", ms.events("W7CCC", "tx_frame") and ms.events("W7CCC", "busy_clear"))
random.seed(2)
ms = S.MultiSim(["W7AAA", "W7BBB", "W7CCC"], 10, seed=2, links=L)
A, C = ms.st["W7AAA"], ms.st["W7CCC"]
A.cmd_connect("W7BBB", 0); ms.run(60, stop=lambda: A.state == "connected")
A.cmd_send_file("t.bin", bytes(1500)[:0] + bytes(np.random.default_rng(1).integers(0, 256, 1500, dtype=np.uint8)))
ms.run(20); C.cmd_op_press(); C.cmd_callout(ms.t); ms.run(3); C.cmd_force_tx(ms.t) if hasattr(C, "cmd_force_tx") else None
ms.run(2)
chk("Transmit anyway: goes at once", len(ms.events("W7CCC", "tx_frame")) == 1)

def held(q, link):
    """Share of the time a voice alone holds us up."""
    rng = np.random.default_rng(3); e = H.Engine(dict(call="W7AAA"), lambda a, **k: None)
    s = rng.normal(0, S.noise_sigma(8), 60 * FS) + S.voice_qrm(60 * FS, rng, 100) * (H.AMP_FSK / np.sqrt(2)) * 10 ** (q / 20)
    n = b = 0
    for i in range(0, len(s), 800):
        e.feed(s[i:i + 800].astype(np.float32), i / FS)
        if link:
            e.state, e.peer, e.link_snr = "connected", "W7BBB", 5.0
        n += 1; b += bool(e._busy_why(i / FS))
    return b / n
h = held(10, True)
chk("in a link, a voice holds us up less than 5% of the time", h < 0.05, "%.1f%%" % (100 * h))
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
