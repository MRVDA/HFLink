# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.14 interface: frequency formats and table, JS8 heard list, HFC/JS8 readings, send estimate."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H

ok = True


def check(name, c, extra=""):
    global ok
    ok &= bool(c)
    print(("OK   " if c else "FAIL ") + name + ("   " + str(extra) if extra else ""))


for s, want in (("7.1125", 7.1125), ("7112.5", 7.1125), ("7.112.5", 7.1125), ("7112.5 kHz", 7.1125),
                ("14.105 MHz", 14.105), ("3585", 3.585), ("14.105.25", 14.10525), ("abc", None), ("", None),
                ("146.52", None)):
    check("frequency %r -> %s" % (s, want), H.parse_freq_mhz(s) == want, H.parse_freq_mhz(s))
check("old comma list still read", H.freq_table(dict(freqs="7.1125 40m home, 14.105")) ==
      [(7.1125, "40m home"), (14.105, "")])
check("table read, bad rows skipped", H.freq_table(dict(freq_table=[["7.112.5", "40m"], ["x", "bad"], ["3585", ""]])) ==
      [(7.1125, "40m"), (3.585, "")])
check("display text", H.fmt_mhz(7.1125) == "7.1125" and H.fmt_mhz(14.0) == "14.0")

ev = []
e = H.Engine(dict(call="W7QQQ"), lambda a, **k: ev.append((a, k)))
now = 1000.0
e._hear("W7ABC", -3.0, now, ch=2)
check("HF Courier reading marked HFC", e.heard_src.get("W7ABC") == "HFC" and e.marks["W7ABC"][0] == "HFC")
e._hear("W7ABC", +9.0, now + 10, src="JS8")
check("fresh HFC reading not replaced by JS8", e.heard["W7ABC"][1] == -3.0)
e._hear("N7CCC", -6.0, now, src="JS8")
check("JS8 reading kept when there is no HFC one", e.heard_src.get("N7CCC") == "JS8")
check("station event carries the source", any(a == "station" and k.get("src") == "JS8" for a, k in ev))
e._js8_heard_note("W7KKK", -12, 1850, now)
e._js8_heard_note("W7XYZ", +2, 1900, now)
rows = e.js8_heard_rows(now)
check("JS8 heard list, strongest first", [r[0] for r in rows] == ["W7XYZ", "W7KKK"], rows)
check("JS8-only stations stay out of Stations heard", "W7KKK" not in e.heard and "W7XYZ" not in e.heard)
check("HF Courier-only station recognized", e.courier_only("W7ABC", now) and not e.courier_only("W7KKK", now))
e._js8_cmd("N7CCC", "", "HC20", [], -6.0, now)
check("'using HF Courier' list = HF Courier commands heard through JS8", [r[0] for r in e.js8_heard_rows(now, hfl_only=True)] == ["N7CCC"])
est = e.estimate_send("W7ABC", 2000, now)
check("estimate for a heard station", est is not None and est["hops"] == 1 and est["total"] >= est["air"] > 0, est)
check("no estimate for an unknown station", e.estimate_send("W1AW", 2000, now) is None)
big = e.estimate_send("W7ABC", 5000, now)
check("bigger file: more sessions and cooldowns, total includes them",
      big["sessions"] >= est["sessions"] and abs(big["total"] - big["air"] - big["cooldowns"] * e.lim("lim_cool_min") * 60) < 1, big)
check("new defaults: 5 min cooldown, 5 KB", H.LIM_DEFAULTS["lim_cool_min"] == 5.0 and H.LIM_DEFAULTS["lim_size_kb"] == 5.0)

# 1.9.15: tooltips and QSY TO ?
for txt, k in (("Connect", "Connect"), ("Disconnect", "Connect"), ("Outbox (3)", "Outbox"), ("Forward 2", "Forward"),
               ("Network: ON", "Network"), ("Low power: OFF", "Low power"), ("Ch 3-4 ON", "Ch 3-4"),
               ("Get file...", "Get file"), ("QSY TO ?", "QSY TO ?"), ("Nothing here", None)):
    check("tooltip for %r" % txt, H.tip_key(txt) == k, H.tip_key(txt))
check("Get file tooltip says (theoretically)", "(theoretically)" in H.TIPS["Get file"][0])
check("no 'Meet me on' left", "Meet me on" not in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "hfcourier.py")).read())


class FakeJ:
    connected = True
    ptt = False
    def __init__(s): s.sent = []
    def send(s, t): s.sent.append(t)

ev2 = []
e2 = H.Engine(dict(call="W7QQQ"), lambda a, **k: ev2.append((a, k)))
e2.js8 = FakeJ()
e2.policy = lambda now, span=None: ("ok", "")
e2.cmd_meet_ok("W7ABC", 0.0)
check("QSY Yes: the OK goes out through JS8Call first", e2.js8.sent == ["W7ABC HC41"])
e2._qsy_watch_tick(1.0)
check("no tuning while JS8Call hasn't sent it", not any(a == "qsy_sent" for a, k in ev2))
e2.js8.ptt = True; e2._qsy_watch_tick(5.0); e2.js8.ptt = False; e2._qsy_watch_tick(8.0)
check("JS8Call sent it: tune (confirmed)", ("qsy_sent", dict(confirmed=True)) in ev2)
ev2.clear()
e2.cmd_meet_ok("W7ABC", 100.0)
e2._qsy_watch_tick(131.0)
check("no confirmation in 30 s: ask the operator (not confirmed)", ("qsy_sent", dict(confirmed=False)) in ev2)

# 1.9.17: data-mode check for the Radio panel
for m, want in (("DATA-U", True), ("USB-D", True), ("PKTUSB", True), ("DIG", True), ("USB", False), ("LSB", False), ("", False)):
    check("data mode %r" % m, H.is_data_mode(m) == want)
check("Radio has a tooltip", "Radio" in H.TIPS and H.tip_key("Radio") == "Radio")
print("ALL OK" if ok else "SOME FAILED")
