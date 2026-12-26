#!/usr/bin/env python3
# HF Courier - test_lan.py
# Copyright (C) 2026 MRVDA and contributors
# This program is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version. This program is distributed in the hope that it
# will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.
"""2.0.5: LAN test mode over Wi-Fi. Packets can be lost, arrive late or in bunches, or arrive twice
(a PC on cable and Wi-Fi). None of that may shift or double the audio, or frames can't be decoded.
This checks the packet handling directly; it doesn't need the network."""
import os, sys, time, queue, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["HOME"] = tempfile.mkdtemp()
import numpy as np
import hfcourier as H

ok = True
def chk(name, cond, extra=""):
    global ok
    ok &= bool(cond)
    print("%s %s %s" % ("OK  " if cond else "FAIL", name, extra))

def drv(**kw):
    cfg = dict(H.DEFAULTS, call="W7AAA", audio_mode="lan", net_snr="off", js8_enabled=False, **kw)
    e = H.Engine(cfg, lambda ev, **k: None)
    d = H.NetAudioDriver(e, cfg, queue.Queue(), queue.Queue())
    d.log = lambda t: None
    return d

K = b"\x01\x02\x03\x04"
pk = lambda i: np.full(H.LAN_PKT, (i % 50 + 1) / 100.0, np.float32)   # each packet has its own level

# 1. a copy of every packet (cable + Wi-Fi): kept once
d = drv()
for i in range(10):
    d._take(K, i, pk(i)); d._take(K, i, pk(i))
chk("copies ignored", len(d.bufs[K]) == 10 * H.LAN_PKT and d._dups == 10, "(%d samples)" % len(d.bufs[K]))

# 2. lost packets: same length of silence, so everything after stays in time
d = drv()
for i in [0, 1, 2, 5, 6]:
    d._take(K, i, pk(i))
b = np.array(d.bufs[K])
chk("lost packets filled", len(b) == 7 * H.LAN_PKT and d._lost == 2)
chk("audio after the gap in place", abs(b[5 * H.LAN_PKT] - pk(5)[0]) < 1e-6 and b[3 * H.LAN_PKT] == 0.0)

# 3. a late packet that was already filled in is not added again
d._take(K, 3, pk(3))
chk("late packet not added", len(d.bufs[K]) == 7 * H.LAN_PKT)

# 4. a new sender id (other PC restarted) starts fresh
d._take(b"\x09\x09\x09\x09", 0, pk(0))
chk("new sender accepted", len(d.bufs[b"\x09\x09\x09\x09"]) == H.LAN_PKT)

# 5. start of a transmission waits LAN_JB_S, then plays without gaps
d = drv()
n = H.FS // 10
d._take(K, 0, pk(0))
y0 = d._mix(n)
chk("waits at first", float(np.abs(y0).max()) == 0.0)
for i in range(1, 8):
    d._take(K, i, pk(i))
y1 = d._mix(n)
chk("plays once enough is here", abs(y1[0] - pk(0)[0]) < 1e-6)
d.t_first[K] = time.monotonic() - 1.0
d2 = drv(); d2._take(K, 0, pk(0)); d2.t_first[K] = time.monotonic() - 1.0
chk("plays after waiting even if short", abs(d2._mix(n)[0] - pk(0)[0]) < 1e-6)

# 6. far behind: reads faster instead of throwing audio away
d = drv()
for i in range(40):                            # 2 s waiting
    d._take(K, i, pk(i))
d.playing.add(K)
y = d._mix(n)
chk("catches up by reading faster", len(y) == 3 * n and not getattr(d, "_dropped", 0))

# 7. packets are small enough never to be split by the network
chk("packet size", 12 + 2 * H.LAN_PKT <= 1400, "(%d bytes)" % (12 + 2 * H.LAN_PKT))

# 8. where audio goes: typed addresses win; otherwise straight to PCs heard; else broadcast
d = drv()
chk("broadcast when nobody heard", d._audio_dests() == [("255.255.255.255", d.port)])
d.heard_at[("192.168.1.20", 47011)] = time.monotonic()
d.heard_at[("192.168.1.30", 47011)] = time.monotonic() - 60
chk("straight to the PC heard", d._audio_dests() == [("192.168.1.20", 47011)])
d.anon_at = time.monotonic()                   # a Virtual Net is sending: it must hear everyone
chk("broadcast while a Virtual Net is on", d._audio_dests() == [("255.255.255.255", d.port)])
d = drv(net_peers="10.0.0.5")
d.heard_at[("192.168.1.20", 47011)] = time.monotonic()
chk("typed address wins", d._audio_dests() == [("10.0.0.5", d.port)])

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
