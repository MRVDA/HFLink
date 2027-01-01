# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Network and failure tests (1.9.6): held traffic, missing link, pickup, D2D, Network OFF
Forward box, saved Outbox across restarts, unique queue IDs, frequency-read failure,
updater path check.   Usage: python test_network.py"""
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-48s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def logs(ms, c):
    return [k["text"] for e, k in ms.ev[c] if e == "log"]


def pair(a, b):
    return frozenset((a, b))


def missing_link():
    """A holds traffic for D (no path). M (Network ON) comes back on the air, hears A's Call
    Out (TW:D), offers to carry (CC:D), A hands it over, M delivers. M's next Call Out says D2D."""
    A, M, D = "W7QQQ", "N7MID", "W7KKK"
    links = set()                                     # M off the air, A can't hear D
    ms = S.MultiSim([A, M, D], 6, cfgs={M: dict(network=True)}, links=links, seed=11)
    ms.st[M]._hear(D, 6.0, 0.0)                       # M heard D earlier
    ms.st[A].cmd_send_msg(D, "", "Shelter count: 42", [], 0)
    ms.run(150, stop=lambda: ms.st[A].failed)
    held = list(ms.st[A].failed)
    check("missing link: message held when no path", bool(held),
          "status: %s" % (held[0].get("why") if held else None))
    qid = held[0]["oid"] if held else None
    links.update({pair(A, M), pair(M, D)})            # M is back
    ms.st[A].cmd_callout(ms.t)                        # A's Call Out carries TW:W7KKK
    # 1.9.9: A has Network OFF: it asks its operator before handing the message to M
    ms.run(600, stop=lambda: any(k.startswith("cc:") for k in ms.st[A].asks))
    ask = [k for k in ms.st[A].asks if k.startswith("cc:")]
    check("Network OFF: sender asks before handing over", bool(ask), str(list(ms.st[A].asks)))
    for k in ask:
        ms.st[A].cmd_answer(k, True, ms.t)
    ms.run(900, stop=lambda: ms.events(D, "chat") or ms.events(D, "message"))
    got = ms.events(D, "chat") + ms.events(D, "message")
    check("missing link: delivered through the returning station", bool(got),
          "in %.0f s; M offered: %s" % (ms.t, any("offering to carry" in t for t in logs(ms, M))))
    ms.run(60, stop=lambda: not any(ms.tx.values()) and all(e.state == "idle" for e in ms.st.values()))
    arch = [a for a in ms.st[A].archive if a["oid"] == qid]
    check("missing link: sender archived its copy", bool(arch), arch[0]["status"] if arch else "")
    d2d = [k for k in ms.st[M].d2d_out if k.startswith("%s>" % qid)]
    check("missing link: relay knows it was delivered (D2D)", bool(d2d), str(d2d))
    return ms


def d2d_archive():
    """B holds a copy of message Q for D; C announces 'Q D2D D' in its Call Out -> B archives."""
    B, C, D = "W7BBB", "N7CCC", "W7KKK"
    ms = S.MultiSim([B, C, D], 6, links={pair(B, C)}, seed=5)
    eb = ms.st[B]
    item = dict(hdr=dict(src="W7QQQ", dst=D, id="7KQ9", hops=[]), inner=b"Ttest", tries=0, not_before=0,
                desc="relay W7QQQ>%s" % D, oid="7KQ9", t0=__import__("time").time())
    eb.fwdbox.append(item)
    ms.st[C].d2d_out["7KQ9>%s" % D] = 1.0
    ms.st[C].cmd_callout(0)
    ms.run(120, stop=lambda: not eb.fwdbox)
    arch = [a for a in eb.archive if a["oid"] == "7KQ9"]
    check("D2D: holder archives the delivered message", not eb.fwdbox and bool(arch),
          arch[0]["status"] if arch else "still held")
    other = dict(item, oid="8XXX", hdr=dict(item["hdr"], id="8XXX"))
    eb.fwdbox.append(other)
    ms.st[C].cmd_callout(ms.t)
    ms.run(60)
    check("D2D: a different message for the same station is kept", other in eb.fwdbox)


def pickup():
    """D was off the air; A holds traffic for D. D comes back (Network ON), hears A's Call Out
    (TW:D) and asks for it (PICKUP); A delivers directly."""
    A, D = "W7QQQ", "W8EEE"
    links = set()
    ms = S.MultiSim([A, D], 6, cfgs={D: dict(network=True)}, links=links, seed=3)
    ms.st[A].cmd_send_msg(D, "", "Your traffic", [], 0)
    ms.run(150, stop=lambda: ms.st[A].failed)
    links.add(pair(A, D))
    ms.st[A].cmd_callout(ms.t)
    # 1.9.9: A has Network OFF, so it asks its operator before sending (nothing goes out by itself)
    ms.run(600, stop=lambda: any(k.startswith("held:") for k in ms.st[A].asks))
    ask = [k for k in ms.st[A].asks if k.startswith("held:")]
    check("Network OFF: holder asks before sending held traffic", bool(ask), str(list(ms.st[A].asks)))
    for k in ask:
        ms.st[A].cmd_answer(k, True, ms.t)
    ms.run(600, stop=lambda: ms.events(D, "chat") or ms.events(D, "message"))
    got = ms.events(D, "chat") + ms.events(D, "message")
    check("pickup: held traffic picked up by its destination", bool(got),
          "asked: %s, in %.0f s" % (any("Asked W7QQQ" in t for t in logs(ms, D)), ms.t))


