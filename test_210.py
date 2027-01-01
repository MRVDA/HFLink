# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.10: JS8Call hanging up on us, log floods, another program on the radio, renumbered ports and sound cards,
and (with a display) the waterfall and window timers."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
os.environ["HOME"] = tempfile.mkdtemp()
import hfcourier as H

ok = True
def chk(name, c, extra=""):
    global ok
    ok &= bool(c)
    print(("OK   " if c else "FAIL ") + name + ((" | " + str(extra)) if extra != "" else ""), flush=True)

# ---- 1. JS8Call accepts the connection and hangs up at once (it has all the connections it allows)
class Server:
    def __init__(s, keep=False):
        s.keep, s.n, s.open = keep, 0, []
        s.sk = socket.socket(); s.sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.sk.bind(("127.0.0.1", 0)); s.sk.listen(20); s.port = s.sk.getsockname()[1]
        threading.Thread(target=s.run, daemon=True).start()
    def run(s):
        while True:
            c, _ = s.sk.accept(); s.n += 1
            if s.keep: s.open.append(c)
            else: c.close()
W, ST = H.JS8Link.WAITS, H.JS8Link.STAY_S
H.JS8Link.WAITS, H.JS8Link.STAY_S = tuple(w / 10 for w in W), 2.0        # ten times faster
srv, logs = Server(), []
j = H.JS8Link(dict(call="W7AAA", js8_port=srv.port), logs.append)
c0 = time.process_time(); time.sleep(8.0); cpu = time.process_time() - c0
chk("JS8Call hanging up: a few tries, not thousands", 3 <= srv.n <= 6, "%d connections" % srv.n)
chk("   next to no CPU", cpu < 0.5, "%.2f s" % cpu)
chk("   a few log lines, and it says what to do", len(logs) <= 4 and any("TCP Max Connections" in t for t in logs), len(logs))
chk("   it isn't used for sending meanwhile", not j.connected and j.refusing)
srv.keep = True
time.sleep(6.5)
chk("JS8Call lets us in again: connected, said once", j.connected and not j.refusing and sum("JS8Call connected" in t for t in logs) == 2,
    [t[:40] for t in logs])
for c in srv.open: c.close()
srv.keep, n = False, srv.n
time.sleep(1.0)
chk("dropped after a good connection: waits before it comes back", srv.n == n and not j.connected)
j._closing = True
chk("real waits are 5, 10, then 30 s", W == (5, 10, 30) and ST == 20.0)
H.JS8Link.WAITS, H.JS8Link.STAY_S = W, ST

# ---- 2. another program has the radio keyed through flrig
class Rig:
    def __init__(s): s.ptt, s.calls, s.fail = 0, [], False
    def get_ptt(s): return s.ptt
    def set_ptt(s, v):
        if s.fail: raise OSError("busy")
        s.calls.append(v); s.ptt = v
    def get_vfo(s): return "7115000"
    def get_mode(s): return "DATA-U"
def ptt(ver="2.0.10"):
    p = H.PTT(dict(ptt="VOX"), lambda t: None); rig = Rig()
    p.flrig = types.SimpleNamespace(rig=rig, main=types.SimpleNamespace(get_version=lambda: ver)); return p, rig
p, r = ptt()
chk("radio receiving: clear", not p.other_tx())
r.ptt = 1
chk("another program keys it: seen", p.other_tx())
p.set(False); p.close()
chk("   and HF Courier never unkeys it", r.calls == [] and r.ptt == 1)
p, r = ptt(); p.other_tx(); p.set(True)
chk("our own transmission isn't taken for another program's", not p.other_tx() and p.keyed)
p.set(False); r.ptt = 1
chk("   nor is flrig being slow to notice its end", not p.other_tx())
r.ptt = 0; p.other_tx(); r.ptt = 1
chk("   after that, another program is seen again", p.other_tx())
p, r = ptt(); r.ptt = 1
chk("a setup that always says keyed never blocks us", not p.other_tx())
H.flrig_probe, old = (lambda *a, **k: (None, None)), H.flrig_probe
H._flrig_proxy, oldp = (lambda *a, **k: p.flrig), H._flrig_proxy
p, r = ptt(); p.set(True); r.fail = True; p.set(False)
chk("unkeying failed: closing tries again", p.keyed)
r.fail = False; p.close(); chk("   and unkeys", r.ptt == 0)
H.flrig_probe, H._flrig_proxy = old, oldp
chk("old flrig noted, new one not", H.old_flrig(ptt("2.0.05")[0].flrig) == "2.0.05" and H.old_flrig(ptt("1.4.8")[0].flrig)
    and not H.old_flrig(ptt("2.0.10")[0].flrig) and not H.old_flrig(ptt("2.1")[0].flrig) and not H.old_flrig(types.SimpleNamespace()))

