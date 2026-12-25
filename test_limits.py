# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.9 tests: Limits (min SNR, max time per file, max size, cooldown, TX duty), HAVE? before files,
resume of cut-off files, Network OFF asks before anything goes out, delivery when a Call Out is
heard, calls on the main channel, Find searches once.   Usage: python test_limits.py"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-56s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def logs(ms, c):
    return [k["text"] for e, k in ms.ev[c] if e == "log"]


def pair(a, b):
    return frozenset((a, b))


def blob(n, seed=1):
    return bytes(np.random.default_rng(seed).integers(0, 256, n, dtype=np.uint8))


def data_bytes(ms, c):
    return sum(k["plen"] for k in ms.events(c, "tx_frame") if k["type"] == "DATA")


def warm(ms):
    for a in ms.st:
        for b in ms.st:
            if a != b:
                ms.st[a]._hear(b, 8.0, 0.0)
                ms.st[a]._link(a, b, 8.0, 0.0)


def have_skip():
    A, B = "W7QQQ", "W7KKK"
    ms = S.MultiSim([A, B], 8, cfgs={A: dict(network=True), B: dict(network=True)}, seed=4)
    warm(ms)
    ms.st[A].cmd_send_msg(B, "Shelter report", "see file", [("report.bin", blob(2000))], 0)
    q = ms.st[A].fwdq[0]["oid"]
    ms.st[B].rx_qids[q] = time.time()                 # B already got it (from someone else)
    ms.run(300, stop=lambda: any(a["oid"] == q for a in ms.st[A].archive) and ms.st[A].state == "idle")
    sk = ms.events(A, "have_skip")
    check("HAVE?: file the other station has is not sent", bool(sk) and not ms.events(B, "message"),
          "%s, %d data bytes on the air, %.0f s" % (sk[0]["items"][0]["why"] if sk else "no skip",
                                                    data_bytes(ms, A), ms.t))
    check("HAVE?: pop-up says how much airtime was saved", bool(sk) and sk[0]["saved_s"] > 30,
          "saved about %.0f s" % (sk[0]["saved_s"] if sk else 0))


def have_needed():
    A, B = "W7QQQ", "W7KKK"
    ms = S.MultiSim([A, B], 8, cfgs={A: dict(network=True), B: dict(network=True)}, seed=5)
    warm(ms)
    data = blob(2000, 2)
    ms.st[A].cmd_send_msg(B, "Form", "", [("form.bin", data)], 0)
    ms.run(400, stop=lambda: ms.events(B, "message") and ms.st[A].state == "idle")
    m = ms.events(B, "message")
    check("HAVE?: file the other station needs is sent", bool(m) and m[0]["files"][0][1] == data,
          "%.0f s" % ms.t)


def cooldown():
    A, B = "W7QQQ", "W7KKK"
    ms = S.MultiSim([A, B], 8, cfgs={A: dict(network=True, lim_cool_min=1.0, lim_duty=0),
                                    B: dict(network=True)}, seed=6)
    warm(ms)
    ms.st[A].cmd_send_msg(B, "one", "", [("one.bin", blob(1500, 3))], 0)
    ms.st[A].cmd_send_msg(B, "two", "", [("two.bin", blob(1500, 4))], 0)
    ms.st[A].cmd_send_msg(B, "", "short text goes any time", [], 0)
    t_msgs = {}
    ms.run(900, stop=lambda: len(ms.events(B, "message")) >= 3 and ms.st[A].state == "idle")
    got = []
    for e, k in ms.ev[B]:
        pass
    times = [t for t in ms.st[A].tx_log]
    m = ms.events(B, "message")
    names = [(x["files"][0][0] if x["files"] else "text") for x in m]
    # when did the second file's link start? (CONREQs from A)
    rows = [(r["oid"], r["status"]) for r in ms.st[A].outbox()]
    check("cooldown: both files and the text delivered", len(m) == 3, str(names))
    # A's first link carried file one + text; file two waited for the cooldown
    conreq_t = []
    t = 0.0
    lw = ms.events(A, "limit_wait")
    check("cooldown: second file waited (countdown shown)", any(k["n"] and "cooling" in k["why"] for k in lw),
          "; ".join(k["why"][:40] for k in lw if k["why"])[:90])


def duty_unit():
    e = H.Engine(dict(call="W7QQQ", lim_duty=50, lim_cool_min=0), lambda a, **k: None)
    now = 1000.0
    e.tx_log.extend([(now - 500, now - 200)])          # 300 s on the air in the last 10 min = 50 %
    d = e.duty(now)
    w = e.duty_wait(now)
    blocked = e.limit_block(now)
    check("duty limit: 5 of 10 min on the air pauses files", d >= 50 and "duty" in blocked, "%.0f%%  %s" % (d, blocked))
    check("duty limit: waits until the share drops under the limit", 0 < w < 120 and not e.limit_block(now + w + 1),
          "wait %.0f s" % w)
    e.cfg["lim_duty"] = 0
    check("duty limit Off: nothing held", not e.limit_block(now))


