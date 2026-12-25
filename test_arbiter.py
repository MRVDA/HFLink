# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.1: taking turns with the Arbiter. Off by default; with it on, a key-up waits for grant(id)
while the Arbiter keeps polling; Send now, EMERGENCY, ARQ frames and a dead Arbiter never leave
HF Courier stuck silent; the OFDM levels keep their peaks at the Tune tone's peak."""
import os, sys, time, queue, socket, xmlrpc.client
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import numpy as np
import hfcourier as H

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

logs = []
# off by default: nothing listens
cfg0 = dict(H.DEFAULTS, call="W7QQQ", audio_mode="card")
a0 = H.ArbiterLink(cfg0, logs.append); a0.start()
chk("off by default: no Arbiter port opened", a0.srv is None and not a0.active(time.monotonic()))

port = free_port()
cfg = dict(H.DEFAULTS, call="W7QQQ", audio_mode="card", arbiter_on=True, arbiter_port=port)
eng = H.Engine(dict(cfg), lambda *a, **k: None)
d = H.AudioDriver(eng, cfg, queue.Queue(), queue.Queue())
d.arb.start()
arb = d.arb
cli = xmlrpc.client.ServerProxy("http://127.0.0.1:%d/RPC2" % port)
chk("not connected yet: transmit as usual", not arb.active(time.monotonic()))
st = cli.ask_state(3000)
chk("ask_state answers state/waiting/granted/who", st["state"] == "RX" and st["waiting"] == 0 and "HF Courier W7QQQ" in st["who"], st)
now = time.monotonic()
chk("after a poll the lease is live", arb.active(now))

# an operator-started key-up waits for the grant (no time limit, Send now shown after 1 s)
d._held_kind = "frame"            # engine idle -> something the operator started
arb.hold(now)
chk("waiting id reported", cli.ask_state(3000)["waiting"] > 0)
chk("no yes yet: waits", d._arb_go(time.monotonic()) is False)
wid = cli.ask_state(3000)["waiting"]
chk("grant of a wrong id refused", cli.grant(wid + 99) is False)
chk("grant of the waiting id accepted", cli.grant(wid) is True)
chk("granted: goes", d._arb_go(time.monotonic()) is True)
chk("nothing waiting afterwards", cli.ask_state(3000)["waiting"] == 0)

# Send now
arb.hold(time.monotonic())
d.arb_send_now()
chk("Send now: goes without a grant", d._arb_go(time.monotonic()) is True)

# ARQ frame during a link: short wait
eng.state = "connected"
arb.hold(time.monotonic() - H.ARB_ARQ_WAIT - 0.1)
cli.ask_state(3000)
chk("ARQ frame: goes after the short wait to keep the link", d._arb_go(time.monotonic()) is True)
eng.state = "idle"

# EMERGENCY: asks, but goes after 1-2 s
cfg["emergency_until"] = -1
arb.hold(time.monotonic() - H.ARB_EMERG_WAIT - 0.1)
cli.ask_state(3000)
chk("EMERGENCY: goes after %.1f s with no grant" % H.ARB_EMERG_WAIT, d._arb_go(time.monotonic()) is True)
cfg["emergency_until"] = 0

# the Arbiter dies: lease runs out, never stuck silent
cli.ask_state(300)
arb.hold(time.monotonic())
chk("Arbiter still alive: waits", d._arb_go(time.monotonic()) is False)
time.sleep(0.45)
chk("Arbiter stopped polling: lease ran out, transmits", d._arb_go(time.monotonic()) is True)
chk("and is no longer asked", not arb.active(time.monotonic()))

# TX state follows PTT
arb.set_tx(True); chk("state TX while keyed", cli.ask_state(3000)["state"] == "TX")
arb.set_tx(False); chk("state RX after", cli.ask_state(3000)["state"] == "RX")
arb.close()

# JS8Call sends never come through the Arbiter gate
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "hfcourier.py"), encoding="utf-8").read()
js8_part = src[src.index("    def js8_send(self"):][:3000]
chk("JS8Call sends don't ask the Arbiter (JS8Call asks for them itself)", "arb" not in js8_part)

# OFDM peaks no higher than the Tune tone, and light enough that a clean link still climbs to HF8
tone_peak = H.AMP_FSK
for bps, rate in ((2, "1/2"), (4, "3/4"), (6, "3/4")):
    x = H.o2_mod(bytes(range(200)) * 2, bps, rate)
    papr = 10 * np.log10(np.max(x ** 2) / np.mean(x ** 2))
    chk("OFDM %d bits/carrier: peak %.2f <= tone %.2f, peaks %.1f dB over average" % (bps, np.max(abs(x)), tone_peak, papr),
        np.max(abs(x)) <= tone_peak + 1e-6 and papr < 11.0)
    res, est = H.o2_demod(x, 0, 400, bps, rate, 0.0)
    chk("OFDM %d bits/carrier: clean signal reads as %.0f dB (enough to climb to HF8)" % (bps, est), est > 28)
    S = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / H.FS)
    out = S[(f < H.CENTER - 400) | (f > H.CENTER + 430)].sum() / S.sum()
    chk("OFDM %d bits/carrier: no splatter outside the channel" % bps, out < 1e-6, "%.1e" % out)
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
