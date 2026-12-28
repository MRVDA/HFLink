# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""Simulation tests for HF Courier: modem sensitivity and a full ARQ session over a noisy channel."""
import sys, time, random
import numpy as np
from scipy.signal import hilbert
import hfcourier as H

def channel(x, snr_db, foff=0.0, rng=np.random, multipath=False):
    xs = np.real(hilbert(x) * np.exp(2j*np.pi*foff*np.arange(len(x))/H.FS)) if foff else x.copy()
    if multipath:
        d = int(0.001*H.FS); xs[d:] += 0.5*xs[:-d]
    return xs

def noise_sigma(snr_db):
    ps = H.AMP_FSK**2/2
    return np.sqrt(ps/(10**(snr_db/10)*2500/4000))

def modem_trial(lvl, snr, foff, plen, rng, mp=False):
    pay = bytes(rng.integers(0,256,plen,dtype=np.uint8))
    x = H.build_frame(H.T_DATA, lvl, 0, 7, 9, 0, pay)
    lead = int(rng.uniform(0.3,1.2)*H.FS)
    sig = np.concatenate([np.zeros(lead), channel(x, snr, foff, multipath=mp), np.zeros(H.FS)])
    sig += rng.normal(0, noise_sigma(snr), len(sig))
    r = H.Receiver(); got=[]
    for i in range(0, len(sig), 800): got += r.feed(sig[i:i+800])
    hdr = [f for f in got if f.type==H.T_DATA and f.seq==9]
    if not hdr: return 0,0,None
    return 1, int(hdr[0].payload==pay), hdr[0].snr

def modem_sweep(trials=12):
    rng = np.random.default_rng(1)
    for lvl in range(1,6):
        plen = H.LEVELS[lvl]['maxp']
        line=[]
        for snr in (-12,-9,-6,-3,0,3,6,9,12,15,20):
            h=p=0; est=[]
            for t in range(trials):
                a,b,e = modem_trial(lvl, snr, rng.uniform(-30,30), plen, rng, mp=(lvl>=4))
                h+=a; p+=b
                if e is not None: est.append(e)
            line.append("%+d:%d/%d%s" % (snr, p, h, "(est %+.0f)"%np.mean(est) if est and lvl==1 else ""))
        print("HF%d %5.1fs  " % (lvl, H.frame_airtime(lvl, plen)), " ".join(line), flush=True)

def false_alarm(seconds=60):
    rng = np.random.default_rng(2); r = H.Receiver(); n=0
    for i in range(seconds*10):
        n += len(r.feed(rng.normal(0,0.1,800)))
    print("frames decoded from %ds of pure noise: %d" % (seconds, n))

class Sim:
    def __init__(self, snr, foff=12.0):
        self.ev = {'A':[], 'B':[]}
        self.A = H.Engine(dict(call='N0NCS', start_level=2, resp_timeout=5.0), lambda e,**k: self.ev['A'].append((e,k)))
        self.B = H.Engine(dict(call='W7ABC', start_level=2, resp_timeout=5.0), lambda e,**k: self.ev['B'].append((e,k)))
        self.snr=snr; self.foff=foff; self.t=0.0
        self.tx={'A':None,'B':None}; self.rng=np.random.default_rng(5)
    def run(self, seconds, stop=None):
        dt=0.1; n=800; sig=noise_sigma(self.snr)
        st={'A':self.A,'B':self.B}
        end=self.t+seconds
        while self.t<end:
            air=self.rng.normal(0,sig,n)
            for k in 'AB':
                if self.tx[k] is not None:
                    a,p=self.tx[k]; seg=a[p:p+n]; air[:len(seg)]+=seg
                    p+=n
                    if p>=len(a): self.tx[k]=None; st[k].tx_done(self.t+dt)
                    else: self.tx[k]=(a,p)
            for k in 'AB':
                if self.tx[k] is None: st[k].feed(air, self.t)
            for k in 'AB':
                if self.tx[k] is None:
                    a=st[k].poll_tx(self.t)
                    if a is not None:
                        f = self.foff if k=='A' else -self.foff
                        a=np.concatenate([np.zeros(int(0.2*H.FS)), channel(a,0,f)])
                        self.tx[k]=(a,0)
            self.t+=dt
            if stop and stop(): break
    def events(self,k,name): return [kw for e,kw in self.ev[k] if e==name]