def cut_and_resume():
    A, B = "W7QQQ", "W7KKK"
    ms = S.MultiSim([A, B], 6, cfgs={A: dict(network=True, lim_time_min=0.6, lim_cool_min=0, lim_duty=0),
                                    B: dict(network=True)}, seed=8)
    warm(ms)
    data = blob(2000, 9)
    ms.st[A].cmd_send_msg(B, "Big", "", [("big.bin", data)], 0)
    ms.run(2400, stop=lambda: ms.events(B, "message") and ms.st[A].state == "idle")
    m = ms.events(B, "message")
    cuts = [t for t in logs(ms, A) if "limit per file reached" in t]
    res = [t for t in logs(ms, B) if t.startswith("Resuming") and "already here" in t]
    asks = [k for k in ms.events(A, "ask_send") if k["key"].startswith("resume:")]
    sent = data_bytes(ms, A)
    ok = bool(m) and m[0]["files"][0][1] == data
    check("max time per file: transfer stopped at the limit", bool(cuts), cuts[0][:70] if cuts else "")
    check("resume: pop-up asked, went ahead by itself (Network ON)", bool(asks) and asks[0].get("auto_s") == 15,
          "%d question(s)" % len(asks))
    check("resume: receiver kept what arrived and continued", bool(res), res[0][:60] if res else "")
    check("resume: whole file arrived intact", ok, "%.0f s, %d data bytes sent for %d" % (ms.t, sent, len(data)))
    check("resume: almost nothing sent twice", ok and sent < 1.35 * len(data), "%.2fx" % (sent / len(data)))


def resume_off_waits():
    e = H.Engine(dict(call="W7QQQ", network=False, lim_cool_min=0, lim_duty=0), lambda a, **k: None)
    ev = []
    e.emit = lambda a, **k: ev.append((a, k))
    it = dict(hdr=dict(src="W7QQQ", dst="W7KKK", id="R4T2", hops=[], via=[]), inner=b"F\x03big" + blob(2000),
              tries=0, not_before=0, desc="big", oid="R4T2", next="W7KKK", t0=time.time(), sent_frac=0.6)
    e._hold_resume(it, 0)
    e._limits_tick(1.0)
    a = [k for n, k in ev if n == "ask_send"]
    e._asks_tick(100.0)
    check("resume, Network OFF: pop-up waits for Yes", bool(a) and a[0]["auto_s"] is None and it in e.failed,
          a[0]["text"] if a else "")
    e.cmd_answer("resume:R4T2", True, 101.0)
    check("resume, Network OFF: Yes sends it", it in e.fwdq)


def size_limits():
    ev = []
    e = H.Engine(dict(call="W7QQQ", lim_size_kb=10), lambda a, **k: ev.append((a, k)))
    e.cmd_send_msg("W7KKK", "", "", [("big.bin", blob(15000))], 0)
    check("max size: bigger file is not queued", not e._all_items() and any(a == "limit_refused" for a, _ in ev))
    A, B = "W7QQQ", "W7KKK"
    ms = S.MultiSim([A, B], 8, cfgs={A: dict(network=True, lim_size_kb=50), B: dict(network=True, lim_size_kb=0.5)},
                    seed=12)
    warm(ms)
    ms.st[A].cmd_send_msg(B, "", "", [("mid.bin", blob(2000, 5))], 0)
    ms.run(900, stop=lambda: ms.st[A].failed and ms.st[A].state == "idle")
    f = ms.st[A].failed
    check("max size: receiver refuses a bigger file, sender holds it", bool(f) and "refused" in f[0].get("why", ""),
          f[0].get("why", "") if f else "not refused")
    check("max size: refused file is not retried or resumed", bool(f) and not f[0].get("resume"))


def network_off_rollcall():
    N, B1, B2, C = "N0NCS", "W7OFF", "W7OUT", "N7ON"
    ms = S.MultiSim([N, B1, B2, C], 6, cfgs={N: dict(roster=[B1, B2, C], network=True), C: dict(network=True)},
                    seed=7)
    ms.st[N].cmd_rollcall("net")
    ms.run(90, stop=lambda: "checkin" in ms.st[B1].asks and "checkin" in ms.st[B2].asks)
    ok_ask = "checkin" in ms.st[B1].asks and "checkin" in ms.st[B2].asks
    ms.st[B1].cmd_answer("checkin", True, ms.t)         # B1's operator clicks Check in; B2's doesn't
    ms.run(300, stop=lambda: ms.events(N, "rollcall_done") and not any(ms.tx.values()))
    d = ms.events(N, "rollcall_done")
    h = d[0]["heard"] if d else {}
    check("Network OFF: roll call asks 'Check in?'", ok_ask)
    check("Network OFF: checks in after the operator clicks", B1 in h, str(sorted(h)))
    check("Network OFF: no answer = nothing transmitted", B2 not in h and not ms.events(B2, "tx_frame"),
          "%d frames" % len(ms.events(B2, "tx_frame")))
    check("Network ON: checks in by itself", C in h)