import queue
def driver():
    cfg = dict(call="W7AAA", network=True, tx_level=0.5, txdelay=0.0, tail=0.0)
    ev = []; e = H.Engine(cfg, lambda a, **k: ev.append((a, k)))
    d = H.AudioDriver(e, cfg, queue.Queue(), queue.Queue()); d.ptt, rig = ptt()
    d.ptt.other_tx(); d.sent = []
    d.out_empty.wait = lambda timeout=None: d.sent.append(rig.calls[-1:])
    return d, e, rig, ev
import numpy as np
x = np.zeros(800, np.float32)
d, e, rig, ev = driver(); rig.ptt = 1; e.tx_busy = True
d._transmit(x)
chk("our turn while another program transmits: held, radio not touched", d._rig_x is not None and rig.calls == [])
d._rig_look = 0; chk("   still held while it goes on", not d._rig_hold(time.monotonic()))
rig.ptt = 0; d._rig_look = 0
chk("   goes when it's done", d._rig_hold(time.monotonic()))
d._transmit(d._rig_x, asked=True); chk("   and keys once", rig.calls == [1, 0])
d, e, rig, ev = driver(); rig.ptt = 1; d._transmit(x); d.arb_send_now()
chk("Send now: doesn't wait", d._rig_hold(time.monotonic()))
d, e, rig, ev = driver(); rig.ptt = 1; d._transmit(x); d._rig_t -= H.RIG_HOLD_MAX + 1; d._rig_look = 0; e.tx_busy = True
chk("keyed for minutes: skipped, never sent on top", not d._rig_hold(time.monotonic()) and d._rig_x is None and not e.tx_busy and rig.calls == [])
d, e, rig, ev = driver(); rig.ptt = 1; e.cfg["emergency_until"] = time.time() + 99; d._transmit(x)
chk("EMERGENCY doesn't wait", rig.calls[:1] == [1])
e.cfg["emergency_until"] = 0
d, e, rig, ev = driver(); rig.ptt = 1; d._read_freq(); t = time.monotonic(); e.now_feed = t
e.cmd_op_press(); e.cmd_callout(t); e._busy_wait(t); e._busy_wait(t + 1.1)
chk("pressing a button then: asks right away and says why", any(a == "busy_wait" and "another program" in k["why"] for a, k in ev), ev[-1:])
e.cmd_force_tx(0); chk("   Transmit anyway: goes", not e._busy_wait(t + 1.2) and e.force_rig)
d._transmit(x); chk("   over the other program too", rig.calls[:1] == [1])

# ---- 3. Linux: renumbered serial port and sound card
plat = sys.platform; sys.platform = "linux"
d_ = tempfile.mkdtemp(); byid = os.path.join(d_, "by-id"); os.mkdir(byid); H.SERIAL_BY_ID = byid
u0, u1 = os.path.join(d_, "ttyUSB0"), os.path.join(d_, "ttyUSB1"); dig = os.path.join(byid, "usb-Interface_ABC-port0")
open(u1, "w").close(); os.symlink(u1, dig)
cfg, said = dict(port=u1), []
chk("serial port remembered by its lasting name", H.ptt_port(cfg, said.append) == u1 and cfg["port_id"] == dig and not said)
os.remove(dig); open(u0, "w").close(); os.symlink(u0, dig)
chk("   renumbered: found again, said once", H.ptt_port(cfg, said.append) == u0 and len(said) == 1 and H.ptt_port(cfg, said.append) == u0
    and len(said) == 1 and cfg["port"] == u0)
cfg["port"] = u1
chk("   a port chosen by hand is respected", H.ptt_port(cfg, said.append) == u1 and cfg["port_id"] == "")
chk("Windows COM ports untouched", H.ptt_port(dict(port="COM5"), said.append) == "COM5")
def sound(names):
    m = types.ModuleType("sounddevice")
    m.query_devices = lambda *a: [dict(name=n, hostapi=0, max_input_channels=1, max_output_channels=2) for n in names]
    m.query_hostapis = lambda: [dict(name="ALSA", default_input_device=0, default_output_device=0)]
    m.check_input_settings = m.check_output_settings = lambda **k: None
    sys.modules["sounddevice"] = m
realsd = sys.modules.get("sounddevice")
sound(["HDA Intel: ALC (hw:0,0)", "USB Audio Device: - (hw:2,0)", "USB Audio Device: - (hw:2,1)"])
chk("sound card with a new number: found again", H.resolve_device("USB Audio Device: - (hw:1,0)", "out") == (1, None))
chk("   another card isn't taken for it", H.resolve_device("Other Card: - (hw:1,0)", "out") is None)
sound(["USB Audio Device: - (hw:1,0)", "USB Audio Device: - (hw:2,0)"])
chk("   the exact name still wins", H.resolve_device("USB Audio Device: - (hw:2,0)", "out") == (1, None))
if realsd is not None: sys.modules["sounddevice"] = realsd
else: sys.modules.pop("sounddevice")
sys.platform = plat

