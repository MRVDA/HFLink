#!/usr/bin/env python3
# HF Courier - test_paths.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.6: paths that don't work both ways, as seen on the air on Dec 26. HF Courier must not tie up
the radio: one round of calls then a backoff, half-open links dropped quickly, one DISC into
silence, each JS8 search answered once, files started only when both directions are good enough,
a file paused when the signal drops, and a file sent while linked resumed instead of dropped.

  python3 test_paths.py          all of it (about 10 min)
  python3 test_paths.py quick    the parts that need no long simulation"""
import os, sys, time, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["HOME"] = tempfile.mkdtemp()
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("%s %s %s" % ("OK  " if cond else "FAIL", name, extra), flush=True)

A, B = "W7AAA", "W7BBB"
NET = {A: dict(network=True), B: dict(network=True)}

def logs(ms, c):
    return [k.get("text", "") for k in ms.events(c, "log")]

def has(ms, c, words):
    return any(words in x for x in logs(ms, c))

def frames(ms, c, kind, after=-1.0):
    return [k for k in ms.events(c, "tx_frame") if k["type"] == kind]

def blob(n, seed=9):
    return bytes(np.random.default_rng(seed).integers(0, 256, n, dtype=np.uint8))


# ---------------------------------------------------------------- quick: no long simulation
def t_js8_answers():
    e = H.Engine(dict(H.DEFAULTS, call=A), lambda ev, **k: None)
    seen = []
    e.emit = lambda ev, **k: seen.append(k.get("text", ""))
    r = [e._js8_search_ok(B, 100.0), e._js8_search_ok(B, 131.0)]
    chk("JS8: the same search twice (31 s apart) is answered once", r == [True, False])
    r2 = e._js8_search_ok(B, 300.0)
    chk("JS8: searched again later - answered once more", r2 and any("searched for us again" in s for s in seen))
    r3 = e._js8_search_ok(B, 500.0)
    chk("JS8: a third search within 10 min - not answered, one-way said",
        not r3 and any("keeps searching for us" in s for s in seen))
    chk("JS8: stays quiet to it for 15 min", not e._js8_search_ok(B, 900.0) and e._js8_search_ok(B, 1500.0))


def t_backoff():
    e = H.Engine(dict(H.DEFAULTS, call=A), lambda ev, **k: None)
    now = 10000.0
    e.call_rounds[B] = [now]
    w1 = e._call_wait(B, now)
    e.call_rounds[B] = [now - 400, now]
    w2 = e._call_wait(B, now)
    e.call_rounds[B] = [now - 1000, now - 700, now]
    w3 = e._call_wait(B, now)
    chk("backoff: 5 min after the first unanswered round", 315 <= w1 <= 360, "(%.0f s)" % w1)
    chk("backoff: 10 min after the second", 615 <= w2 <= 660, "(%.0f s)" % w2)
    chk("backoff: at most 3 rounds an hour", w3 >= 2600 - 1000 + 1000 - 15, "(%.0f s)" % w3)
    it = dict(hdr=dict(src=A, dst=B), inner=b"T hi", tries=1, not_before=now + 1200, next=B, oid="AB12",
              desc="hi to W7BBB", backoff=True)
    e.fwdq.append(it)
    e.call_rounds[B] = [now - 10]
    e._hear(B, -2.0, now)
    chk("heard again: called within a minute", now + 15 <= it["not_before"] <= now + 60,
        "(in %.0f s)" % (it["not_before"] - now))


def t_report_bits():
    chk("report: one byte round trip", H.byte_snr(H.snr_byte(-6.4)) == -6 and H.byte_snr(0) is None)
    chk("report: ACK bits don't touch the 18 chunk bits",
        ((H.snr_bits6(-3) << H.ACK_REP_SHIFT) & ((1 << H.ACK_REP_SHIFT) - 1)) == 0
        and H.bits6_snr(H.snr_bits6(-3)) == -3 and max(v["maxp"] // H.CHUNK for v in H.LEVELS.values()) <= 18)


# ---------------------------------------------------------------- simulations
def t_asymmetric_report():
    # B hears A at about +10 dB; A hears B 12 dB weaker (about -2 dB)
    ms = S.MultiSim([A, B], 10, cfgs=NET, path_db={(B, A): -12})
    ms.st[A].cmd_connect(B, 0)
    ms.run(60, stop=lambda: ms.st[A].state == "connected" and ms.st[B].state == "connected")
    ms.st[A].cmd_send_text("hello")
    ms.run(40)
    e = ms.st[A]
    us = e.links.get((A, B))
    them = e.links.get((B, A))
    chk("report: A knows how B hears it (about +10), not a copy of its own -2",
        us is not None and them is not None and us[0] > them[0] + 6, "(B hears A %+.1f, A hears B %+.1f)" % (
            us[0] if us else 99, them[0] if them else 99))


def t_one_way_call():
    # A can't reach B at all; B reaches A. B calls out, A has a message for B
    ms = S.MultiSim([A, B], 10, cfgs=NET, path_db={(A, B): -80})
    ms.st[B].cmd_callout(0)
    ms.run(20)
    ms.st[A].cmd_send_msg(B, "", "anyone there?", [], ms.t)
    ms.run(600)
    n = len(frames(ms, A, "CONREQ"))
    chk("one-way: A says so in the log", has(ms, A, "one-way path"))
    chk("one-way: one round of calls, then quiet for 10 min", n <= 4, "(%d calls)" % n)


def t_half_open():
    # B calls A; A answers, but B never hears A's answer
    ms = S.MultiSim([A, B], 10, cfgs=NET, path_db={(A, B): -80})
    ms.st[B].cmd_connect(A, 0)
    ms.run(15, stop=lambda: ms.st[A].state == "connected")
    t_conn = ms.t
    ms.run(150, stop=lambda: ms.st[A].state == "idle" and ms.st[B].state == "idle")
    chk("half-open: A notices the caller didn't hear its answer", has(ms, A, "didn't hear our answer"))
    chk("half-open: A ends its side within 2 min (not 15)", ms.st[A].state == "idle", "(%.0f s)" % (ms.t - t_conn))
    chk("half-open: no DISC sent into nothing", not frames(ms, A, "DISC"))


def t_both_calling():
    ms = S.MultiSim([A, B], 10, cfgs=NET)
    for c in (A, B):                       # both heard each other first
        ms.st[c].cmd_callout(0)
        ms.run(12)
    ms.st[A].cmd_send_msg(B, "", "from A", [], ms.t)
    ms.st[B].cmd_send_msg(A, "", "from B", [], ms.t)
    ms.run(420, stop=lambda: ms.events(A, "message") and ms.events(B, "message"))
    chk("both calling: both messages delivered within 7 min",
        ms.events(A, "message") and ms.events(B, "message"), "(%.0f s)" % ms.t)


def t_one_disc():
    ms = S.MultiSim([A, B], 10, cfgs=NET)
    ms.st[A].cmd_connect(B, 0)
    ms.run(60, stop=lambda: ms.st[A].state == "connected" and ms.st[B].state == "connected")
    ms.st[B].cmd_send_msg(A, "", "a long one", [("f.bin", blob(1500))], ms.t)
    ms.run(120, stop=lambda: any(m.get("cov") and m["cov"].count(1) for m in ms.st[A].rx_msgs.values()))
    ms.path_db.update({(A, B): -80, (B, A): -80})     # the band closes both ways
    t0 = ms.t
    ms.run(400, stop=lambda: ms.st[A].state == "idle")
    discs = [1 for k in frames(ms, A, "DISC")]
    chk("silent link: A says it's waiting", has(ms, A, "Waiting for W7BBB"))
    chk("silent link: A ends it after 2 min of nothing", has(ms, A, "Nothing heard from W7BBB"),
        "(%.0f s)" % (ms.t - t0))
    chk("silent link: one DISC, not 4", len(discs) == 1, "(%d)" % len(discs))


def t_path_start():
    # A hears B at +10 dB, B hears A about -6 dB: a file must not start (-3 dB both ways)
    ms = S.MultiSim([A, B], 10, cfgs=NET, path_db={(A, B): -16})
    ms.st[B].cmd_callout(0)
    ms.run(20)
    ms.st[A].cmd_send_msg(B, "", "text first", [], ms.t)
    ms.st[A].cmd_send_msg(B, "", "with a file", [("f.bin", blob(1200))], ms.t)
    ms.run(300, stop=lambda: has(ms, A, "too weak to start"))
    ms.run(120)
    got_files = [m for m in ms.events(B, "message") if m.get("files")]
    chk("path start: A holds the file (B hears it too weakly)", has(ms, A, "too weak to start") and not got_files)
    chk("path start: the text still goes", any(m.get("text") == "text first" for m in ms.events(B, "message")))


def t_low_snr_pause():
    ms = S.MultiSim([A, B], 6, cfgs=NET)
    ms.st[B].cmd_callout(0)
    ms.run(20)
    ms.st[A].cmd_send_msg(B, "", "map", [("map.bin", blob(4000))], ms.t)
    ms.run(240, stop=lambda: ms.st[A].cur is not None and ms.st[A].cur.get("file")
           and ms.st[A].cur["done"].count(1) > 600)
    ms.path_db.update({(A, B): -13, (B, A): -13})     # the band fades to about -7 dB
    ms.run(400, stop=lambda: has(ms, A, "signal dropped"))
    ms.run(30)
    held = [i for i in ms.st[A].failed if i.get("resume")]
    chk("weak signal: A pauses the file", has(ms, A, "signal dropped"))
    chk("weak signal: it waits to resume (not lost)", bool(held))


def t_linked_resume():
    # a 5 KB file sent while already linked, at +3 dB: stopped by the 7-min limit, then resumed
    cfg = {c: dict(network=True, lim_cool_min=2.0) for c in (A, B)}
    ms = S.MultiSim([A, B], 3, cfgs=cfg)
    ms.st[A].cmd_connect(B, 0)
    ms.run(60, stop=lambda: ms.st[A].state == "connected" and ms.st[B].state == "connected")
    ms.st[A].cmd_send_msg(B, "", "map attached", [("map.bin", blob(5120))], ms.t)
    t0 = ms.t
    ms.run(2400, stop=lambda: ms.events(B, "message"))
    got = ms.events(B, "message")
    good = bool(got) and got[0]["files"] and got[0]["files"][0][1] == blob(5120)
    chk("linked send: stopped at the time limit and resumed", has(ms, A, "limit per file reached")
        and has(ms, A, "Resuming"))
    chk("linked send: the 5 KB file arrived", good, "(%.1f min)" % ((ms.t - t0) / 60))


def t_cooldown_confirmed():
    ms = S.MultiSim([A, B], 10, cfgs=NET)
    ms.st[A].cmd_connect(B, 0)
    ms.run(60, stop=lambda: ms.st[A].state == "connected" and ms.st[B].state == "connected")
    ms.path_db.update({(A, B): -80})                  # B stops hearing A
    ms.st[A].cmd_send_msg(B, "", "file", [("f.bin", blob(1500))], ms.t)
    ms.run(240, stop=lambda: ms.st[A].state == "idle")
    chk("cooldown: unanswered file data doesn't start the cooldown", ms.st[A].last_file_tx < 0)


QUICK = [t_js8_answers, t_backoff, t_report_bits]
SIMS = [t_asymmetric_report, t_one_way_call, t_half_open, t_both_calling, t_one_disc, t_path_start,
        t_low_snr_pause, t_cooldown_confirmed, t_linked_resume]

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    todo = QUICK if which == "quick" else (QUICK + SIMS if which == "all" else
                                          [f for f in QUICK + SIMS if f.__name__ == which])
    t0 = time.time()
    for f in todo:
        f()
    print(("ALL OK" if ok else "SOME FAILED") + "  (%.0f s)" % (time.time() - t0))
    sys.exit(0 if ok else 1)
