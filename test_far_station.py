# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Far-station routing test (no radio, runs faster than real time): random 24-station map,
roll call with SNR reports, then a 2 KB message to the farthest station (never over 2,000 bytes).
Usage: python test_far_station.py SEED   (try seeds 1-7; each should print DELIVERED)"""
import sys, random, queue, math, time, itertools
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H, hfcourier_virtual_net as V
seed = int(sys.argv[1]) if len(sys.argv) > 1 else 1
random.seed(seed)
uq = queue.Queue()
band = V.Band(uq)
band.rng = __import__('numpy').random.default_rng(seed)
pts = []
while len(pts) < 24:
    lat, lon = random.uniform(30, 52), random.uniform(-123, -70)
    pts.append((lat, lon))
for i, (la, lo) in enumerate(pts):
    band.add(V.Station("W%dS%s" % (i % 10, chr(65 + i)), la, lo,
                       noise_s=random.choice([2, 3, 4, 4, 5, 6]), power=random.choice([20, 50, 100, 100, 100])))
sts = list(band.stations.values())
# link graph (SNR >= -3 dB usable)
def snr(a, b):
    x, y = band.model.snr(a, b), band.model.snr(b, a)
    return None if x is None or y is None else min(x, y)
src = sts[0]
far = max(sts[1:], key=lambda s: V.km((src.lat, src.lon), (s.lat, s.lon)))
# BFS hops
import collections
dist = {src.call: 0}; q = collections.deque([src])
while q:
    a = q.popleft()
    for b in sts:
        if b.call not in dist and (snr(a, b) or -99) >= -3:
            dist[b.call] = dist[a.call] + 1; q.append(b)
print("seed", seed, "src", src.call, "far", far.call, "%.0f km" % V.km((src.lat, src.lon), (far.lat, far.lon)),
      "direct snr", snr(src, far), "min hops", dist.get(far.call))
print("src neighbours:", sorted((round(snr(src, b)), b.call) for b in sts if b is not src and (snr(src, b) or -99) >= -3))
n = H.FS // 10
now = 1000.0
def run(sec, stop=None):
    global now
    end = now + sec
    while now < end:
        band._commands(now); band._tick(n, now); now += 0.1
        while not uq.empty():
            k, t = uq.get()
            if k == "log": print("  [%6.0f] %s" % (now - 1000, t.split("  ", 1)[1] if "  " in t else t))
        if stop and stop(): return
band.cmd_q.put(("rollcall", src.call))
run(240, stop=lambda: False)
# A station too far to hear the roll call has never been heard by anyone, so nobody can find it.
# Its operator does what a real one would: one Call Out, so the stations near it learn it's there.
if far.call not in src.engine.heard:
    band.cmd_q.put(("callout", far.call))
    run(90, stop=lambda: False)
band.cmd_q.put(("send", src.call, far.call, 2000))
run(900, stop=lambda: far.inbox > 0)
print("DELIVERED" if far.inbox else "NOT DELIVERED", "t=%.0f" % (now - 1000))