# ---- 4. the window (needs a display)
if sys.platform == "win32" or sys.platform == "darwin" or os.environ.get("DISPLAY"):
    json.dump(dict(call="W7QQQ", audio_mode="lan", net_snr="10", auto_setup_done=True, network=True, upd_auto=False),
              open(H.CFG_PATH, "w"))
    G = [c for c in vars(H).values() if isinstance(c, type) and hasattr(c, "_draw_roster")][0]
    G._ask = lambda *a, **k: None
    sys.argv = ["x"]; g = G(); root = g.root
    def pump(s):
        t = time.time()
        while time.time() - t < s: root.update(); time.sleep(.01)
    pump(4)
    it = g.wf_c.find_withtag("wf_img"); n = len(g.wf_c.find_all()); pics = len(root.tk.call("image", "names"))
    for _ in range(50): g._draw_wf()
    chk("waterfall: the picture stays, only its image is swapped", it and g.wf_c.find_withtag("wf_img") == it)
    chk("   nothing piles up", len(g.wf_c.find_all()) == n and len(root.tk.call("image", "names")) <= pics + 1)
    g.toggle_lp(); lp = g.cfg["low_power"]; g.toggle_lp()
    chk("Low power: a second click right away is ignored", lp and g.cfg["low_power"])
    chk("   waterfall off shows its note", len(g.wf_c.find_all()) == 1)
    pump(1.2); g.toggle_lp(); pump(1.5)
    chk("   a later click turns it off again, and the waterfall is back", not g.cfg["low_power"] and g.wf_c.find_withtag("wf_img"))
    timers = lambda: len(root.tk.splitlist(root.tk.call("after", "info")))
    pump(1); t0 = timers()
    for _ in range(4): g._rebuild_ctk(); pump(.6)
    pump(1); chk("theme changes leave no extra timers", timers() <= t0 + 1, (t0, timers()))
    chk("   and the waterfall still runs", g.wf_c.find_withtag("wf_img"))
    f = os.path.join(H.app_home(g.cfg), "logs", time.strftime("%Y-%m-%d") + ".txt")
    a0 = os.path.getsize(f); t = time.time()
    for i in range(60000): g.ui_q.put(("log", dict(text="JS8Call %s" % ("connected" if i % 2 else "disconnected"))))
    worst = 0
    while g.ui_q.qsize() > 5 and time.time() - t < 60:
        b = time.time(); root.update(); worst = max(worst, time.time() - b); time.sleep(.005)
    g._poll_once()
    shown = g.log_t.get("1.0", "end").count("JS8Call ")
    chk("60,000 repeated lines: the window never stops for even half a second", worst < 0.5, "%.2f s worst, done in %.0f s" % (worst, time.time() - t))
    chk("   about 20 of each shown", shown <= 45, shown)
    chk("   and next to nothing in the file", os.path.getsize(f) - a0 < 20000, os.path.getsize(f) - a0)
    g._lf["t"] -= 61; g._poll_once()
    chk("   then one line that says how many", "times in the last minute) JS8Call" in g.log_t.get("1.0", "end"))
    g._lf = dict(t=time.monotonic(), n=0, same={}, skip={})
    bad = g.NOFILE_PREFIX if isinstance(g.NOFILE_PREFIX, str) else g.NOFILE_PREFIX[0]
    for _ in range(40): g.log(bad + " x")
    g._lf["t"] -= 61; g._poll_once()
    chk("   refused transmissions never reach the file, repeated or not", bad not in open(f, encoding="utf-8").read())
    for i in range(900): g.log("line %d" % i) if i % 300 else g._lf.update(t=time.monotonic(), n=0, same={}, skip={})
    chk("Log box stays short", int(g.log_t.index("end").split(".")[0]) <= g.LOG_KEEP + 2)
    H.LOG_FILE_MAX = 1000
    g._file_log("LOG", "over the limit"); g._file_log("LOG", "fresh")
    chk("a full day's log file starts over and keeps the part before", os.path.getsize(f) < 1000 and os.path.exists(f[:-4] + "-earlier.txt"))
    o = g._link_look; g.ui_q.put(("drive", dict())); g.ui_q.put(("log", dict(text="after the bad event"))); pump(1.0)
    chk("an error in one event doesn't stop the window", "after the bad event" in g.log_t.get("1.0", "end") and "INTERNAL ERROR" in g.log_t.get("1.0", "end"))
else:
    print("(no display: window checks skipped)")
print("ALL OK" if ok else "SOME FAILED")
sys.stdout.flush()
os._exit(0 if ok else 1)
