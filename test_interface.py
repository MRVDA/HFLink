# HFLink - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFLink)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""1.9.14 interface: frequency formats and table, JS8 heard list, HFL/JS8 readings, send estimate."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hflink as H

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
check("HFLink reading marked HFL", e.heard_src.get("W7ABC") == "HFL" and e.marks["W7ABC"][0] == "HFL")
e._hear("W7ABC", +9.0, now + 10, src="JS8")
check("fresh HFL reading not replaced by JS8", e.heard["W7ABC"][1] == -3.0)
e._hear("N7CCC", -6.0, now, src="JS8")
check("JS8 reading kept when there is no HFL one", e.heard_src.get("N7CCC") == "JS8")
check("station event carries the source", any(a == "station" and k.get("src") == "JS8" for a, k in ev))
e._js8_heard_note("W7KKK", -12, 1850, now)
e._js8_heard_note("W7XYZ", +2, 1900, now)
rows = e.js8_heard_rows(now)
check("JS8 heard list, strongest first", [r[0] for r in rows] == ["W7XYZ", "W7KKK"], rows)
check("JS8-only stations stay out of Stations heard", "W7KKK" not in e.heard and "W7XYZ" not in e.heard)
check("HFLink-only station recognized", e.hflink_only("W7ABC", now) and not e.hflink_only("W7KKK", now))
e._js8_cmd("N7CCC", "", "HL20", [], -6.0, now)
check("'using HFLink' list = HFLink commands heard through JS8", [r[0] for r in e.js8_heard_rows(now, hfl_only=True)] == ["N7CCC"])
est = e.estimate_send("W7ABC", 2000, now)
check("estimate for a heard station", est is not None and est["hops"] == 1 and est["total"] >= est["air"] > 0, est)
check("no estimate for an unknown station", e.estimate_send("W1AW", 2000, now) is None)
big = e.estimate_send("W7ABC", 5000, now)
check("bigger file: more sessions and cooldowns, total includes them",
      big["sessions"] >= est["sessions"] and abs(big["total"] - big["air"] - big["cooldowns"] * e.lim("lim_cool_min") * 60) < 1, big)
check("new defaults: 5 min cooldown, 5 KB", H.LIM_DEFAULTS["lim_cool_min"] == 5.0 and H.LIM_DEFAULTS["lim_size_kb"] == 5.0)
print("ALL OK" if ok else "SOME FAILED")
