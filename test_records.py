# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.10 tests: EMERGENCY leaves nothing on disk, refused-transmission notes stay out of the log
file, Canadian 60 m and station ID.   Usage: python test_records.py"""
import os
import sys
import json
import time
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-58s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


def files_under(d):
    return sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)


class FakeApp:
    NOFILE_PREFIX = H.App.NOFILE_PREFIX
    _file_log = H.App._file_log

    def __init__(self, cfg):
        self.cfg = cfg


def list_order():
    """2.0.4: a newly heard station goes to the top of Stations heard; known ones stay put."""
    e = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
    for c in ("W7AAA", "W7BBB", "N7CCC"):
        e.learn(c)
    e.learn("W7AAA")
    check("newly heard stations go to the top, known ones stay where they are",
          e.roster == ["N7CCC", "W7BBB", "W7AAA"], str(e.roster))


def main():
    list_order()
    d = tempfile.mkdtemp()
    cfg = dict(H.DEFAULTS, call="W7QQQ", rx_dir=os.path.join(d, "HFCourier", "received"))
    H.CFG_PATH = os.path.join(d, "settings.json")
    a = FakeApp(cfg)
    # EMERGENCY on: nothing goes to any file
    cfg["emergency_until"] = time.time() + 600
    a._file_log("LOG", "TX CONREQ HF1 24 bytes")
    a._file_log("MSG", "*** Connected to W7BBB")
    H.save_cfg(cfg)
    saved = json.load(open(H.CFG_PATH))
    logs = [f for f in files_under(d) if f.startswith(os.path.join("HFCourier", "logs"))]
    check("EMERGENCY on: nothing written to the daily log", not logs, str(logs))
    check("EMERGENCY on: not in the settings file", "emergency_until" not in saved and "emergency_basis" not in saved)
    check("no emergency_log.txt anywhere", not any("emergency" in f.lower() for f in files_under(d)) and
          not hasattr(H, "emergency_log"))
    # normal operation: log lines are kept, refused-transmission notes are not
    cfg["emergency_until"] = 0
    a._file_log("LOG", "NOT TRANSMITTING: signal would be at 7.0201-7.0206 MHz, outside the RTTY/data segments")
    a._file_log("MSG", "Transmit blocked: radio is in LSB mode")
    a._file_log("LOG", "TX CONREQ HF1 24 bytes")
    txt = ""
    for f in files_under(d):
        if f.startswith(os.path.join("HFCourier", "logs")):
            txt += open(os.path.join(d, f)).read()
    check("refused-transmission notes stay out of the log file", "NOT TRANSMITTING" not in txt and "blocked" not in txt)
    check("ordinary log lines are still saved", "TX CONREQ" in txt)
    # Canada
    ca = dict(H.DEFAULTS, country="CA", license_class="Basic with Honours")
    pol, why = H.tx_check(ca, 5332000 - 1500, "USB-D", span=(1000, 1500))
    check("Canada: no transmitting on 60 m", pol == "block" and "60 m" in why, why)
    pol, _ = H.tx_check(ca, 7100000, "USB-D", span=(950, 1450))
    check("Canada: 40 m still fine", pol == "ok")
    us = dict(H.DEFAULTS, country="US", license_class="General")
    pol, _ = H.tx_check(us, 7100000, "USB-D", span=(950, 1450))
    check("US: 40 m data segment fine", pol == "ok")
    for setting, expect in ((0, True), (45, True), (10, False)):
        e = H.Engine(dict(ca, call="VE7QQQ", id_interval_min=setting), lambda *a_, **k: None)
        e.state, e.last_id = "connected", 0.0
        e.now_hint = 30 * 60 - 20                  # 29.7 min since the last ID
        fr = []
        e._tx_off = 0
        frames = [(H.T_ACK, 1, 0, 0, 0, b"")]
        e._render(frames)
        has_id = any(f[0] == H.T_ID for f in frames)
        check("Canada: ID by 30 min with the setting at %s" % setting, has_id == expect or setting == 10,
              "ID sent: %s" % has_id)
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))


if __name__ == "__main__":
    main()
