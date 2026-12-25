#!/usr/bin/env python3
# HF Courier - test_testlog.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.3 on-air test log: off by default, one line per event, no message or file contents,
nothing during EMERGENCY, and it goes into the problem report."""
import os, sys, tempfile, time, zipfile, glob
tmp = tempfile.mkdtemp()
os.environ["HOME"] = os.environ["USERPROFILE"] = tmp
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H

ok = True
def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("%s %s %s" % ("OK  " if cond else "FAIL", name, extra))

H.save_cfg(dict(call="W7QQQ", ptt_ok=True, home_dir=os.path.join(tmp, "HFCourier")))
app = H.App()
app.root.withdraw()
app.cfg["home_dir"] = os.path.join(tmp, "HFCourier")
logs = os.path.join(H.app_home(app.cfg), "logs")

def feed(evs):
    for ev, kw in evs:
        app.ui_q.put((ev, kw))
    app._poll()

SECRET = "MEET AT THE FIREHALL 1900"
link = [("connected", dict(peer="W7BBB")),
        ("tx_frame", dict(type="DATA", lvl=3, plen=180, seq=1, peer="W7BBB")),
        ("heard", dict(type="ACK", lvl=3, snr=-2.5, foff=1.2, ok=True, sid=7, peer="W7BBB", ch=2)),
        ("heard", dict(type="DATA", lvl=3, snr=-6.0, foff=0.8, ok=False, sid=7, peer="W7BBB", ch=2)),
        ("tx_frame", dict(type="POLL", lvl=1, plen=0, seq=0, peer="W7BBB")),
        ("file", dict(src="W7BBB", name="secret_plan.txt", data=SECRET.encode(), via=[])),
        ("chat", dict(src="W7BBB", text=SECRET, via=[])),
        ("sent", dict(msg="text: " + SECRET)),
        ("disconnected", dict(peer="W7BBB", why="Disconnected from W7BBB"))]

feed(link)
chk("off by default: no test log written", not glob.glob(os.path.join(logs, "testlog-*.txt")))

app.cfg["test_log"] = True
feed(link)
fs = glob.glob(os.path.join(logs, "testlog-*.txt"))
chk("on: test log written", len(fs) == 1, fs)
txt = open(fs[0], encoding="utf-8").read() if fs else ""
lines = [l for l in txt.splitlines() if not l.startswith("#")]
ev = [l.split("\t")[4] for l in lines]
chk("one line per event", ev == ["LINK-UP", "TX", "RX", "RX", "TX", "FILE-IN", "DELIVERED", "LINK-DOWN"], ev)
chk("RX line has level, SNR, offset, who", any("lvl=HF3" in l and "snr=-2.5" in l and "frm=W7BBB" in l for l in lines))
chk("failed decodes are marked", any("ok=FAILED" in l for l in lines))
down = [l for l in lines if "\tLINK-DOWN\t" in l]
chk("link summary", down and all(k in down[0] for k in ("frames_tx=2", "frames_rx=2", "rx_failed=1",
                                                        "are_you_there=1", "levels=HF3", "snr_min=-6.0")), down)
chk("no message or file contents", SECRET not in txt and "secret_plan" not in txt and "FIREHALL" not in txt)
chk("UTC times", lines and lines[0][:4].isdigit() and len(lines[0].split("\t")[0]) == 19)

n = len(lines)
app.cfg["emergency_until"] = time.time() + 600
real = H.emergency_active
H.emergency_active = lambda cfg: True
feed(link)
H.emergency_active = real
after = [l for l in open(fs[0], encoding="utf-8").read().splitlines() if not l.startswith("#")]
chk("nothing written during EMERGENCY", len(after) == n, len(after) - n)

rp = os.path.join(tmp, "report.zip")
app._write_report(rp, "test")
names = zipfile.ZipFile(rp).namelist()
chk("test log goes into the problem report", any(os.path.basename(fs[0]) in x for x in names), names)
app._op_tick = 0
app._poll()
chk("status bar shows TEST LOG while on", app.tlog_l.cget("text") == "TEST LOG")
app.cfg["test_log"] = False
app._op_tick = 0
app._poll()
chk("tag gone when off", app.tlog_l.cget("text") == "")
app.root.destroy()
print("ALL OK" if ok else "SOME FAILED")