def network_off_quiet():
    """Network OFF station: hears a Find for someone else, a file request, an HFC? - sends nothing."""
    A, B = "W7QQQ", "W7OFF"
    ms = S.MultiSim([A, B], 8, cfgs={A: dict(network=True)}, seed=13)
    warm(ms)
    ms.st[B]._hear("W7KKK", 8.0, 0.0)                   # B could reach W7KKK
    ms.st[A].cmd_find("W7KKK", 0)
    ms.run(70)
    check("Network OFF: no Find answer for another station", not ms.events(B, "tx_frame"))

    class FakeJS8:
        connected, ptt = True, False
        sent = []
        inbox = __import__("collections").deque()
        def send(self, t): self.sent.append(t)
    e = H.Engine(dict(call="W7OFF", network=False), lambda a, **k: None)
    e.js8 = FakeJS8()
    e._js8_cmd("W7QQQ", "", "HFC?", [], 0.0, 10.0)
    e._js8_tick(100.0)
    check("Network OFF: no HFC? answer", not e.js8.sent, str(e.js8.sent))


def callout_delivery():
    A, D = "W7QQQ", "W7KKK"
    links = set()
    ms = S.MultiSim([A, D], 8, cfgs={A: dict(network=True)}, links=links, seed=3)
    ms.st[A].cmd_send_msg(D, "", "Your traffic", [], 0)
    ms.run(150, stop=lambda: ms.st[A].failed)
    links.add(pair(A, D))
    ms.st[D].cmd_callout(ms.t)
    ms.run(60, stop=lambda: ms.events(A, "callout"))
    t_heard = ms.t
    ms.run(30, stop=lambda: any(k["type"] == "CONREQ" for k in ms.events(A, "tx_frame")))
    dt = ms.t - t_heard
    ms.run(300, stop=lambda: ms.events(D, "message"))
    check("Call Out heard: holder starts delivering within 4 s", dt <= 4.2, "%.1f s" % dt)
    check("Call Out heard: message delivered", bool(ms.events(D, "message")))
    # Network OFF holder: asks first
    ms2 = S.MultiSim([A, D], 8, links=set(), seed=3)
    ms2.st[A].cmd_send_msg(D, "", "Your traffic", [], 0)
    ms2.run(150, stop=lambda: ms2.st[A].failed)
    ms2.links.add(pair(A, D))
    ms2.st[D].cmd_callout(ms2.t)
    ms2.run(60, stop=lambda: ms2.st[A].asks)
    ms2.run(20)
    check("Call Out heard, Network OFF: asks, sends nothing yet", "held:" + D in ms2.st[A].asks
          and not any(k["type"] == "CONREQ" for k in ms2.events(A, "tx_frame") if True), str(list(ms2.st[A].asks)))


def calling_channel():
    e = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
    now = 100.0
    e.ch_last_busy[2] = now                              # noise / another mode on 1200 Hz
    e.peer = "W7KKK"
    c1 = e._call_channel(now)
    e.ch_link_seen[2] = now - 5                           # another HF Courier link on 1200 Hz
    c2 = e._call_channel(now)
    e.cfg["slow_pc"] = True
    c3 = e._call_channel(now)
    check("calls stay on 1200 Hz with only noise there", c1 == 2, "channel %s" % c1)
    check("calls move to 600 Hz when an HF Courier link is on 1200", c2 == 1, "channel %s" % c2)
    check("Slow PC station: calls only on 1200 Hz", c3 == 2, "channel %s" % c3)


def find_once():
    A = "W7QQQ"
    ms = S.MultiSim([A, "W7XXX"], 8, cfgs={A: dict(network=True)}, links=set(), seed=2)
    ms.st[A].cmd_send_msg("W7KKK", "", "anyone?", [], 0)
    ms.run(160)
    finds = [k for k in ms.events(A, "tx_frame") if k["type"] == "FIND"]
    check("Find searches once (no repeat)", len(finds) == 1 and bool(ms.st[A].failed),
          "%d FIND frame(s); held: %s" % (len(finds), bool(ms.st[A].failed)))


def min_snr():
    e = H.Engine(dict(call="W7QQQ", network=True, lim_snr=-5, lim_cool_min=0, lim_duty=0), lambda a, **k: None)
    e._hear("W7KKK", -8.0, 0.0)
    e._link("W7QQQ", "W7KKK", -8.0, 0.0)
    it = dict(hdr=dict(src="W7QQQ", dst="W7KKK", id="Q1", hops=[], via=[]), inner=b"F\x01x" + blob(2000),
              tries=0, not_before=0, desc="f", oid="Q1", next="W7KKK", t0=time.time())
    t = dict(it, inner=b"Thello", oid="Q2", hdr=dict(it["hdr"], id="Q2"), desc="t")
    e.fwdq.extend([it, t])
    e._start_fwd(1.0)
    check("min SNR: file waits on a -8 dB path, text goes", it in e.fwdq and t in (e.auto_batch or []),
          it.get("lim_why", ""))


if __name__ == "__main__":
    t0 = time.time()
    duty_unit()
    calling_channel()
    min_snr()
    resume_off_waits()
    have_skip()
    have_needed()
    size_limits()
    network_off_quiet()
    callout_delivery()
    find_once()
    network_off_rollcall()
    cooldown()
    cut_and_resume()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad), " (%.0f s)" % (time.time() - t0))
