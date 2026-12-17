# HFLink - Copyright (C) 2026 MRVDA (github.com/MRVDA/HFLink)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.7: FLAMP detection inside HFLink, and turn order. Usage: python test_flamp_engine.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hflink as H
import sim_test as S
from test_flamp_detect import mfsk32

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-56s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def flamp_run(override, js8ch, flamp_from=5, flamp_to=125, limit=600):
    """W7QQQ sends a message to W7BBB while a FLAMP transfer (MFSK32 at 900 Hz) is on the air."""
    cfg = dict(flamp_override=override, js8_channels=js8ch)
    ms = S.MultiSim(["W7QQQ", "W7BBB"], 6, cfgs={"W7QQQ": cfg, "W7BBB": dict(cfg)}, seed=3)
    ms.st["W7QQQ"]._hear("W7BBB", 6, 0)
    rng = np.random.default_rng(1)
    fl = mfsk32(900, int((flamp_to - flamp_from) * H.FS), rng) * 0.3
    tx_times, chans = [], set()
    feeds = {c: ms.st[c].feed for c in ms.st}

    def mk(c):
        def feed(x, now):
            i = int((now - flamp_from) * H.FS)
            if 0 <= i < len(fl):
                seg = fl[i:i + len(x)]
                x = np.array(x, float)
                x[:len(seg)] += seg
            return feeds[c](x, now)
        return feed
    for c in ms.st:
        ms.st[c].feed = mk(c)
    for c in ms.st:
        o = ms.st[c].emit

        def em(ev, _c=c, _o=o, **kw):
            if ev == "ptt" and kw.get("on"):
                tx_times.append((_c, ms.t, ms.st[_c].sess_ch if ms.st[_c].state != "idle" else 2))
            _o(ev, **kw)
        ms.st[c].emit = em
    ms.run(10)
    ms.st["W7QQQ"].cmd_send_msg("W7BBB", "", "Shelter count 42, need cots", [], ms.t)
    ms.run(limit, stop=lambda: ms.events("W7BBB", "chat") or ms.events("W7BBB", "message"))
    got = ms.events("W7BBB", "chat") + ms.events("W7BBB", "message")
    during = [t for t in tx_times if flamp_from + 6 < t[1] < flamp_to]
    return got, ms.t, during, tx_times


def flamp_tests():
    got, t, during, tx = flamp_run(False, False)
    check("FLAMP on the air: HFLink keeps quiet", not during, "keyed up during FLAMP: %d" % len(during))
    check("...and sends after FLAMP ends (+60 s)", bool(got) and t > 185, "delivered at %.0f s (FLAMP ended at 125 s)" % t)
    got, t, during, tx = flamp_run(True, True)
    chs = {c for _, _, c in during}
    check("override + channels 3-4: sends during FLAMP on 3 or 4", bool(got) and t < 125 and chs <= {3, 4},
          "delivered at %.0f s on channel(s) %s" % (t, sorted(chs)))


def turn_order():
    calls = ["W7A%02d" % i for i in range(8)]
    group = [dict(call=c) for c in calls[:6]]           # 6 members, 2 guests
    engines = {}
    for c in calls:
        e = H.Engine(dict(call=c, group=group))
        for o in calls:
            if o != c:
                e._hear(o, 0, 100.0)
        engines[c] = e
    ok_all = True
    for wall in (0, 15, 30, 45):
        places = {c: e.turn_place(sorted(o for o in calls if o != c), wall) for c, e in engines.items()}
        ok_all &= sorted(places.values()) == list(range(8))
        ok_all &= places["W7A06"] >= 6 and places["W7A07"] >= 6
    check("turn order: every station gets its own place", ok_all)
    firsts = {min(calls, key=lambda c: engines[c].turn_place(sorted(o for o in calls if o != c), w))
              for w in range(0, 90, 15)}
    check("turn order rotates (different station first each period)", len(firsts) == 6, str(sorted(firsts)))
    d = [engines["W7A03"].turn_delay(110.0) for _ in range(5)]
    check("place in line costs about 1.5 s each", max(d) < 1.0 + 1.5 * 7 + 0.5, "%.1f-%.1f s" % (min(d), max(d)))


if __name__ == "__main__":
    turn_order()
    flamp_tests()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))