def session_test(snr, fsize=2000):
    s=Sim(snr)
    s.A.cmd_connect('W7ABC', 0)
    s.run(60, stop=lambda: s.A.state=='connected')
    t_conn=s.t
    assert s.A.state=='connected' and s.B.state=='connected', ("connect failed", s.A.state, s.B.state)
    text="Hello from N0NCS, net net check-in. " * 3
    blob=bytes(np.random.default_rng(9).integers(0,256,fsize,dtype=np.uint8))
    s.A.cmd_send_text(text); s.A.cmd_send_file("test.bin", blob)
    s.B.cmd_send_text("Roger roger, W7ABC here, 73")
    t0=s.t
    s.run(900, stop=lambda: s.events('B','file') and s.events('A','chat'))
    chats=s.events('B','chat'); files=s.events('B','file'); back=s.events('A','chat')
    ok = chats and chats[0]['text']==text and files and files[0]['data']==blob and back
    lv=[kw['lvl'] for kw in s.events('A','tx_frame') if kw['type']=='DATA']
    print("SNR %+3d dB: connect %.0fs, text+%dB file+reply %s in %.0fs, A data levels used %s" %
          (snr, t_conn, fsize, "OK" if ok else "FAILED", s.t-t0, sorted(set(lv))))
    s.A.cmd_disconnect(s.t)
    s.run(80, stop=lambda: s.A.state=='idle' and s.B.state=='idle')
    print("   disconnect: A=%s B=%s" % (s.A.state, s.B.state))
    return ok

if __name__=='__main__':
    what = sys.argv[1] if len(sys.argv)>1 else 'all'
    if what in ('modem','all'): false_alarm(); modem_sweep()
    if what in ('arq','all'):
        for snr, fs in ((15, 2000), (3, 2000), (-5, 1000)): session_test(snr, fs)

def voice_qrm(n, rng, shift=0.0):
    """2.0.9: a made-up SSB talker (harmonics moving through formants, syllables, phrases and pauses),
    n samples, mean power 1 while talking. shift = how far off frequency we hear it (Hz)."""
    FS = H.FS
    m = n + FS
    t = np.arange(m) / FS
    k = np.arange(0, m / FS + 1, .2)
    f0 = rng.uniform(95, 190)
    vib = f0 * (1 + 0.12 * np.interp(t, k, rng.normal(0, 1, len(k))))
    ph = 2 * np.pi * np.cumsum(vib) / FS
    F1 = np.interp(t, k, rng.uniform(300, 800, len(k)))
    F2 = np.interp(t, k, rng.uniform(900, 2300, len(k)))
    x = np.zeros(m)
    for h in range(2, 26):
        f = h * vib
        a = np.exp(-((f - F1) / 130) ** 2) + 0.4 * np.exp(-((f - F2) / 180) ** 2) + 0.03
        ff = f + shift
        a = np.where((f > 300) & (f < 2700) & (ff > 100) & (ff < FS / 2 - 100), a, 0)
        x += a * np.cos(h * ph + 2 * np.pi * shift * t + rng.uniform(0, 6.28))
    y = x * np.interp(t, k, rng.uniform(0, 1, len(k)))
    y /= np.sqrt(np.mean(y ** 2) + 1e-12)
    gate, p = np.zeros(m), -rng.uniform(0, 4)
    while p < m / FS:
        d = rng.uniform(1.5, 6)
        gate[max(0, int(p * FS)):max(0, int((p + d) * FS))] = 1
        p += d + rng.uniform(.3, 2.0)
    return (y * gate)[:n]


