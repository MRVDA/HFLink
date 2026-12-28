# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.0: HFLink is now HF Courier. New words go out, old HFLink words are still understood,
and HFLink settings are copied over the first time."""
import os, sys, json, tempfile
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
home = tempfile.mkdtemp()
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
json.dump({"call": "W7AAA", "freq_table": [{"mhz": 7.1125, "desc": "net"}]},
          open(os.path.join(home, ".hflink.json"), "w"))
import hfcourier as H

ok = True
def chk(name, c):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name)

chk("name is HF Courier", H.APP == "HF Courier")
chk("version 2.x", H.VERSION.startswith("2."))
cfg = H.load_cfg()
chk("HFLink settings copied over", cfg.get("call") == "W7AAA" and os.path.exists(os.path.join(home, ".hfcourier.json")))
chk("old settings file left in place", os.path.exists(os.path.join(home, ".hflink.json")))
chk("old words understood", H.new_cmds(["HFL?", "HL20", "HL31", "HFL", "HL41", "TEXT"]) ==
    ["HFC?", "HC20", "HC31", "HFC", "HC41", "TEXT"])

class FakeJ:
    connected = True
    def __init__(s): s.sent = []
    def send(s, t): s.sent.append(t)
logs = []
c2 = dict(call="W7QQQ", license_class="General", country="US")
e = H.Engine(c2, lambda a, **k: logs.append(k.get("text")))
e.js8 = FakeJ()
e.policy = lambda now, span=None: H.tx_check(c2, 7.078e6, "USB", True, span=span)
e.cmd_hfl(0.0)
def outgoing_js8():                     # 2.0.9: JS8 goes out after our own signal
    e._rc_js8_due = False
    return " ".join(e.js8.sent + [q.get("js8") or "" for q in e.nb_txq])
e.js8_send(e.js8_net("HFC?"), 0.0)
sent = outgoing_js8()
chk("roll call goes out as HFC?", "HFC?" in sent and "HFL" not in sent)
e.js8.sent.clear()
e.cmd_callout(0.0)
sent = outgoing_js8()
chk("Call Out goes out as HC20", "HC20" in sent and "HL20" not in sent)
# an old HFLink station asks HFL? through JS8Call
e._js8_msg({"text": "W7BBB: @TESTNET HFL?", "frm": "W7BBB", "snr": -5, "dial": 7078000}, 100.0)
chk("old HFL? from an HFLink station heard", "W7BBB" in e.js8_queries)
e._js8_msg({"text": "W7XYZ: @TESTNET HL20 W7BBB -05 1830", "frm": "W7XYZ", "snr": 3, "dial": 7078000}, 120.0)
chk("old HL20 Call Out heard", "W7XYZ" in getattr(e, "js8_hfl", {}))
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "hfcourier.py"), encoding="utf-8").read()
outgoing = [l for l in src.splitlines() if ("js8_send" in l or "cmd_unproto" in l) and ("HL" in l or "HFL?" in l)]
chk("nothing still sends an old HFLink word", not outgoing)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
