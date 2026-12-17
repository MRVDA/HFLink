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


def flamp_run(flamp_spans, release_at=None, limit=400):
    """W7QQQ sends a message to W7BBB while FLAMP (MFSK32 at 900 Hz) is on the air in flamp_spans."""
    ms = S.MultiSim(["W7QQQ", "W7BBB"], 6, seed=3)
    ms.st["W7QQQ"]._hear("W7BBB", 6, 0)
    rng = np.random.default_rng(1)
    spans = [(a, b, mfsk32(900, int((b - a) * H.FS), rng) * 0.3) for a, b in flamp_spans]
    feeds = {c: ms.st[c].feed for c in ms.st}
    tx = []

    def mk(c):
        def feed(x, now):
            x = np.array(x, float)
            for a, b, fl in spans:
                i = int((now - a) * H.FS)
                if 0 <= i < len(fl):
                    seg = fl[i:i + len(x)]
                    x[:len(seg)] += seg
            return feeds[c](x, now)
        return feed
    for c in ms.st:
        ms.st[c].feed = mk(c)
        o = ms.st[c].emit

        def em(ev, _c=c, _o=o, **kw):
            if ev == "ptt" and kw.get("on") and _c == "W7QQQ":
                tx.append(ms.t)
            _o(ev, **kw)
        ms.st[c].emit = em
    ms.run(10)
    ms.st["W7QQQ"].cmd_send_msg("W7BBB", "", "Shelter count 42, need cots", [], ms.t)
    released = False

    def stop():
        nonlocal released
        if release_at is not None and not released and ms.t >= release_at:
            released = True
            for c in ms.st:                 # both operators turn TX back on
                ms.st[c].cmd_flamp_release(ms.t)
        return ms.events("W7BBB", "chat") or ms.events("W7BBB", "message")
    ms.run(limit, stop=stop)
    got = ms.events("W7BBB", "chat") + ms.events("W7BBB", "message")
    return got, ms.t, tx, ms


def flamp_tests():
    got, t, tx, ms = flamp_run([(5, 125)], release_at=None, limit=300)
    check("FLAMP heard: TX off, still off after FLAMP ends", not got and not [x for x in tx if x > 12],
          "keyed up: %d times in 300 s" % len([x for x in tx if x > 12]))
    got, t, tx, ms = flamp_run([(5, 125)], release_at=200, limit=300)
    first = min([x for x in tx if x >= 200] or [None]) if tx else None
    check("operator turns TX back on: sends right away", bool(got) and first is not None and first - 200 <= 4.0,
          "first key-up %.1f s after the click, delivered at %.0f s" % ((first - 200) if first else -1, t))
    got, t, tx, ms = flamp_run([(5, 125)], release_at=None, limit=800)
    first = min([x for x in tx if x > 12] or [None]) if tx else None
    check("nothing at 900 Hz for 10 min: TX back on by itself", bool(got) and first is not None and 700 < first < 760,
          "first key-up at %.0f s (FLAMP ended at 125 s)" % (first or -1))
    got, t, tx, ms = flamp_run([(5, 60), (150, 250)], release_at=100, limit=150)
    e = ms.st["W7QQQ"]
    ms.run(60)
    check("FLAMP heard again later: TX off again", e.flamp_latched, "latched: %s" % e.flamp_latched)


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