class MultiSim:
    """Several stations on one frequency. Each radio's dial is off by its own amount,
    so station b hears station a shifted by (dial_a - dial_b) Hz."""
    def __init__(self, calls, snr, cfgs=None, dial_err=25.0, seed=7, links=None, real=None, path_db=None, qrm=None):
        """real (2.0.4): make it like real equipment instead of perfect. A dict, all optional:
          delay   (lo, hi) s   each station's audio delay (sound card buffers, key-up, network)
          drop    p            chance per 0.1 s that a station loses 0.1-0.4 s of received audio
                               (Wi-Fi bursts, a busy CPU) - frames get cut up
          clicks  p            chance per 0.1 s of a loud click (static crash, a sound card pop)
          burst   p            chance per 0.1 s of a 0.5-2 s noise burst 6-12 dB above the band
        The old perfect simulator (real=None) missed tonight's late-answer bug; this one must not.
        path_db (2.0.6): {(from, to): dB} - one direction weaker or stronger than the band SNR, so a
        path can be one-way (e.g. -40 = 'to' never hears 'from'). Change it while running to fade a path."""
        self.path_db = dict(path_db or {})
        # qrm (2.0.9): {call: dB} - a voice on the frequency that only this station hears, dB over our signal
        self.qrm = dict(qrm or {})
        self._qrm = {}
        self.real = real or {}
        self.links = links   # None = everyone hears everyone; else set of frozenset pairs
        self.ev = {c: [] for c in calls}
        self.st = {}
        self.rng = np.random.default_rng(seed)
        self.dial = {c: self.rng.uniform(-dial_err, dial_err) for c in calls}
        for c in calls:
            cfg = dict(call=c, txdelay=0.15)
            cfg.update((cfgs or {}).get(c, {}))
            self.st[c] = H.Engine(cfg, lambda e, _c=c, **k: self.ev[_c].append((e, k)))
        self.snr = snr; self.t = 0.0; self.tx = {c: None for c in calls}
        self.collisions = 0
        lo, hi = self.real.get("delay", (0.0, 0.0))
        self.lag = {c: (int(self.rng.uniform(lo, hi) * H.FS) if self.real else 0) for c in calls}   # no draws when perfect
        self.lost = {c: 0 for c in calls}       # ticks of received audio still to lose
        self.burst = {c: 0 for c in calls}      # ticks of noise burst left
    def run(self, seconds, stop=None):
        n = 800; sig = noise_sigma(self.snr); end = self.t + seconds
        while self.t < end:
            air = {c: self.rng.normal(0, sig, n) for c in self.st}
            active = [c for c in self.st if self.tx[c] is not None]
            for c in active:
                per, p = self.tx[c]
                for r in self.st:
                    if r != c and (self.links is None or frozenset((r, c)) in self.links):
                        g = self.path_db.get((c, r), 0.0)
                        if g > -60:
                            seg = per[r][p:p+n]; air[r][:len(seg)] += seg * (10 ** (g / 20))
                p += n
                if p >= len(per[c]): self.tx[c] = None; self.st[c].tx_done(self.t + 0.1)
                else: self.tx[c] = (per, p)
            if self.real:
                for c in self.st:
                    if self.tx[c] is not None:
                        continue
                    if self.lost[c] == 0 and self.rng.random() < self.real.get("drop", 0.0):
                        self.lost[c] = int(self.rng.integers(1, 5))
                    if self.lost[c]:                        # audio lost: only fresh noise gets through
                        self.lost[c] -= 1
                        air[c] = self.rng.normal(0, sig, n)
                    if self.burst[c] == 0 and self.rng.random() < self.real.get("burst", 0.0):
                        self.burst[c] = int(self.rng.integers(5, 21))
                    if self.burst[c]:
                        self.burst[c] -= 1
                        air[c] = air[c] + self.rng.normal(0, sig * 10 ** (self.rng.uniform(6, 12) / 20), n)
                    if self.rng.random() < self.real.get("clicks", 0.0):
                        k = int(self.rng.integers(0, n - 8))
                        air[c][k:k + 8] += self.rng.choice([-1, 1]) * self.rng.uniform(0.5, 1.5)
            for c, db in self.qrm.items():
                buf, p = self._qrm.get(c, (np.zeros(0), 0))
                if p + n > len(buf):
                    buf, p = voice_qrm(60 * H.FS, self.rng, self.rng.uniform(-300, 300)), 0
                air[c] = air[c] + buf[p:p + n] * (H.AMP_FSK / np.sqrt(2)) * 10 ** (db / 20)
                self._qrm[c] = (buf, p + n)
            for c, e in self.st.items():
                if self.tx[c] is None: e.feed(air[c], self.t)
            for c, e in self.st.items():
                if self.tx[c] is None:
                    a = e.poll_tx(self.t)
                    if a is not None:
                        a = np.concatenate([np.zeros(int(0.15*H.FS) + self.lag[c]), a])
                        per = {r: (channel(a, 0, self.dial[c] - self.dial[r]) if r != c else a) for r in self.st}
                        self.tx[c] = (per, 0)
            self.t += 0.1
            if stop and stop(): break
    def events(self, c, name): return [k for e, k in self.ev[c] if e == name]

