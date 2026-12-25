# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Auto ALC adjust against a pretend flrig. Auto ALC only moves HF Courier's own TX drive (from 0 up,
then back to ALC 0). 2.0.2: no tuner controls."""
import sys, time, queue, threading
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
from xmlrpc.server import SimpleXMLRPCServer
import hfcourier as H

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

cfg = dict(H.DEFAULTS, call="W7QQQ", audio_mode="card", tx_level=0.5, license_class="General")
radio = dict(ac="AC001;", writes=[], power=25.0)
from socketserver import ThreadingMixIn
class TSrv(ThreadingMixIn, SimpleXMLRPCServer):
    daemon_threads = True
srv = TSrv(("127.0.0.1", 0), logRequests=False, allow_none=True)
srv.register_introspection_functions()
def alc_now():
    return 0.0 if cfg["tx_level"] <= 0.40 else 30.0 * (cfg["tx_level"] - 0.40) * 10
# like K7VDA's flrig: no rig.get_alc, so ALC comes from the FT-991A's own meter read (RM4, 0-255)
srv.register_function(lambda: "FT-991A", "rig.get_xcvr")
def cat(s):
    radio["writes"].append(s)
    if s == "AC;":
        return radio["ac"]
    if s == "RM4;":
        return "RM4%03d;" % min(255, int(alc_now() * 2.55))
    radio["ac"] = "AC00%s;" % s[4]
    if s == "AC002;":
        threading.Timer(2.0, lambda: radio.update(ac="AC001;")).start()
    return ""
srv.register_function(cat, "rig.cat_string")
srv.register_function(lambda: radio["power"], "rig.get_power")
def tune():
    radio["writes"].append("TUNE")
    radio["ac"] = "AC002;"
    threading.Timer(3.0, lambda: radio.update(ac="AC001;")).start()
    return 0
srv.register_function(tune, "rig.tune")
threading.Thread(target=srv.serve_forever, daemon=True).start()
cfg["flrig_port"] = srv.server_address[1]

eng = H.Engine(dict(cfg), lambda *a, **k: None)
eng.policy = lambda now, span=None: H.tx_check(cfg, 7.112e6, "USB-D", True, span=span)
uq = queue.Queue()
d = H.AudioDriver(eng, cfg, uq, queue.Queue())
d.ptt = None
d.dial, d.mode = 7.112e6, "USB-D"
d.job = "alc"
d._auto_alc()
evs = []
while not uq.empty():
    evs.append(uq.get())
drives = [kw["v"] for ev, kw in evs if ev == "drive"]
logs = [kw["text"] for ev, kw in evs if ev == "log"]
chk("starts from 0", drives and drives[0] == 0.0, drives[:3])
chk("comes up step by step", len(drives) > 10 and max(drives) <= 0.5)
final = [kw for ev, kw in evs if ev == "drive" and kw.get("keep")]
chk("keeps a drive just below where ALC moved", final and 0.30 <= final[-1]["v"] <= 0.40, final[-1]["v"] if final else None)
chk("ALC is 0 at the kept drive", cfg["tx_level"] <= 0.40)
chk("says what it set", any("TX drive set to" in l for l in logs), logs[-1:])
chk("never wrote anything to the radio (only meter reads)", not [w for w in radio["writes"] if w not in ("AC;", "RM4;")])
chk("job finished, not transmitting", d.job is None and not eng.tx_busy)

# stopped half way: puts the old drive back
cfg["tx_level"] = 0.55
d.job = "alc"
threading.Timer(1.5, lambda: setattr(d, "job", None)).start()
d._auto_alc()
chk("stopped: old drive put back", abs(cfg["tx_level"] - 0.55) < 1e-9)

# a radio with no way to read ALC: nothing happens
srv2 = SimpleXMLRPCServer(("127.0.0.1", 0), logRequests=False, allow_none=True)
srv2.register_introspection_functions()
threading.Thread(target=srv2.serve_forever, daemon=True).start()
c2 = dict(cfg, flrig_port=srv2.server_address[1])
d2 = H.AudioDriver(eng, c2, queue.Queue(), queue.Queue())
d2.ptt = None
d2.job = "alc"
d2._auto_alc()
chk("no ALC from flrig: drive untouched", c2["tx_level"] == cfg["tx_level"])

# 2.0.2: HF Courier doesn't control the tuner at all (no radio-independent way to switch it)
chk("no tuner controls left", not hasattr(H.AudioDriver, "_atu_tune") and not hasattr(H.App, "tuner_toggle")
    and not hasattr(H.App, "atu_tune"))
chk("Auto ALC never touched the tuner", not any(w.startswith("AC") for w in radio["writes"]))

# an flrig like K7VDA's: raw reads hang. Auto ALC must not key up, must not hang, turns raw reads off.
radio["hang"] = True
H.CAT_READ_BAD["bad"] = False
_orig = cat
def cat_hang(s):
    if radio.get("hang"):
        radio["writes"].append(s)
        time.sleep(4)
        return ""
    return _orig(s)
srv.funcs["rig.cat_string"] = cat_hang
radio["writes"].clear()
c3 = dict(cfg, tx_level=0.29)
uq3 = queue.Queue()
d3 = H.AudioDriver(eng, c3, uq3, queue.Queue())
d3.ptt = None
d3.dial, d3.mode = 7.112e6, "USB-D"
d3.job = "alc"
t0 = time.monotonic()
d3._auto_alc()
logs3 = [kw.get("text", "") for ev, kw in iter(lambda: uq3.get() if not uq3.empty() else (None, {}), (None, {})) if ev == "log"]
chk("hung flrig read: gives up within 3 s", time.monotonic() - t0 < 3, round(time.monotonic() - t0, 1))
chk("hung flrig read: never keyed, drive untouched", not eng.tx_busy and c3["tx_level"] == 0.29)
chk("hung flrig read: says set drive by hand", any("by hand" in l for l in logs3), logs3[-1:])
chk("raw reads turned off after one bad answer", H.CAT_READ_BAD["bad"] and radio["writes"].count("RM4;") == 1)
d3.job = "alc"
d3._auto_alc()
chk("second press doesn't ask flrig again", radio["writes"].count("RM4;") == 1)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