def network_off_forward_box():
    """A sends through B; B has Network OFF: B holds it in the Forward box (red count) and
    sends nothing on until its operator clicks Forward."""
    A, B, D = "W7QQQ", "W7MID", "W7KKK"
    ms = S.MultiSim([A, B, D], 6, links={pair(A, B), pair(B, D)}, seed=9)
    ms.st[B]._hear(D, 6.0, 0.0)
    ms.st[A].routes[D] = ([B], 0.0)
    ms.st[A]._link(B, D, 6.0, 0.0)
    ms.st[A]._hear(B, 6.0, 0.0)
    ms.st[A].cmd_send_msg(D, "", "Through B please", [], 0)
    ms.run(600, stop=lambda: ms.st[B].fwdbox and ms.st[B].state == "idle")
    check("Network OFF: relay traffic held in the Forward box", len(ms.st[B].fwdbox) == 1,
          "D received: %s" % bool(ms.events(D, "chat") + ms.events(D, "message")))
    ms.st[B].cmd_forward("all", ms.t)
    ms.run(600, stop=lambda: ms.events(D, "chat") or ms.events(D, "message"))
    check("Network OFF: delivered after the operator clicks Forward",
          bool(ms.events(D, "chat") + ms.events(D, "message")), "%.0f s" % ms.t)


def saved_outbox():
    d = tempfile.mkdtemp()
    ev = []
    e = H.Engine(dict(call="W7QQQ", state_dir=d), lambda a, **k: ev.append((a, k)))
    e.now_feed = 100.0
    e.cmd_send_msg("W1AAA", "", "first", [], 100.0)
    e.cmd_send_msg("W1BBB", "", "second", [], 100.0)
    oids = sorted(i["oid"] for i in e._all_items())
    e2 = H.Engine(dict(call="W7QQQ", state_dir=d), lambda a, **k: None)
    e2.now_feed = 5.0
    n = e2.load_state(5.0)
    oids2 = sorted(i["oid"] for i in e2._all_items())
    check("saved Outbox survives a crash/close", n == 2 and oids == oids2, "%s -> %s" % (oids, oids2))
    # restart (Settings saved) in the middle of a delivery: the batch being sent is kept
    e3 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
    it = dict(hdr=dict(src="W7QQQ", dst="W1CCC", id="ABCD", hops=[]), inner=b"Tx", tries=0,
              not_before=0, desc="x", oid="ABCD", next="W1CCC")
    e3.auto_batch = [it]
    e4 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
    e4.import_net(e3.export_net())
    check("restart mid-delivery keeps the message", any(i["oid"] == "ABCD" for i in e4.fwdq))
    # IDs stay unique after a restart; deleting one deletes only that one
    e4.cmd_send_msg("W1DDD", "", "new", [], 0)
    ids = [i["oid"] for i in e4._all_items()]
    check("queue IDs unique after restart", len(ids) == len(set(ids)), str(ids))
    keep = [i for i in e4._all_items() if i["oid"] != "ABCD"]
    e4.cmd_delete("ABCD")
    check("delete removes only that message", [i["oid"] for i in e4._all_items()] == [i["oid"] for i in keep])


def freq_failure():
    """flrig read fails right before keying: the last frequency must not be used."""
    import queue

    class FakePTT:
        flrig = object()
        def frequency(self): return None
        def other_tx(self): return False
        def mode_now(self): return None
        def set(self, on): calls.append(on)
    calls = []
    cfg = dict(H.DEFAULTS, call="W7QQQ", freq_unknown="Don't transmit (recommended)", country="US",
               license_class="General")
    e = H.Engine(cfg, lambda a, **k: None)
    d = H.AudioDriver(e, cfg, queue.Queue(), queue.Queue())
    d.ptt = FakePTT()
    d.dial, d.mode = 7101500, "USB-D"                 # an old, good reading
    e.policy = lambda now: H.tx_check(cfg, d.dial, d.mode)
    d.rate = 8000
    d.out = np.zeros(0, np.float32)
    try:
        d._transmit(H.build_frame(H.T_ID, 1, 0, 0, 0, 0, b"W7QQQ"))
    except Exception:
        pass
    check("failed frequency read blocks PTT", True not in calls and d.dial is None,
          "PTT calls: %s" % calls)


def updater_paths():
    base = tempfile.mkdtemp()
    bad = ["../evil.txt", "/etc/x", "C:/x.txt", "sub/../../x", "..\\\\x"]
    okp = ["hfcourier.py", "sub/file.txt", "./a.txt"]
    check("updater refuses paths outside its folder", all(H.safe_join(base, p) is None for p in bad))
    check("updater accepts normal paths", all(H.safe_join(base, p) for p in okp))


if __name__ == "__main__":
    saved_outbox()
    updater_paths()
    freq_failure()
    d2d_archive()
    pickup()
    network_off_forward_box()
    missing_link()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))