def rollcall_test(n_roster=10, n_new=3, snr=-3, seed=7):
    roster = ['W7A%s%s' % (chr(65 + i // 26), chr(65 + i % 26)) for i in range(n_roster)]
    new = ['N7N%s%s' % (chr(65 + i // 26), chr(65 + i % 26)) for i in range(n_new)]
    calls = ['N0NCS'] + roster + new
    cfgs = {c: dict(network=True) for c in calls}        # 1.9.9: Network OFF stations ask before checking in
    cfgs['N0NCS'] = dict(roster=roster, open_slots=7, network=True)
    ms = MultiSim(calls, snr, cfgs=cfgs, seed=seed)
    ms.st[roster[1]].cfg['checkin_text'] = 'PWR OK'
    ms.st['N0NCS'].cmd_rollcall('net roll call')
    ms.run(360, stop=lambda: ms.events("N0NCS", "rollcall_done") and not any(ms.tx.values()))
    ms.run(12)
    d = ms.events('N0NCS', 'rollcall_done')
    h = d[0]['heard'] if d else {}
    logged = sum(1 for c in calls[1:] if any(k['logged'] for k in ms.events(c, 'rollack')))
    print("roster %d + new %d at %+d dB, dials +/-25 Hz: NCS logged %d/%d (roster %d/%d, new %d/%d), "
          "%d confirmed by ROLLACK, roll call took %.0f s" % (
          n_roster, n_new, snr, len(h), len(calls) - 1, sum(c in h for c in roster), n_roster,
          sum(c in h for c in new), n_new, logged, ms.t - 12))
    st = [k for k in ms.events('N0NCS', 'checkin') if k['call'] == roster[1]]
    if st: print("   status from %s: %r" % (roster[1], st[0]['text']))
    return ms

def newcomers_test(*a, **k):
    pass

def relay_test(snr=3, b_network=True, heard_first=False):
    calls = ['N0NCS', 'W7MID', 'N7FAR', 'W7ZZZ']
    L = {frozenset(p) for p in (('N0NCS', 'W7MID'), ('W7MID', 'N7FAR'), ('N0NCS', 'W7ZZZ'))}
    ms = MultiSim(calls, snr, links=L, cfgs={'W7MID': dict(network=b_network), 'W7ZZZ': dict(network=True)})
    if heard_first:   # W7MID heard N7FAR recently (e.g. at a roll call)
        ms.st['W7MID']._hear('N7FAR', 5.0, 0.0)
    A = ms.st['N0NCS']
    blob = bytes(np.random.default_rng(3).integers(0, 256, 1500, dtype=np.uint8))
    A.cmd_send_net('N7FAR', 'T', 'Net traffic for N7FAR: shelter open at 1800', now=0)
    A.cmd_send_net('N7FAR', 'F', 'report.bin', blob, now=0)
    ms.run(900, stop=lambda: len(ms.events('N7FAR', 'message')) >= 2
           and all(e.state == 'idle' for e in ms.st.values()))
    r = ms.events('N0NCS', 'route'); m = ms.events('N7FAR', 'message')
    c = [x for x in m if x['text']]; f = [dict(data=x['files'][0][1]) for x in m if x['files']]
    ok = bool(c and f and f[0]['data'] == blob and c[0]['src'] == 'N0NCS')
    tx = {k: len(ms.events(k, 'tx_frame')) for k in calls}
    print("relay (B network %s%s): route %s; delivered text=%s file=%s via %s; %.0f s; tx frames %s; fails %s" % (
        'ON' if b_network else 'OFF', ', B already heard C' if heard_first else '',
        r[0]['route'] if r else None, bool(c), bool(f and f[0]['data'] == blob),
        c[0]['via'] if c else None, ms.t, tx, [k['target'] for k in ms.events('N0NCS', 'route_fail')]))
    return ok

if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == 'relay':
    relay_test(3, True)
    relay_test(3, True, heard_first=True)
    relay_test(3, False)

if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == 'rollcall':
    rollcall_test(3, 2, 3)
    rollcall_test(10, 3, -3)
    rollcall_test(18, 2, -6, seed=3)
    rollcall_test(4, 2, -8, seed=5)

def throughput_test(snr, nbytes=2000, multipath=False, limit=3000):
    orig = globals()['channel']
    if multipath:
        globals()['channel'] = lambda x, s, f=0.0, rng=None, multipath=False, _o=orig: _o(x, s, f, multipath=True)
    try:
        s = Sim(snr)
        s.A.cmd_connect('W7ABC', 0)
        s.run(60, stop=lambda: s.A.state == 'connected')
        blob = bytes(np.random.default_rng(1).integers(0, 256, nbytes, dtype=np.uint8))
        s.A.cmd_send_file("t.bin", blob)
        t0 = s.t
        s.run(limit, stop=lambda: s.events('B', 'file'))
        f = s.events('B', 'file')
        ok = bool(f and f[0]['data'] == blob)
        lv = [k['lvl'] for k in s.events('A', 'tx_frame') if k['type'] == 'DATA']
        top = max(set(lv), key=lv.count) if lv else 0
        dt = s.t - t0
        print("%+3d dB %s: %5d bytes in %4.0f s = %4.0f bps net  (%s; mostly HF%d)" % (
            snr, "echo " if multipath else "clean", nbytes, dt, nbytes * 8 / dt if ok else 0,
            "OK" if ok else "FAILED", top), flush=True)
    finally:
        globals()['channel'] = orig

if __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == 'speed':
    for snr in (30, 22, 16, 12, 8, 4, 0):
        throughput_test(snr, 2000)
    for snr in (25, 16, 10):
        throughput_test(snr, 2000, multipath=True)
