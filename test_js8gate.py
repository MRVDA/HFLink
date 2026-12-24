# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.12: nothing goes to JS8Call outside band privileges; Yes to EMERGENCY sends it at once."""
import sys, time; sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import hfcourier as H
class FakeJ:
    connected = True
    def __init__(s): s.sent = []
    def send(s, t): s.sent.append(t)
logs = []
cfg = dict(call="W7QQQ", license_class="General", country="US")
e = H.Engine(cfg, lambda a, **k: logs.append(k.get("text")))
e.js8 = FakeJ()
dial = [8.115e6]
e.policy = lambda now, span=None: H.tx_check(cfg, dial[0], "USB", True, span=span)
ok = True
def chk(name, c):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name)
chk("8.115 MHz: JS8 send refused", e.js8_send("HFC?", 0.0) is False and not e.js8.sent)
chk("refusal logged with a no-file prefix", any(l and l.startswith("Can't transmit") for l in logs))
dial[0] = 7.078e6
chk("7.078 MHz: JS8 send goes", e.js8_send("HFC?", 0.0) is True and e.js8.sent == ["HFC?"])
dial[0] = 8.115e6; e.js8.sent.clear()
e.cmd_js8_relay([], "W7XYZ", "test", 0.0)
chk("relay refused out of band, not tracked", not e.js8.sent and "W7XYZ" not in e.js8_relays)
dial[0] = None
chk("frequency unknown (block setting): refused", e.js8_send("HFC?", 0.0) is False)
cfg["emergency_until"] = -1; dial[0] = 8.115e6
chk("EMERGENCY on: goes", e.js8_send("HFC?", 0.0) is True)
chk("band reason counts as band", H.tx_block_is_band(H.tx_check(dict(license_class="General"), 8.115e6, "USB")[1]))
chk("LSB mode is not a band reason", not H.tx_block_is_band(H.tx_check(dict(license_class="General"), 7.078e6, "LSB")[1]))
cfg["emergency_until"] = 0; dial[0] = 8.115e6; e.js8.sent.clear()
e.js8_send("HC20 test", 10.0)
cfg["emergency_until"] = -1
e.cmd_js8_resend(11.0)
chk("Yes to EMERGENCY: refused command goes at once", e.js8.sent == ["HC20 test"])
e.js8.sent.clear(); e.cmd_js8_resend(12.0)
chk("not sent twice", e.js8.sent == [])
cfg["emergency_until"] = 0; e.js8_send("HC20 old", 0.0); cfg["emergency_until"] = -1; e.cmd_js8_resend(500.0)
chk("stale refusal (>2 min) not sent", e.js8.sent == [])

# 1.9.16: net-wide JS8 commands are always addressed (JS8Call adds the callsign only then)
e3 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
chk("blank group = @ALLCALL", e3.js8_net("HC20") == "@ALLCALL HC20")
e4 = H.Engine(dict(call="W7QQQ", js8_group="mynet"), lambda a, **k: None)
chk("own group used", e4.js8_net("HFC?") == "@MYNET HFC?")
e3.js8 = FakeJ(); e3.policy = lambda now, span=None: ("ok", "")
e3.cmd_callout(0.0); e3.cmd_hfl(0.0)
chk("Call Out and HFC? go out addressed, never bare", e3.js8.sent and all(s.startswith("@") for s in e3.js8.sent))
ev5 = []
e5 = H.Engine(dict(call="W7BBB"), lambda a, **k: ev5.append((a, k)))
e5._js8_msg(dict(frm="W7QQQ", text="W7QQQ: @ALLCALL HC20", snr=-5), 10.0)
chk("a receiving HF Courier station understands the addressed Call Out", "W7QQQ" in getattr(e5, "js8_hfl", {}))
print("ALL OK" if ok else "SOME FAILED")
