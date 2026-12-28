# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.12: JS8Call commands outside band privileges wait for the operator. 2.0.8: Send anyway sends them at once,
and stays quiet until the frequency changes; EMERGENCY has nothing to do with it."""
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
chk("EMERGENCY only means first in line: the reminder still shows", e.js8_send("HFC?", 0.0) is False)
cfg["send_ok"] = 8.115e6
chk("Send anyway: goes", e.js8_send("HFC?", 0.0) is True)
chk("band reason counts as band", H.tx_block_is_band(H.tx_check(dict(license_class="General"), 8.115e6, "USB")[1]))
chk("LSB mode is not a band reason", not H.tx_block_is_band(H.tx_check(dict(license_class="General"), 7.078e6, "LSB")[1]))
cfg["emergency_until"] = 0; cfg.pop("send_ok"); dial[0] = 8.115e6; e.js8.sent.clear()
e.js8_send("HC20 test", 10.0)
cfg["send_ok"] = 8.115e6
e.cmd_js8_resend(11.0)
chk("Send anyway: held command goes at once", e.js8.sent == ["HC20 test"])
e.js8.sent.clear(); e.cmd_js8_resend(12.0)
chk("not sent twice", e.js8.sent == [])
cfg.pop("send_ok"); e.js8_send("HC20 old", 0.0); cfg["send_ok"] = 8.115e6; e.cmd_js8_resend(500.0)
chk("stale refusal (>2 min) not sent", e.js8.sent == [])

# 2.0.9: one JS8 group for everyone (@HFC), no group settings; our own modem first, then JS8
e3 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
chk("net-wide commands go to @HFC", e3.js8_net("HC20") == "@HFC HC20" and e3.js8_net("HFC?") == "@HFC HFC?")
e3 = H.Engine(dict(call="W7QQQ", js8_group="@TESTNET"), lambda a, **k: None)
chk("an old group setting changes nothing", e3.js8_net("HFC?") == "@HFC HFC?")
def heard(text, **cfg):
    e = H.Engine(dict(call="W7BBB", network=True, **cfg), lambda a, **k: None)
    e.js8 = FakeJ()
    e._js8_msg(dict(frm="W7QQQ", text="W7QQQ: " + text, snr=-5), 10.0)
    return e
chk("Call Out to @HFC understood", "W7QQQ" in getattr(heard("@HFC HC20"), "js8_hfl", {}))
chk("HFC? to @HFC answered", bool(heard("@HFC HFC?").js8_out))
chk("HFC? from an older version to its own group answered", bool(heard("@TESTNET HFC?").js8_out))
chk("@ALLCALL still ignored", not heard("@ALLCALL HFC?").js8_out and "W7QQQ" not in getattr(heard("@ALLCALL HC20"), "js8_hfl", {}))
e6 = heard("W7BBB HFC W7XYZ +05 1830")
chk("answers addressed to us still heard", "W7QQQ" in getattr(e6, "js8_hfl", {}))
eo = heard("@HFC HFC?", js8_enabled=False)
chk("JS8 sending off: heard anyway, and answered on our own modem", not eo.js8_out and len(eo.nb_txq) == 1 and "W7QQQ" in eo.js8_hfl)
el = H.Engine(dict(call="W7BBB", network=True), lambda a, **k: None); el.js8 = FakeJ(); el.logged_by["W7QQQ"] = 0.0
el._js8_msg(dict(frm="W7QQQ", text="W7QQQ: @HFC HFC?", snr=-5), 30.0)
chk("already logged on our own modem: no second answer", not el.js8_out and not el.nb_txq)

# 2.0.4: Network OFF station hears HFC? through JS8Call -> asks, checks in marked NET:OFF only on Yes
class FakeJ2(FakeJ):
    ptt = False
    tx_starts = tx_ends = 0
    def __init__(s):
        FakeJ.__init__(s); s.inbox = H.deque(); s.spots = H.deque()
ev9 = []
e9 = H.Engine(dict(call="W7BBB"), lambda a, **k: ev9.append((a, k)))
e9.js8 = FakeJ2(); e9.policy = lambda now, span=None: ("ok", "")
e9.cfg["network"] = False
e9._js8_msg(dict(frm="W7QQQ", text="W7QQQ: @HFC HFC?", snr=-3), 100.0)
e9._js8_tick(100.5)
chk("Network OFF: nothing sent before the operator answers", not e9.js8.sent)
chk("Network OFF: asks 'Check in?'", "js8ci:W7QQQ" in e9.asks)
e9.cmd_answer("js8ci:W7QQQ", True, 101.0)
e9._js8_tick(110.0)
chk("Network OFF, Yes: checks in marked NET:OFF, no heard list", e9.js8.sent == ["W7QQQ HFC NET:OFF"])
e10 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
e10._js8_msg(dict(frm="W7BBB", text="W7BBB: W7QQQ HFC NET:OFF", snr=-3), 120.0)
chk("the asking station sees it as Network OFF", "W7BBB" in getattr(e10, "net_off", {}))
e11 = H.Engine(dict(call="W7BBB"), lambda a, **k: None)
e11.js8 = FakeJ2(); e11.cfg["network"] = False
e11._js8_msg(dict(frm="W7QQQ", text="W7QQQ: @HFC HFC?", snr=-3), 100.0)
e11._asks_tick(200.0)
e11._js8_tick(200.0)
chk("Network OFF, no answer: the question closes and nothing is sent", not e11.js8.sent and not e11.asks)

# 2.0.4: Find through JS8Call waits from when JS8Call actually transmits, not from when it was queued
e12 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
j = e12.js8 = FakeJ2(); e12.policy = lambda now, span=None: ("ok", "")
e12.cmd_find("W7XYZ", 0.0)
chk("Find: our own modem first", not j.sent and any(q[0] == H.T_FIND for q in e12.ctrlq))
e12._net_tick(H.FIND_FIRST_S + 1)                          # nobody answered
chk("Find sent through JS8Call", any("HC30 W7XYZ" in s for s in j.sent))
e12._net_tick(H.FIND_FIRST_S + 44.0)
chk("still waiting at 44 s while JS8Call hasn't sent it yet", "W7XYZ" in e12.find_pending)
j.tx_starts += 1; j.ptt = True; e12._net_tick(80.0)        # JS8Call keys up 40 s later (its slot, the Arbiter)
j.tx_ends += 1; j.ptt = False; e12._net_tick(93.0)         # ...and finishes at 93 s
e12._net_tick(135.0)
chk("still waiting 42 s after it aired", "W7XYZ" in e12.find_pending)
e12._js8_msg(dict(frm="W7XYZ", text="W7XYZ: W7QQQ HC31 W7XYZ", snr=-6), 135.0)
chk("a late answer (42 s after it aired) still counts", e12.find_pending.get("W7XYZ", {}).get("answers"))
e13 = H.Engine(dict(call="W7QQQ"), lambda a, **k: None)
e13.js8 = FakeJ2(); e13.policy = lambda now, span=None: ("ok", "")
e13.cmd_find("W7XYZ", 0.0)
e13._net_tick(H.FIND_FIRST_S + 1); e13._net_tick(H.FIND_FIRST_S + H.JS8_AIR_MAX_S + H.FIND_WAIT_S + 3)
chk("if JS8Call never reports keying up, the search still ends", "W7XYZ" not in e13.find_pending)

print("ALL OK" if ok else "SOME FAILED")
