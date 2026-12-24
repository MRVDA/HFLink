# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.7: stations save blocks they hear; Get missing blocks; fldigi (receive only) + FLMSG forms.
A stand-in fldigi (XML-RPC on a local port, same text.get_rx_length / text.get_rx calls) feeds
copied text. Usage: python test_blocks_fldigi.py"""
import os
import random
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import hfcourier as H
import sim_test as S
from test_flmsg import FORM, damage

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-56s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def overheard_blocks():
    """W7AAA fills a file for W7QQQ; N7CCC only listens - and ends up with the whole file."""
    calls = ["W7QQQ", "W7AAA", "N7CCC"]
    blob = bytes(np.random.default_rng(5).integers(0, 256, 2000, dtype=np.uint8))
    cfgs = {c: dict(rx_dir=tempfile.mkdtemp(), network=True) for c in calls}
    with open(os.path.join(cfgs["W7AAA"]["rx_dir"], "Sitrep.b2s"), "wb") as f:
        f.write(blob)
    ms = S.MultiSim(calls, 6, cfgs=cfgs, seed=4)
    ms.st["W7QQQ"].cmd_get_file("sitrep.b2s", 0)
    ms.run(900, stop=lambda: ms.events("W7QQQ", "file") and not any(ms.tx.values()))
    ms.run(5)
    got = [f for f in ms.events("N7CCC", "file") if f["data"] == blob]
    rows = ms.st["N7CCC"].partial_rows()
    # it can only keep what it decoded: the whole file, or a partial file with the rest to ask for
    ok = bool(got) or (rows and rows[0]["have"] >= 0.8 * rows[0]["total"])
    check("listening station kept the blocks it heard", ok,
          "whole file (%s)" % got[0]["src"] if got else "partial: %d of %d blocks" % (rows[0]["have"], rows[0]["total"]))
    check("...and it never transmitted", not ms.events("N7CCC", "tx_frame"))


def missing_blocks():
    """W7QQQ gets half of a file, the sender goes away; later another station has it:
    Get missing blocks asks only for the rest."""
    calls = ["W7QQQ", "W7AAA", "W7BBB"]
    blob = bytes(np.random.default_rng(6).integers(0, 256, 2000, dtype=np.uint8))
    cfgs = {c: dict(rx_dir=tempfile.mkdtemp(), state_dir=tempfile.mkdtemp(), network=True) for c in calls}
    for c in ("W7AAA", "W7BBB"):
        with open(os.path.join(cfgs[c]["rx_dir"], "Map.b2s"), "wb") as f:
            f.write(blob)
    links = {frozenset(("W7QQQ", "W7AAA"))}            # W7BBB not heard yet
    ms = S.MultiSim(calls, 6, cfgs=cfgs, seed=7, links=links)
    R = ms.st["W7QQQ"]
    R.cmd_get_file("map.b2s", 0)
    ms.run(900, stop=lambda: R.fill is not None and R.fill.get("stage") == "run"
           and sum(b is not None for b in R.fill["have"]) >= len(R.fill["have"]) // 2)
    links.discard(frozenset(("W7QQQ", "W7AAA")))       # W7AAA goes off the air mid-transfer
    ms.run(900, stop=lambda: R.fill is None)
    rows = R.partial_rows()
    check("broken transfer: blocks kept as a partial file", len(rows) == 1 and 0 < rows[0]["have"] < rows[0]["total"],
          "%s" % [(r["name"], r["have"], r["total"]) for r in rows])
    # saved to disk and back
    R.save_partials()
    R2 = H.Engine(dict(call="W7QQQ", state_dir=cfgs["W7QQQ"]["state_dir"]))
    R2.load_partials()
    check("partial file survives a restart", [r["have"] for r in R2.partial_rows()] == [r["have"] for r in rows])
    have0 = rows[0]["have"]
    links.add(frozenset(("W7QQQ", "W7BBB")))
    tx0 = len(ms.events("W7BBB", "tx_frame"))
    R.cmd_get_missing(rows[0]["key"], ms.t)
    t0 = ms.t
    ms.run(900, stop=lambda: [f for f in ms.events("W7QQQ", "file") if f["data"] == blob])
    ok = [f for f in ms.events("W7QQQ", "file") if f["data"] == blob]
    logs = [k["text"] for e, k in ms.ev["W7QQQ"] if e == "log" and "Already holding" in k["text"]]
    check("Get missing blocks: completed from another station", bool(ok) and not R.partials,
          "%.0f s; %s" % (ms.t - t0, logs[0] if logs else "no prefill"))


def fake_fldigi():
    """A stand-in for fldigi's XML-RPC: text.get_rx_length / text.get_rx."""
    from xmlrpc.server import SimpleXMLRPCServer
    import xmlrpc.client
    st = dict(text="")
    srv = SimpleXMLRPCServer(("127.0.0.1", 0), logRequests=False, allow_none=True)
    srv.register_function(lambda: len(st["text"]), "text.get_rx_length")
    srv.register_function(lambda a, n: xmlrpc.client.Binary(st["text"][a:a + n].encode("latin-1")), "text.get_rx")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return st, srv.server_address[1]


def fldigi_tests():
    # 1.9.12: Listen to fldigi is off in the program (it could freeze fldigi); test it switched off,
    # then switch it on here only to keep the code itself tested for when it comes back.
    e0 = H.Engine(dict(call="W7QQQ", fldigi_on=True, fldigi_port=1), lambda a, **k: None)
    e0._fldigi_tick(0.0)
    check("Listen to fldigi is off (never contacts fldigi, even with the old setting on)", e0.fldigi is None)
    H.FLDIGI_LINK_ENABLED = True
    st, port = fake_fldigi()
    ev = []
    e = H.Engine(dict(call="W7QQQ", fldigi_on=True, fldigi_port=port), lambda a, **k: ev.append((a, k)))
    t = 0.0

    def pump(sec):
        nonlocal t
        end = time.time() + sec
        while time.time() < end:
            e._fldigi_tick(t)
            t += 0.5
            time.sleep(0.1)
    pump(1.5)
    check("connects to fldigi (receive only)", e.fldigi is not None and e.fldigi.connected)
    name = "N0CALL-20261216-1830.213"
    st["text"] += "CQ CQ de W7XYZ\n" + H.make_wrap(name, FORM) + "\nW7XYZ K\n"
    pump(1.5)
    files = [k for a, k in ev if a == "file"]
    check("clean FLMSG form copied from fldigi, checksum good", files and files[0]["data"].decode("latin-1") == FORM,
          files[0]["name"] if files else "")
    # a second form, damaged twice; the third damaged copy lets HF Courier rebuild it
    rng = random.Random(9)
    name2 = "N0CALL-20261216-1900.213"
    form2 = FORM.replace("42 people", "57 people")
    chk = H.wrap_crc("[WRAP:fn %s]" % name2 + form2)
    n = 0
    for k in range(4):
        bad = damage(form2, 0.004, rng)
        st["text"] += "[WRAP:beg][WRAP:lf][WRAP:fn %s]%s[WRAP:chksum %s][WRAP:end]\n" % (name2, bad, chk)
        pump(1.0)
        n += 1
        if any(a == "file" and k2["name"] == name2 for a, k2 in ev):
            break
    got = [k2 for a, k2 in ev if a == "file" and k2["name"] == name2]
    check("damaged FLMSG copies rebuilt into the right form", got and got[0]["data"].decode("latin-1") == form2,
          "after %d copies" % n)
    e.fldigi.stop = True


if __name__ == "__main__":
    fldigi_tests()
    overheard_blocks()
    missing_blocks()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))
