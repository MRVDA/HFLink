#!/usr/bin/env python3
# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""
HF Courier Virtual Net - a simulated HF band with virtual operators, for testing HF Courier
without radios.

How it works
  * This program is "the band". Real HF Courier PCs in LAN test mode send their audio here
    (Settings > LAN test: send to IPs = this PC's address:47010). Every station - real
    or virtual - hears every other station at the SNR its map position, transmit power
    and receiver noise floor give, plus band noise. Stations out of range don't hear
    each other at all, so relaying can be tested.
  * Virtual operators run the real HF Courier protocol (hfcourier.py must be in the same folder):
    they answer roll calls, accept messages and attachments, relay traffic (Network ON),
    answer Find searches and can reply to messages automatically.
  * Map outlines: Natural Earth (public domain), simplified.

Run:  python hfcourier_virtual_net.py
"""
import base64
import json
import math
import os
import queue
import random
import socket
import struct
import sys
import threading
import time
import zlib
from collections import deque

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as H  # noqa: E402
import subprocess  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SIM_HOME = os.path.join(os.path.expanduser("~"), "HFCourier", "virtual_net", "stations")


def _sim_home_of(call):
    """True if this station has been opened in an HF Courier window from the Virtual Net."""
    return bool(call) and os.path.isfile(os.path.join(SIM_HOME, call, ".hfcourier.json"))
WF_ROWS, WF_FMAX = 90, 3000.0        # simulator waterfall: rows, top frequency (Hz)
WF_BINS = int(WF_FMAX / (H.FS / 1024))
MAX_WINDOWS = 6          # full HF Courier windows at once (each is a whole HF Courier: ~3-5% CPU)

# Starts the real hfcourier.py for one map station, with its own settings file. LAN test mode is
# intended here, so its "switch to Radio?" startup question is skipped (the orange banner stays).
_BOOT = """
import sys
d, p = sys.argv[1], sys.argv[2]
sys.argv = [sys.argv[0]]
sys.path.insert(0, d)
import hfcourier as H
H.CFG_PATH = p
H.SIM_LOCK = True            # simulation only: this window can never reach a radio
_ask = H.App._ask
def ask(self, key, *a, **k):
    if key == "lan":
        return
    return _ask(self, key, *a, **k)
H.App._ask = ask
H.main()
"""

APP = "HF Courier Virtual Net"
BAND_PORT = 47010
POWER_REF = 35.0                    # W: band strength is the SNR at this power
POWER_MIN, POWER_MAX = 25, 45       # random power for new virtual stations (realistic for digital)
SNR_TOP = 30.0                      # signal gains are relative to this SNR (gain 1.0)
PS = H.AMP_FSK ** 2 / 2
SIGMA_REF = math.sqrt(PS / (10 ** (SNR_TOP / 10) * 2500 / 4000))
MAX_VIRTUAL = 40
DEFAULT_VIRTUAL = 24
LAYOUT = os.path.join(os.path.expanduser("~"), ".hfcourier_vnet.json")

# ------------------------------------------------------------------ map data (Natural Earth, public domain)
MAP_DATA = (
    "eNp9vdmyJcFuHfYvfG535Dw8XlGyTYu8lDnIpBn+/99wYQELQNVpqh86AidrZ2XlgMSwAPzHf/zN3/7lb379zV/+y9/8+o//+I//"
    "rdbyu/wa5/e9/98vIcfvst707r/G/T2dXvPXfH7USN8r9JxKz9+tvunVhT7L6Sb0NXr9bk9/9XdvpNcWel/St4KuSu/nyV+z/a6L"
    "9L5Ct+70Errb78/zeQ85nGzt3dy70Oz+/D6/Zv9dbfT3d1tCt0r6XKFnI32b0Mvbn9kSWkfTZHIf8owg1/OfPvyT0nl//v2yZfov"
    "f2vL9P7pp9/va/8wrO+w35/1+eqfk/KdtNecfqf855K8l+y7pD+X/L0lvlvm55Z6b7nvlvy5Zb9b+rXlW5Pxv+hnNp/ny1a6/y6v"
    "9mce0V9b/vwE7b8/R+jhj4PsTtcr9DqkZ0+PP6MDudh68fT2X5+WPkZ+fd69nf15HpNXnb6YnJqfl8nyj73o7xwOR0e/N+l90uS2"
    "KZP50KOx/YBe402f/X5+VtID/U2Sc+DnTi/Qw36+ZC3i8fV74Gs4G/M3Wv3hiY3CuVm/O76Vx/Npb3lsStdnhKR14137tm1j5/PP"
    "xsfGtnP00OtiIw/SA/3ZsZT+0O4/7yOdC/k5zsU4pA/OxYrXdaG5Dzem9kXj2Dk5Bo7pIt1A+8fL4Jt/7JZtKc3+8bJRnrMRH4/n"
    "j39c2UIv//gDJtKMPr9rOuQP2VdiCg9ddHTe/QU9/edt59E/z2M4t3p/aD+d9AQL5D5/ji94XN+k6wZL9OdlcjvX4oBHPc3+OtmH"
    "3bf18zU9089wQTf/fcPvuXbn2XTozz9ngwNvpyd+f/x9d+Wb41p/K+iV3/8wAOXo2l8v2Eudq/XQMr3jGTWfl608yKOl/aD9kB5o"
    "H/77PoVeK79v+u64stemT5fwC6FjOHJM5+9a2X5B22p6++pvesfvm9DHhyeb7znd0f4MZ5Fr9Spc8aGNDwi9hbbd15tsxsXZfsiH"
    "x85nB3fSMnsPfUg3tNtkPNP+a57fQz+mD2xV5/d9Yms+M3RIC0u7/vKF+5Acvet1d7kTH3psoYe3T/zcuErXc/xsEJLz4u328ytT"
    "8ZYUQD2kjr1gIat/Ota5+rzgVFxv1W1ph1raIUgsn5iKn3PiKljW4KmTia3pWEh/eip9HTZOXff3D7yv++/1VNrt8Iy+4nVO+sfY"
    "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"
)


def load_map():
    return json.loads(zlib.decompress(base64.b64decode("".join(MAP_DATA))).decode())


# ------------------------------------------------------------------ geography helpers
def grid_to_latlon(g):
    """Maidenhead locator (4 or 6 chars) -> centre (lat, lon)."""
    g = (g or "").strip().upper()
    if len(g) < 4 or not (g[0].isalpha() and g[1].isalpha() and g[2].isdigit() and g[3].isdigit()):
        return None
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6 and g[4].isalpha() and g[5].isalpha():
        lon += (ord(g[4]) - 65) * (2 / 24) + 1 / 24
        lat += (ord(g[5]) - 65) * (1 / 24) + 0.5 / 24
    else:
        lon += 1
        lat += 0.5
    return lat, lon


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1, d)))


# ------------------------------------------------------------------ propagation model
# Band and time-of-day conditions: SNR (dB in 2500 Hz, 35 W, S4 noise) against distance (km).
# None = no path there (skip zone / band closed). Shapes follow the operator's experience:
# 20 m: distance helps by day, worthless at night. 80 m at night and 40 m by day: regional.
# 40 m winter nights: mediocre, but reaches across the country.
CONDITIONS = {
    "80m day":          ("80m", [(0, 18), (150, 14), (300, 6), (500, -4), (700, -14), (701, None)]),
    "80m night":        ("80m", [(0, 22), (300, 20), (800, 14), (1500, 6), (2500, -2), (3500, -10),
                                 (3501, None)]),
    "40m day":          ("40m", [(0, 16), (300, 16), (600, 12), (1000, 4), (1500, -4), (2000, -12),
                                 (2001, None)]),
    "40m night":        ("40m", [(0, 12), (100, 4), (150, None), (500, None), (600, 8), (1000, 16),
                                 (2500, 16), (4000, 10), (6000, 0), (8000, -8), (8001, None)]),
    "40m winter night": ("40m", [(0, 10), (100, 2), (150, None), (400, None), (500, 2), (1500, 6),
                                 (3000, 4), (4500, 0), (6000, -6), (6001, None)]),
    "20m day":          ("20m", [(0, 4), (80, -10), (90, None), (900, None), (1000, 6), (2000, 14),
                                 (4000, 16), (6000, 12), (9000, 4), (9001, None)]),
    "20m night":        ("20m", [(0, 2), (80, -12), (90, None)]),
}


# HF fading (Watterson two-path, Gaussian Doppler; ITU-R F.1487 / CCIR 520 style)
# (path delay s, Doppler spread Hz, Rician K: steady part / fading part; 0 = all fading)
FADING = {"Off": None, "Good": (0.5e-3, 0.1, 10.0), "Moderate": (1.0e-3, 0.5, 2.0), "Poor": (2.0e-3, 1.0, 0.0),
          "NVIS": (2.0e-3, 2.0, 0.0)}
COND_FADING = {"80m day": "NVIS", "80m night": "Moderate", "40m day": "Moderate", "40m night": "Poor",
               "40m winter night": "Poor", "20m day": "Good", "20m night": "Moderate"}
_FR = 20.0                     # fading process sample rate (Hz); Doppler is at most 2 Hz


class LinkFading:
    """Fading of one link (both directions fade together). A 15-minute loop, made lazily."""

    def __init__(self, preset, seed):
        delay, spread, K = FADING[preset]
        self.los = np.sqrt(K / (K + 1.0))          # steady (non-fading) part of the main path
        self.sc = np.sqrt(1.0 / (K + 1.0))
        self.d = int(round(delay * H.FS))
        rng = np.random.default_rng(seed)
        n = int(900 * _FR)
        f = np.fft.fftfreq(n, 1 / _FR)
        Hs = np.sqrt(np.exp(-f ** 2 / (2 * (spread / 2.0) ** 2)))
        taps = []
        for _ in range(2):
            w = rng.normal(size=n) + 1j * rng.normal(size=n)
            g = np.fft.ifft(np.fft.fft(w) * Hs)
            g /= np.sqrt(np.mean(np.abs(g) ** 2) * 2)
            taps.append(np.concatenate([g, g[:1]]))
        self.g = np.array(taps)
        self.n = n

    def gains(self, t0, n):
        t = (t0 + np.arange(n) / H.FS) * _FR % self.n
        i = t.astype(int)
        fr = t - i
        g1, g2 = [g[i] * (1 - fr) + g[i + 1] * fr for g in self.g]
        return [self.los + self.sc * g1, self.sc * g2]


# Live conditions: HamQSL.com (N0NBH) solar data - band ratings by day/night, K-index, solar flux
LIVE_URL = "https://www.hamqsl.com/solarxml.php"
LIVE_BANDS = {"Live 80m": ("80m", "80m-40m"), "Live 40m": ("40m", "80m-40m"), "Live 20m": ("20m", "30m-20m")}
LIVE_OFFSET = {"Good": 3.0, "Fair": 0.0, "Poor": -8.0}
FADE_ORDER = ["Good", "Moderate", "Poor", "NVIS"]


def fetch_live():
    """Current solar data from HamQSL. Returns dict or raises."""
    import urllib.request
    import xml.etree.ElementTree as ET
    raw, last = None, None
    for url in (LIVE_URL, LIVE_URL.replace("https://", "http://")):
        # plain http is fine for public solar data; it also works where Python can't check
        # the site's certificate (common on Windows: "certificate verify failed")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "HF Courier Virtual Net (amateur radio simulator)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
            break
        except Exception as e:
            last = e
    if raw is None:
        raise last
    root = ET.fromstring(raw)
    d = dict(bands={})

    def num(tag):
        e = root.find(".//" + tag)
        try:
            return float(str(e.text).strip()) if e is not None else None
        except ValueError:
            return None
    d["sfi"], d["k"], d["a"] = num("solarflux"), num("kindex"), num("aindex")
    up = root.find(".//updated")
    d["updated"] = up.text.strip() if up is not None and up.text else ""
    for b in root.iter("band"):
        if b.get("name") and b.get("time") and b.text:
            d["bands"][(b.get("name"), b.get("time").lower())] = b.text.strip()
    if not d["bands"]:
        raise ValueError("no band conditions in the data")
    return d


def live_conditions(choice, data, when=None):
    """Simulator settings for a 'Live 40m' style choice: (preset, offset dB, fading, text)."""
    band, group = LIVE_BANDS[choice]
    t = time.localtime(when)
    day = 7 <= t.tm_hour < 19
    winter = t.tm_mon in (11, 12, 1, 2)
    preset = "%s %s" % (band, "day" if day else ("winter night" if band == "40m" and winter else "night"))
    rating = data["bands"].get((group, "day" if day else "night"), "Fair")
    off = LIVE_OFFSET.get(rating, 0.0)
    fade = COND_FADING.get(preset, "Moderate")
    i = FADE_ORDER.index(fade)                  # the band rating moves fading both ways
    fade = FADE_ORDER[max(0, i - 1)] if rating == "Good" else (
        FADE_ORDER[min(len(FADE_ORDER) - 1, i + 1)] if rating == "Poor" else fade)
    k = data.get("k")
    if k is not None and k >= 3:            # geomagnetic disturbance: fading gets worse
        fade = FADE_ORDER[min(len(FADE_ORDER) - 1, FADE_ORDER.index(fade) + (2 if k >= 5 else 1))]
    txt = "%s: HamQSL says %s (%s), K=%s, SFI %s -> %s, %s fading" % (
        choice, rating, "day" if day else "night", "?" if k is None else "%g" % k,
        "?" if data.get("sfi") is None else "%g" % data["sfi"], preset, fade)
    return preset, off, fade, txt


def profile_snr(points, d):
    """Linear interpolation; None where the band gives no path."""
    if d <= points[0][0]:
        return points[0][1]
    for (d0, v0), (d1, v1) in zip(points, points[1:]):
        if d0 <= d <= d1:
            if v0 is None or v1 is None:
                return None
            return v0 + (v1 - v0) * (d - d0) / (d1 - d0)
    return None


def latlon_to_grid(lat, lon):
    """6-character Maidenhead grid square."""
    lon, lat = lon + 180.0, lat + 90.0
    a = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    b = str(int((lon % 20) // 2)) + str(int(lat % 10))
    c = chr(97 + int((lon % 2) * 12)) + chr(97 + int((lat % 1) * 24))
    return a + b + c


class Model:
    """Simple, adjustable HF path model (dB, SNR in 2500 Hz):
       SNR = band + power_dB(tx) - noise_dB(rx) - loss_per_1000km * max(0, km - 300) / 1000
       power_dB is relative to 35 W, a typical digital-mode power (25-45 W keeps finals cool).
       no path if km > max_range, or km is inside the skip zone (skip_from..skip_to)."""

    def __init__(self, **kw):
        self.band = 22.0
        self.loss = 5.0
        self.max_range = 4500.0
        self.skip_from = 0.0
        self.skip_to = 0.0
        self.preset = "Custom"       # or one of CONDITIONS (band + time of day)
        self.fading = "Off"          # FADING preset
        self.live = None             # "Live 40m" etc: follow HamQSL's current band conditions
        self.offset = 0.0            # dB added for the live band rating
        self.overrides = {}          # "A|B" (sorted) -> snr float or None (= no path)
        self.__dict__.update(kw)

    def band_label(self):
        """Band name the virtual stations use for Stations heard ('40m'), 'SIM' for Custom."""
        return CONDITIONS[self.preset][0] if self.preset in CONDITIONS else "SIM"

    @staticmethod
    def key(a, b):
        return "|".join(sorted((a, b)))

    def snr(self, tx, rx):
        k = self.key(tx.call, rx.call)
        if k in self.overrides:
            v = self.overrides[k]
            return None if v is None else float(v)
        if tx.lat is None or rx.lat is None:
            return None
        d = km((tx.lat, tx.lon), (rx.lat, rx.lon))
        pw = 10 * math.log10(max(1.0, tx.power) / POWER_REF)
        if self.preset in CONDITIONS:
            base = profile_snr(CONDITIONS[self.preset][1], d)
            return None if base is None else base + self.offset + pw - (rx.noise_s - 4) * 6.0
        if d > self.max_range or (self.skip_to > self.skip_from and self.skip_from <= d <= self.skip_to):
            return None
        return self.band + pw - (rx.noise_s - 4) * 6.0 - self.loss * max(0.0, d - 300) / 1000.0


def _st_is_ncs(st):
    """Only show SNR reports as heard by the station that called the roll call (keeps the log short)."""
    e = st.engine
    return bool(e and (e.rc_active or (e.nb and e.nb.get("is_ncs"))))


# ------------------------------------------------------------------ stations
class Station:
    def __init__(self, call, lat=None, lon=None, power=None, noise_s=4, real=False, **kw):
        if power is None:
            power = float(random.randint(POWER_MIN, POWER_MAX))
        self.call = call
        self.lat, self.lon = lat, lon
        self.power = power
        self.noise_s = noise_s
        self.real = real
        self.network = kw.get("network", True)
        self.auto_checkin = kw.get("auto_checkin", True)
        self.auto_reply = kw.get("auto_reply", True)
        self.status = kw.get("status", "OK")
        self.name = kw.get("name", "")
        self.region = kw.get("region", "")
        # licence: US class, or a Canadian qualification (VE/VA/VO/VY calls default to Canadian)
        self.licence = kw.get("licence") or ("Basic with Honours" if H.canadian_call(call) else "General")
        # runtime
        self.engine = None
        self.tx = None               # [audio, pos] while a virtual station transmits
        self.addr = None             # real station network address
        self.rxbuf = deque()         # real station: audio it is transmitting
        self.last_seen = 0.0
        self.noise_warn = ""
        self.last_snr_heard = None
        self.inbox = 0
        self.state = "idle"

    def to_json(self):
        return dict(call=self.call, lat=self.lat, lon=self.lon, power=self.power, noise_s=self.noise_s,
                    real=self.real, network=self.network, auto_checkin=self.auto_checkin,
                    auto_reply=self.auto_reply, status=self.status, name=self.name, region=self.region,
                    licence=self.licence)

    def country(self):
        return "CA" if self.licence in H.CA_CLASSES else "US"


class Band(threading.Thread):
    """Runs every 0.1 s: mixes what every station hears and runs the virtual operators."""

    def __init__(self, ui_q):
        super().__init__(daemon=True)
        self.ui_q = ui_q
        self.cmd_q = queue.Queue()
        self.model = Model()
        self.stations = {}           # call -> Station
        self.lock = threading.RLock()
        self.running = True
        self.load = 0.0
        self.rng = np.random.default_rng()
        self.id = os.urandom(4)
        self.sock = None
        self.ids = {}                # sender id -> call (real stations)
        self.seq = 0
        self.port = BAND_PORT
        self.monitor = None          # callsign whose receive audio is shown/played in the GUI
        self.mon = deque(maxlen=60)  # 0.1 s blocks of what that station hears
        self.fade = {}               # (a, b, preset) -> LinkFading
        # simulation clock: engines run on it, so the net can run faster than real time
        self.speed = 1               # 1, 2, 5, 10, or 0 = as fast as this PC can go
        self.force1 = False          # HF Courier windows open: real time only
        self.eff_speed = 1           # speed actually running
        self.simt = time.monotonic()
        self._wall0 = (time.time(), self.simt)
        self.keyups = {}             # call -> times its radio keyed up
        self.airtime = {}            # call -> seconds on the air
        self._txing = set()

    def sim_wall(self):
        """Wall-clock time on the simulation clock (what virtual stations' clocks read)."""
        return self._wall0[0] + (self.simt - self._wall0[1])

    def reset_counters(self):
        self.keyups, self.airtime = {}, {}

    # ---------------------------------------------------------- virtual operators
    def _make_engine(self, st):
        cfg = dict(H.DEFAULTS)
        cfg.update(call=st.call, network=st.network, auto_checkin=st.auto_checkin, low_power=True,
                   checkin_text=st.status[:H.CHECKIN_TEXT_MAX], idle_disc_min=5, start_level=2,
                   country=st.country(), license_class=st.licence,
                   rx_dir=os.path.join(SIM_HOME, st.call, "received"),      # its own Received files
                   light_rx=True)       # skip decoding other stations' data: keeps the simulator real-time

        def emit(ev, _st=st, **kw):
            self._on_event(_st, ev, kw)
        st.engine = H.Engine(cfg, emit)
        st.engine.wall = self.sim_wall
        st.engine.set_band(self.model.band_label(), quiet=True)
        st.engine.policy = lambda now, _st=st: self._policy(_st)

    def seed_for(self, call, now=0.0, rng=None):
        """What station `call` would know after being on the air a while: Stations heard (every
        station it can hear, heard 1-60 min ago) and, from its neighbours' HFC? answers, the
        stations they hear. Returns dict(heard=[[call, snr, age]], links=[[a, b, snr, age]])."""
        rng = rng or random.Random(hash(call) & 0xFFFF)
        me = self.stations.get(call)
        if me is None:
            return dict(heard=[], links=[])
        heard = {}
        for o in self.stations.values():
            if o is me:
                continue
            x = self.model.snr(o, me)
            if x is not None and x >= -12:
                heard[o.call] = (round(x, 1), rng.uniform(60, 3600))
        links = []
        for n, (x, _) in heard.items():
            if x < -6:
                continue
            nst = self.stations[n]
            theirs = []
            for o in self.stations.values():
                if o is nst or o is me:
                    continue
                y = self.model.snr(o, nst)
                if y is not None and y >= -12:
                    theirs.append((o.call, round(y, 1), rng.uniform(60, 3600)))
            theirs.sort(key=lambda e: e[2])
            for c, y, age in theirs[:3]:                 # the last 3 they heard (their HFC? answer)
                links.append([c, n, y, age])
        return dict(heard=[[c, v[0], v[1]] for c, v in heard.items()], links=links)

    def warm_up(self, now):
        """Give every virtual station a head start: Stations heard filled in from the band model,
        on the band of the current conditions."""
        label = self.model.band_label()
        with self.lock:
            sts = [st for st in self.stations.values() if not st.real and st.engine]
        for st in sts:
            st.engine.set_band(label, quiet=True)
            st.engine.heard.clear()
            st.engine.links.clear()
            st.engine.routes.clear()
            st.engine.seed_heard(self.seed_for(st.call, now), now)
        self.log("NET", "Network warmed up on %s: every virtual station knows who it hears" % (
            self.model.preset if self.model.preset in CONDITIONS else "custom band"))

    def release_real(self, call):
        """An HF Courier window for a map station was closed: the station goes back to being virtual."""
        with self.lock:
            st = self.stations.get(call)
            if st is None or not st.real:
                return
            st.real, st.addr = False, None
            st.rxbuf.clear()
            self._make_engine(st)
        self.log(call, "HF Courier window closed: %s is a virtual station again" % call)

    @staticmethod
    def _policy(st):
        """The virtual band is an HF band: a Canadian 'Basic only' operator may not transmit on it."""
        if st.licence == "Basic only":
            return "block", "Basic Qualification alone: no transmitting below 30 MHz (RBR-4)"
        return "ok", ""

    def _on_event(self, st, ev, kw):
        if ev == "ask_send":
            # 1.9.9: a Network OFF station asks its operator before sending. The virtual operator
            # answers after a few seconds: Check in only if its 'Roll calls' box is ticked; Yes to
            # everything else (it's at the radio)
            if kw["key"] == "checkin" and not st.auto_checkin:
                return
            self._answers = getattr(self, "_answers", [])
            self._answers.append((self.simt + random.uniform(2.0, 6.0), st.call, kw["key"]))
            self.log(st.call, "operator asked: %s" % kw["text"][:70])
            return
        if ev == "have_skip":
            self.log(st.call, "not sent (already there): %s" % ", ".join(i["oid"] for i in kw["items"]))
            return
        if ev == "message":
            st.inbox += 1
            n = len(kw.get("files", []))
            via = kw.get("via") or []
            self.log(st.call, "MESSAGE from %s%s: %s%s" % (
                kw["src"], (" via " + ">".join(via)) if via else "",
                (kw.get("subject") or kw.get("text", ""))[:60], ("  +%d file(s)" % n) if n else ""))
            if st.auto_reply and kw["src"] != st.call:
                txt = "QSL from %s: got your message%s" % (
                    st.call, (" and %d attachment(s), %d bytes" % (n, sum(len(d) for _, d in kw["files"]))) if n else "")
                self.cmd_q.put(("reply", st.call, kw["src"], "Re: " + (kw.get("subject") or "message"), txt))
        elif ev == "chat":
            st.inbox += 1
            self.log(st.call, "chat from %s: %s" % (kw["src"], kw["text"][:60]))
        elif ev == "connected":
            self.log(st.call, "connected to %s" % kw["peer"])
        elif ev == "disconnected":
            self.log(st.call, "%s" % kw.get("why", "disconnected"))
        elif ev == "rollcall":
            self.log(st.call, "heard roll call from %s" % kw["ncs"])
        elif ev == "checkin" and kw.get("logged"):
            self.log(st.call, "check-in logged: %s %s (%+.0f dB)" % (kw["call"], kw["text"], kw["snr"]))
        elif ev == "rollcall_done":
            self.log(st.call, "roll call done: %d checked in, not heard: %s" % (
                len(kw["heard"]), ", ".join(kw["missing"]) or "none"))
        elif ev == "rollack":
            self.log(st.call, "NCS %s %s our check-in" % (kw["ncs"], "logged" if kw["logged"] else "did NOT log"))
        elif ev == "relay_sent":
            self.log(st.call, "passed on: %s (to %s)" % (kw["desc"], kw["hop"]))
        elif ev == "relay_fail":
            self.log(st.call, "gave up: %s" % kw["desc"])
        elif ev == "route":
            self.log(st.call, "path to %s: %s" % (kw["target"], kw["text"]))
        elif ev == "route_fail":
            self.log(st.call, "could not find %s" % kw["target"])
        elif ev == "fill":
            w = kw["what"]
            if w == "start":
                self.log(st.call, "getting %s (%d bytes) from %s" % (kw["name"], kw["size"], " + ".join(
                    "%s (channel %s)" % (h, H.CH_NAMES[H.FILL_CH[i]]) for i, h in enumerate(kw["holders"]))))
            elif w == "done":
                self.log(st.call, "got %s (%d bytes) in %.0f s" % (kw["name"], kw["size"], kw["secs"]))
            elif w == "failed":
                self.log(st.call, "could not get %s: %s" % (kw["name"], kw["why"]))
        elif ev == "file" and kw.get("fill"):
            try:
                d = st.engine.cfg["rx_dir"]
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, os.path.basename(kw["name"])), "wb") as f:
                    f.write(kw["data"])
            except OSError:
                pass
        elif ev == "find_decision":
            self.log(st.call, "heard Find from %s for %s: %s" % (kw["orig"], kw["target"], kw["what"]))
        elif ev == "status":
            st.state = kw.get("state", st.state)
        elif ev == "log":
            t = kw.get("text", "")
            if (t.startswith("Relaying") or t.startswith("Roll call from") or "Searching" in t
                    or t.startswith("Known path") or t.startswith("No better path")
                    or t.startswith("No answers to the search") or "checking in again" in t
                    or t.startswith("Logged ")
                    or (t.startswith("SNR report") and _st_is_ncs(st))):
                self.log(st.call, t)

    def log(self, who, text):
        self.ui_q.put(("log", "%s  %-8s %s" % (time.strftime("%H:%M:%S"), who, text)))

    # ---------------------------------------------------------- station management (band thread only)
    def add(self, st):
        with self.lock:
            if st.call in self.stations:
                return False
            if not st.real:
                self._make_engine(st)
            self.stations[st.call] = st
        return True

    def remove(self, call):
        with self.lock:
            st = self.stations.pop(call, None)
        if st and st.real and st.addr:
            self.ids = {k: v for k, v in self.ids.items() if v != call}

    def apply(self, call, changes):
        with self.lock:
            st = self.stations.get(call)
            if not st:
                return
            newcall = changes.pop("call", call)
            for k, v in changes.items():
                setattr(st, k, v)
            if not st.real and st.engine:
                st.engine.cfg.update(network=st.network, auto_checkin=st.auto_checkin,
                                     checkin_text=st.status[:H.CHECKIN_TEXT_MAX],
                                     country=st.country(), license_class=st.licence)
            if newcall != call and newcall not in self.stations and not st.real:
                del self.stations[call]
                st.call = newcall
                self._make_engine(st)
                self.stations[newcall] = st

    # ---------------------------------------------------------- network (real HF Courier PCs)
    def _net_rx(self):
        while self.running:
            try:
                data, addr = self.sock.recvfrom(8192)
            except OSError:
                continue
            if data[:4] == b"HFLH":
                try:
                    info = json.loads(data[8:].decode())
                except Exception:
                    continue
                call = H.valid_call(info.get("call", ""))
                if not call:
                    continue
                with self.lock:
                    st = self.stations.get(call)
                    if st is not None and not st.real:
                        # a virtual station has this callsign (e.g. from the roster): the real PC takes its place
                        st.real, st.engine, st.tx = True, None, None
                        self.log(call, "real HF Courier station joined from %s:%d and took over the virtual %s on the map"
                                 % (addr[0], addr[1], call))
                    if st is None:
                        st = Station(call, real=True)
                        self.stations[call] = st
                        self.ui_q.put(("new_real", call))
                        self.log(call, "real HF Courier station joined from %s:%d (drag it to its place on the map)" % addr)
                    if st.real:
                        st.addr = addr
                        st.last_seen = time.monotonic()
                        st.noise_warn = info.get("noise", "")
                        self.ids[data[4:8]] = call
            elif data[:4] == H.NET_MAGIC and len(data) > 12:
                call = self.ids.get(data[4:8])
                st = self.stations.get(call) if call else None
                if st is not None and st.real:
                    x = np.frombuffer(data[12:], dtype="<i2").astype(np.float32) / 32767.0
                    seq = struct.unpack("<I", data[8:12])[0]       # 2.0.5: skip copies, fill lost packets
                    last = getattr(st, "last_seq", None)
                    if last is not None and seq <= last and last - seq < 1000000:
                        continue
                    if last is not None and 0 < seq - last - 1 <= H.LAN_GAP_MAX:
                        st.rxbuf.extend([0.0] * ((seq - last - 1) * len(x)))
                    st.last_seq = seq
                    st.rxbuf.extend(x.tolist())
                    if len(st.rxbuf) > 8 * H.FS:       # far behind (PC too busy): drop, and say so
                        for _ in range(len(st.rxbuf) - 2 * H.FS):
                            st.rxbuf.popleft()
                        self.ui_q.put(("error", "The simulator can't keep up with %s's HF Courier window "
                                                "(PC too busy): some of its audio was dropped." % st.call))

    def _send(self, st, x):
        pkt = H.NET_MAGIC + self.id + struct.pack("<I", self.seq) + \
            (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        try:
            self.sock.sendto(pkt, st.addr)
        except OSError:
            pass

    # ---------------------------------------------------------- main loop
    def run(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.settimeout(0.5)
        try:
            self.sock.bind(("", self.port))
        except OSError as e:
            self.ui_q.put(("error", "Can't use UDP port %d: %s (is the simulator already running?)" % (self.port, e)))
            return
        threading.Thread(target=self._net_rx, daemon=True).start()
        n = H.FS // 10
        t_next = time.monotonic()
        busy_acc, ticks = 0.0, 0
        while self.running:
            t_next += 0.1
            d = t_next - time.monotonic()
            if d > 0:
                time.sleep(d)
            elif d < -1.0:
                t_next = time.monotonic()
            t0 = time.perf_counter()
            rt = time.monotonic()
            with self.lock:
                live = any(st.real and st.addr and rt - st.last_seen <= 15 for st in self.stations.values())
            sp = 1 if (live or self.force1) else int(self.speed)
            self.eff_speed = sp
            try:
                k = 0
                while True:
                    self.simt += 0.1
                    now = self.simt
                    if k == 0:
                        self._commands(now)
                    self._tick(n, now)
                    k += 1
                    if sp == 1 or (sp > 1 and k >= sp) or time.perf_counter() - t0 > 0.085:
                        break
                self.achieved = k
            except Exception as e:
                import traceback
                self.ui_q.put(("log", "INTERNAL ERROR: %s | %s" % (e, traceback.format_exc().splitlines()[-2:])))
            busy_acc += time.perf_counter() - t0
            ticks += 1
            if ticks >= 10:
                self.load = busy_acc / (ticks * 0.1)
                busy_acc, ticks = 0.0, 0
        self.sock.close()

    def _commands(self, now):
        for a in [a for a in getattr(self, "_answers", []) if a[0] <= now]:
            self._answers.remove(a)
            st = self.stations.get(a[1])
            if st and st.engine and a[2] in st.engine.asks:
                st.engine.cmd_answer(a[2], True, now)
                self.log(st.call, "operator clicked Yes (%s)" % a[2].split(":")[0])
        while True:
            try:
                c = self.cmd_q.get_nowait()
            except queue.Empty:
                return
            k = c[0]
            st = self.stations.get(c[1]) if len(c) > 1 else None
            if k == "reply" and st and st.engine:
                st.engine.cmd_send_msg(c[2], c[3], c[4], [], now)
            elif k == "send" and st and st.engine:
                _, frm, dst, size = c
                data = os.urandom(size) if size else b""
                files = [("test_%d.bin" % size, data)] if size else []
                st.engine.cmd_send_msg(dst, "Test from %s" % frm, "Test message from virtual station %s" % frm, files, now)
                self.log(frm, "sending test message to %s (%d bytes attached)" % (dst, size))
            elif k == "rollcall" and st and st.engine:
                calls = [c2 for c2 in st.engine.roster] or [s.call for s in self.stations.values() if s.call != st.call]
                st.engine.cmd_rollcall("Virtual net roll call", calls)
                self.log(st.call, "starting a roll call (%d on roster)" % len(calls))
            elif k == "find" and st and st.engine:
                st.engine.cmd_find(c[2], now)
            elif k == "warm":
                self.warm_up(now)
            elif k == "hfl" and st and st.engine:
                st.engine.cmd_hfl(now)
                self.log(st.call, "HFC? roll call")
            elif k == "callout" and st and st.engine:
                st.engine.cmd_callout(now)
            elif k == "getfile" and st and st.engine:
                st.engine.cmd_get_file(c[2], now)

    def _tick(self, n, now):
        rt = time.monotonic()                          # real stations are on real time
        self.simt = now                                # engines' clocks follow the simulation clock
        with self.lock:
            sts = list(self.stations.values())
        # what each transmitting station puts on the air this tick
        src = {}
        for st in sts:
            if st.real:
                if st.addr and rt - st.last_seen > 15:
                    continue
                if len(st.rxbuf) >= n // 2:
                    m = min(n, len(st.rxbuf))
                    x = np.zeros(n, np.float32)
                    x[:m] = [st.rxbuf.popleft() for _ in range(m)]
                    src[st.call] = x
            elif st.tx is not None:
                a, p = st.tx[0], st.tx[1]
                x = np.zeros(n, np.float32)
                seg = a[p:p + n]
                x[:len(seg)] = seg
                src[st.call] = x
                if self.model.fading != "Off" and len(st.tx) > 2:
                    src[st.call] = (x, st.tx[2], p)        # analytic signal, for fading
        # key-up counter: every time a radio keys up, and how long it's on the air
        for c in src:
            if c not in self._txing:
                self.keyups[c] = self.keyups.get(c, 0) + 1
            self.airtime[c] = self.airtime.get(c, 0.0) + n / H.FS
        self._txing = set(src)
        # what each station hears
        for st in sts:
            if st.real and (not st.addr or rt - st.last_seen > 15):
                continue
            transmitting = (not st.real) and st.tx is not None
            mix = self.rng.normal(0, SIGMA_REF, n).astype(np.float32)
            for call, x in src.items():
                if call == st.call:
                    continue
                s = self.model.snr(self.stations[call], st)
                if s is None:
                    continue
                gain = 10 ** ((min(s, SNR_TOP) - SNR_TOP) / 20)
                if self.model.fading != "Off":
                    x = self._faded(call, st.call, x, n, now)
                elif isinstance(x, tuple):
                    x = x[0]
                mix += x * gain
            if st.call == self.monitor and self.eff_speed == 1:
                self.mon.append(np.zeros(n, np.float32) if transmitting else mix.copy())
            if st.real:
                self._send(st, mix)
            elif not transmitting:
                st.engine.feed(mix, now)
        self.seq += 1
        # advance virtual transmissions, start new ones
        for st in sts:
            if st.real:
                continue
            if st.tx is not None:
                st.tx[1] += n
                if st.tx[1] >= len(st.tx[0]):
                    st.tx = None
                    st.engine.tx_done(now)
            else:
                a = st.engine.poll_tx(now)
                if a is not None:
                    a = np.concatenate([np.zeros(int(0.15 * H.FS), np.float32), a])
                    st.tx = [a, 0]
                    if self.model.fading != "Off":
                        from scipy.signal import hilbert
                        st.tx.append(hilbert(a).astype(np.complex64))

    def _faded(self, a, b, x, n, now):
        """x as heard over the a<->b link with HF fading (two paths, each fading)."""
        key = (min(a, b), max(a, b), self.model.fading)
        lf = self.fade.get(key)
        if lf is None:
            lf = self.fade[key] = LinkFading(self.model.fading, seed=abs(hash(key)) % (2 ** 31))
        g1, g2 = lf.gains(now, n)
        if isinstance(x, tuple):                       # virtual station: full two-path model
            xr, ah, p = x
            seg = ah[p:p + n]
            d = lf.d
            seg2 = ah[max(0, p - d):p - d + n] if p - d >= 0 else np.concatenate(
                [np.zeros(d - p, np.complex64), ah[:max(0, p - d + n)]])
            y = np.zeros(n, np.complex64)
            y[:len(seg)] += g1[:len(seg)] * seg
            y[:len(seg2)] += g2[:len(seg2)] * seg2[:n]
            return np.real(y).astype(np.float32)
        return (x * np.abs(g1 + g2)).astype(np.float32)   # real PC's audio: amplitude fading only


# ------------------------------------------------------------------ GUI
BG, PANEL, FG, DIM, ACC, ENTRY = H.BG, H.PANEL, H.FG, H.DIM, H.ACC, H.ENTRY
GREEN, RED, BLUE, YELLOW = H.GREEN, H.RED, H.BLUE, "#c8b04a"
AMBER = "#d9822b"                   # link: usable but slow (down to HF Courier's Find limit)
LON0, LON1, LAT0, LAT1 = -170.0, -50.0, 22.0, 75.0
FIRST = ["W7", "K7", "N7", "KE7", "KF7", "W6", "K6", "W0", "K0", "W9", "K9", "W8", "K8", "W5", "K5", "W4", "K4",
         "W1", "K1", "W2", "K2", "W3", "K3", "VE3", "VE7", "VA6", "VE5", "VE2", "VO1", "VE9"]


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


class App:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.root = tk.Tk()
        self.root.title(APP + "  (HF Courier " + H.VERSION + ")")
        self.root.configure(bg=BG)
        self.root.geometry("1420x880")
        self.ui_q = queue.Queue()
        self.band = Band(self.ui_q)
        self.map = load_map()
        self.sel = None
        self.procs = {}          # call -> (Popen, udp port, settings path) for open HF Courier windows
        self.drag = None
        self.add_mode = False
        self._style()
        self._build()
        self._load_layout()
        self.band.start()
        self.root.after(200, self._poll)
        self.root.after(1000, self._redraw_loop)
        self.root.protocol("WM_DELETE_WINDOW", self._quit)

    def _style(self):
        s = self.ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=ENTRY, bordercolor=PANEL,
                    lightcolor=PANEL, darkcolor=PANEL, troughcolor=PANEL, font=("Segoe UI", 10))
        s.configure("TButton", background=PANEL, foreground=FG, padding=4)
        s.map("TButton", background=[("active", "#2c3038")])
        s.configure("TEntry", fieldbackground=ENTRY, foreground=FG, insertcolor=FG)
        s.configure("TCombobox", fieldbackground=ENTRY, foreground=FG, background=PANEL, arrowcolor=FG)
        s.map("TCombobox", fieldbackground=[("readonly", ENTRY)], foreground=[("readonly", FG)])
        s.configure("TCheckbutton", background=BG, foreground=FG)
        s.map("TCheckbutton", background=[("active", BG)])
        s.configure("Dim.TLabel", foreground=DIM)
        s.configure("Horizontal.TScale", background="#5a6270", troughcolor="#2a2e35", bordercolor=PANEL,
                    lightcolor="#5a6270", darkcolor="#5a6270")
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=20)
        s.configure("Treeview.Heading", background=ENTRY, foreground=FG)
        s.map("Treeview", background=[("selected", "#33373f")])
        self.root.option_add("*TCombobox*Listbox.background", ENTRY)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)

    # ---------------------------------------------------------- layout
    def _build(self):
        tk, ttk = self.tk, self.ttk
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="Add station (click map)", command=self._add_mode).pack(side="left", padx=2)
        ttk.Button(top, text="Add random...", command=self._add_random).pack(side="left", padx=2)
        ttk.Button(top, text="Load roster CSV...", command=self._load_csv).pack(side="left", padx=2)
        ttk.Button(top, text="Remove all virtual", command=self._remove_all).pack(side="left", padx=2)
        ttk.Button(top, text="All power %d-%d W" % (POWER_MIN, POWER_MAX),
                   command=self._random_power).pack(side="left", padx=2)
        self.load_l = tk.Label(top, text="CPU --", bg=PANEL, fg=FG, font=("Segoe UI", 10, "bold"), padx=8)
        self.load_l.pack(side="right")
        self.count_l = ttk.Label(top, text="")
        self.count_l.pack(side="right", padx=10)
        info = ttk.Frame(self.root, padding=(6, 0))
        info.pack(fill="x")
        ttk.Label(info, style="Dim.TLabel", text=(
            "Real HF Courier PCs: Settings > Audio goes to: LAN test, noise: blank, send to IPs: %s:%d  "
            "(on this PC use 127.0.0.1:%d)" % (local_ip(), BAND_PORT, BAND_PORT))).pack(anchor="w")

        main = ttk.Frame(self.root)
        main.pack(fill="both", expand=True, padx=6, pady=4)
        self.cv = tk.Canvas(main, bg="#0d0f12", highlightthickness=0, width=900, height=600)
        self.cv.pack(side="left", fill="both", expand=True)
        self.cv.bind("<Configure>", lambda e: (self._draw_map(), self._draw_stations()))
        self.cv.bind("<Button-1>", self._click)
        self.cv.bind("<B1-Motion>", self._drag_move)
        self.cv.bind("<ButtonRelease-1>", self._drag_end)

        side = ttk.Frame(main, width=470)
        side.pack(side="left", fill="y", padx=(6, 0))
        side.pack_propagate(False)
        # band model
        bm = ttk.LabelFrame(side, text=" Band ", padding=6)
        bm.pack(fill="x")
        self.mvars = {}
        for r, (k, lab) in enumerate((("band", "Band strength (dB)"), ("loss", "Loss per 1000 km (dB)"),
                                      ("max_range", "Max range (km)"), ("skip_from", "Skip zone from (km)"),
                                      ("skip_to", "Skip zone to (km)"))):
            ttk.Label(bm, text=lab).grid(row=r, column=0, sticky="w")
            v = tk.StringVar(value=str(getattr(self.band.model, k)))
            e = ttk.Entry(bm, textvariable=v, width=8)
            e.grid(row=r, column=1, sticky="w", padx=4, pady=1)
            e.bind("<Return>", lambda ev: self._apply_model())
            self.mvars[k] = v
        ttk.Button(bm, text="Apply", command=self._apply_model).grid(row=0, column=2, rowspan=2, padx=4)
        ttk.Label(bm, text="Conditions").grid(row=5, column=0, sticky="w", pady=(4, 0))
        self.cond_v = tk.StringVar(value=self.band.model.preset)
        cb = ttk.Combobox(bm, textvariable=self.cond_v, state="readonly", width=15,
                          values=list(LIVE_BANDS) + ["Custom"] + list(CONDITIONS))
        cb.grid(row=5, column=1, sticky="w", padx=4, pady=(4, 0))
        cb.bind("<<ComboboxSelected>>", lambda e: self._set_conditions())
        ttk.Button(bm, text="Warm up", command=self._warm).grid(row=5, column=2, sticky="w", padx=4, pady=(4, 0))
        ttk.Label(bm, text="Fading").grid(row=6, column=0, sticky="w", pady=(4, 0))
        self.fade_v = tk.StringVar(value=self.band.model.fading)
        fcb = ttk.Combobox(bm, textvariable=self.fade_v, state="readonly", width=15, values=list(FADING))
        fcb.grid(row=6, column=1, sticky="w", padx=4, pady=(4, 0))
        fcb.bind("<<ComboboxSelected>>", lambda e: self._set_fading())
        self.links_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(bm, text="Show all links", variable=self.links_all,
                        command=lambda: self._draw_stations()).grid(row=3, column=2, sticky="w")
        self.legend_v = tk.BooleanVar(value=True)
        ttk.Checkbutton(bm, text="Legend", variable=self.legend_v,
                        command=lambda: self._draw_stations()).grid(row=4, column=2, sticky="w")
        ttk.Label(bm, text="Speed").grid(row=7, column=0, sticky="w", pady=(4, 0))
        self.speed_v = tk.StringVar(value="1x")
        scb = ttk.Combobox(bm, textvariable=self.speed_v, state="readonly", width=15,
                           values=["1x", "2x", "5x", "10x", "Max"])
        scb.grid(row=7, column=1, sticky="w", padx=4, pady=(4, 0))
        scb.bind("<<ComboboxSelected>>", lambda e: self._set_speed())
        self.speed_l = ttk.Label(bm, text="", style="Dim.TLabel")
        self.speed_l.grid(row=7, column=2, sticky="w", padx=4, pady=(4, 0))
        ttk.Label(bm, text="Key-ups").grid(row=8, column=0, sticky="w", pady=(4, 0))
        self.keyup_l = ttk.Label(bm, text="0")
        self.keyup_l.grid(row=8, column=1, sticky="w", padx=4, pady=(4, 0))
        ttk.Button(bm, text="Reset count", command=self.band.reset_counters).grid(row=8, column=2, sticky="w",
                                                                                  padx=4, pady=(4, 0))
        # station editor
        se = ttk.LabelFrame(side, text=" Selected station ", padding=6)
        se.pack(fill="x", pady=6)
        self.svars = {}
        rows = (("call", "Callsign"), ("power", "Power (W)"), ("noise_s", "Noise floor (S1-S9)"),
                ("status", "Check-in status"), ("licence", "Licence"))
        for r, (k, lab) in enumerate(rows):
            ttk.Label(se, text=lab).grid(row=r, column=0, sticky="w")
            v = tk.StringVar()
            if k == "noise_s":
                w = ttk.Combobox(se, textvariable=v, values=[str(i) for i in range(1, 10)], width=6, state="readonly")
            elif k == "licence":
                w = ttk.Combobox(se, textvariable=v, width=22, state="readonly",
                                 values=["US: " + c for c in H.US_CLASSES] + ["Canada: " + c for c in H.CA_CLASSES])
            else:
                w = ttk.Entry(se, textvariable=v, width=14)
            w.grid(row=r, column=1, sticky="w", padx=4, pady=1)
            self.svars[k] = v
        self.bvars = {}
        for r, (k, lab) in enumerate((("network", "Relay ON"), ("auto_checkin", "Roll calls"),
                                      ("auto_reply", "Auto reply"))):
            v = tk.BooleanVar()
            ttk.Checkbutton(se, text=lab, variable=v).grid(row=r, column=2, sticky="w", padx=6)
            self.bvars[k] = v
        self.sinfo = ttk.Label(se, text="Click a station on the map", style="Dim.TLabel", wraplength=440)
        self.sinfo.grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 2))
        bb = ttk.Frame(se)
        bb.grid(row=6, column=0, columnspan=3, sticky="w")
        ttk.Button(bb, text="Apply", command=self._apply_station).pack(side="left")
        ttk.Button(bb, text="Remove", command=self._remove).pack(side="left", padx=3)
        bb2 = ttk.Frame(se)
        bb2.grid(row=7, column=0, columnspan=3, sticky="w", pady=(3, 0))
        ttk.Button(bb2, text="Test message...", command=self._send_test).pack(side="left")
        ttk.Button(bb2, text="Roll call from here", command=self._rollcall).pack(side="left", padx=3)

        bb3 = ttk.Frame(se)
        bb3.grid(row=8, column=0, columnspan=3, sticky="w", pady=(3, 0))
        self._op_b = ttk.Button(bb3, text="Operate in HF Courier...", command=self._operate)
        self._op_b.pack(side="left")
        self.mkv_b = ttk.Button(bb3, text="Make virtual", command=self._make_virtual)
        self._op_l = ttk.Label(bb3, text="", style="Dim.TLabel")
        self._op_l.pack(side="left", padx=6)
        ttk.Button(bb3, text="Give it a file...", command=self._give_file).pack(side="left")
        ttk.Button(bb3, text="Get file...", command=self._get_file).pack(side="left", padx=3)
        # links
        lf = ttk.LabelFrame(side, text=" Links from selected (double-click to override) ", padding=4)
        lf.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(lf, columns=("call", "km", "snr", "ovr"), show="headings", height=8)
        for c, t, w in (("call", "Station", 90), ("km", "km", 60), ("snr", "SNR dB", 70), ("ovr", "Override", 80)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._override)
        # log
        # monitor: waterfall + speakers for the selected station
        mf = ttk.Frame(self.root, padding=(6, 0))
        mf.pack(fill="x")
        mc = ttk.Frame(mf)
        mc.pack(side="right", fill="y", padx=(6, 0))
        self.mon_l = ttk.Label(mc, text="Hearing at: (select a station)", width=38)
        self.mon_l.pack(anchor="w")
        self.listen = tk.BooleanVar(value=False)
        lrow = ttk.Frame(mc)
        lrow.pack(anchor="w", pady=2)
        ttk.Checkbutton(lrow, text="Listen on speakers", variable=self.listen,
                        command=self._listen_toggle).pack(side="left")
        self.filt_v = tk.StringVar(value="Data 1200-1800")
        ttk.Combobox(lrow, textvariable=self.filt_v, state="readonly", width=14,
                     values=["Data 1200-1800", "Wide 200-3000"]).pack(side="left", padx=4)
        vf = ttk.Frame(mc)
        vf.pack(anchor="w")
        ttk.Label(vf, text="Volume").pack(side="left")
        self.vol = tk.DoubleVar(value=50)
        ttk.Scale(vf, from_=0, to=100, variable=self.vol, length=140).pack(side="left", padx=4)
        ttk.Label(mc, text="Channels: orange = 2 (main, 950-1450 Hz), blue = 1 (350-850 Hz), "
                          "green = 3 and 4 (1550-2050, 2150-2650 Hz)", style="Dim.TLabel").pack(anchor="w")
        ttk.Label(mc, text="Black rows: this station was transmitting", style="Dim.TLabel").pack(anchor="w")
        wfh = ttk.Frame(mf)
        wfh.pack(side="left", fill="x", expand=True)
        self.wf_c = tk.Canvas(wfh, bg="#000000", height=WF_ROWS, highlightthickness=0)
        self.wf_c.pack(fill="x")
        self.wf_lab = tk.Canvas(wfh, bg=BG, height=14, highlightthickness=0)
        self.wf_lab.pack(fill="x")
        self.wf_lab.bind("<Configure>", lambda e: self._wf_scale())
        self.wf = np.zeros((WF_ROWS, WF_BINS), np.float32)
        self.wf_buf = np.zeros(0, np.float32)
        self.wf_img = None
        self.audio_q = deque()
        self.audio_stream = None
        self.agc = 0.02
        self.logt = tk.Text(self.root, height=9, bg=PANEL, fg=FG, relief="flat", font=("Consolas", 9), state="disabled")
        self.logt.pack(fill="x", padx=6, pady=(0, 6))

    # ---------------------------------------------------------- map drawing
    def _xy(self, lat, lon):
        w, h = max(100, self.cv.winfo_width()), max(100, self.cv.winfo_height())
        sx = w / (LON1 - LON0)
        sy = h / (LAT1 - LAT0)
        s = min(sx / 0.62, sy)          # keep shapes about right (cos 52 deg)
        ox = (w - s * 0.62 * (LON1 - LON0)) / 2
        oy = (h - s * (LAT1 - LAT0)) / 2
        return ox + (lon - LON0) * s * 0.62, oy + (LAT1 - lat) * s

    def _latlon(self, x, y):
        w, h = max(100, self.cv.winfo_width()), max(100, self.cv.winfo_height())
        sx = w / (LON1 - LON0)
        sy = h / (LAT1 - LAT0)
        s = min(sx / 0.62, sy)
        ox = (w - s * 0.62 * (LON1 - LON0)) / 2
        oy = (h - s * (LAT1 - LAT0)) / 2
        return LAT1 - (y - oy) / s, LON0 + (x - ox) / (s * 0.62)

    def _draw_map(self):
        cv = self.cv
        cv.delete("map")
        for lat in range(30, 75, 10):
            a, b = self._xy(lat, LON0), self._xy(lat, LON1)
            cv.create_line(*a, *b, fill="#161a20", tags="map")
        for lon in range(-160, -49, 20):
            a, b = self._xy(LAT0, lon), self._xy(LAT1, lon)
            cv.create_line(*a, *b, fill="#161a20", tags="map")
        for cc, name, rings in self.map:
            fill = "#1d2128" if cc in ("US", "CA") else "#14171c"
            for ring in rings:
                pts = []
                for lon, lat in ring:
                    pts.extend(self._xy(lat, lon))
                if len(pts) >= 6:
                    cv.create_polygon(pts, fill=fill, outline="#3a414c", width=1, tags="map")
        cv.tag_lower("map")

    def _redraw_loop(self):
        self._draw_stations()
        self.root.after(500, self._redraw_loop)

    def _draw_stations(self):
        cv = self.cv
        cv.delete("st")
        with self.band.lock:
            sts = list(self.band.stations.values())
        m = self.band.model
        sel = self.band.stations.get(self.sel)
        pairs = []
        if self.links_all.get():
            for i, a in enumerate(sts):
                for b in sts[i + 1:]:
                    pairs.append((a, b))
        elif sel is not None:
            pairs = [(sel, b) for b in sts if b is not sel]
        for a, b in pairs:
            if a.lat is None or b.lat is None:
                continue
            s = min(v for v in (m.snr(a, b), m.snr(b, a)) if v is not None) if (
                m.snr(a, b) is not None or m.snr(b, a) is not None) else None
            if s is None:
                continue
            col = GREEN if s >= 10 else (YELLOW if s >= 0 else (AMBER if s >= H.REACH_SNR else RED))
            cv.create_line(*self._xy(a.lat, a.lon), *self._xy(b.lat, b.lon), fill=col,
                           width=1 if self.links_all.get() else 2, tags="st",
                           dash=() if s >= H.REACH_SNR else (3, 3))
        now = time.monotonic()
        for st in sts:
            if st.lat is None:
                continue
            x, y = self._xy(st.lat, st.lon)
            tx = (st.tx is not None) if not st.real else (len(st.rxbuf) > 0)
            col = ACC if st.real else BLUE
            r = 7 if st.real else 5
            if st.real and (not st.addr or now - st.last_seen > 15):
                col = DIM
            cv.create_oval(x - r, y - r, x + r, y + r, fill=RED if tx else col,
                           outline="white" if st.call == self.sel else "", width=2, tags=("st", "s:" + st.call))
            cv.create_text(x + 8, y - 8, text=st.call, fill=FG if st.call == self.sel else DIM, anchor="w",
                           font=("Segoe UI", 8), tags=("st", "s:" + st.call))
        self._legend(cv)
        # unplaced real stations, top-left
        y0 = 14
        for st in sts:
            if st.lat is None:
                cv.create_oval(8, y0 - 6, 20, y0 + 6, fill=ACC, outline="", tags=("st", "s:" + st.call))
                cv.create_text(26, y0, text=st.call + "  (drag me to my location)", fill=ACC, anchor="w",
                               font=("Segoe UI", 9, "bold"), tags=("st", "s:" + st.call))
                y0 += 20

    def _legend(self, cv):
        """What the colors mean (bottom-left of the map)."""
        if not self.legend_v.get():
            return
        h = max(100, cv.winfo_height())
        rows = [("line", GREEN, "+10 dB or better: fast"),
                ("line", YELLOW, "0 to +10 dB: medium speed"),
                ("line", AMBER, "%+.0f to 0 dB: slow, Find uses it" % H.REACH_SNR),
                ("dash", RED, "below %+.0f dB: marginal, Find skips it" % H.REACH_SNR),
                ("dot", BLUE, "virtual station"),
                ("dot", ACC, "HF Courier window / real PC"),
                ("dot", DIM, "offline (Make virtual)"),
                ("dot", RED, "transmitting now")]
        x0, y0 = 8, h - 8 - 16 * len(rows) - 22
        cv.create_rectangle(x0, y0, x0 + 236, h - 8, fill=PANEL, outline=DIM, tags="st")
        cv.create_text(x0 + 8, y0 + 10, text="Links (weaker direction) / stations", fill=FG, anchor="w",
                       font=("Segoe UI", 8, "bold"), tags="st")
        for i, (kind, col, txt) in enumerate(rows):
            y = y0 + 28 + 16 * i
            if kind == "dot":
                cv.create_oval(x0 + 14, y - 5, x0 + 24, y + 5, fill=col, outline="", tags="st")
            else:
                cv.create_line(x0 + 8, y, x0 + 30, y, fill=col, width=2, tags="st",
                               dash=(3, 3) if kind == "dash" else ())
            cv.create_text(x0 + 38, y, text=txt, fill=FG, anchor="w", font=("Segoe UI", 8), tags="st")

    # ---------------------------------------------------------- map interaction
    def _hit(self, x, y):
        for item in self.cv.find_overlapping(x - 6, y - 6, x + 6, y + 6):
            for t in self.cv.gettags(item):
                if t.startswith("s:"):
                    return t[2:]
        return None

    def _click(self, e):
        c = self._hit(e.x, e.y)
        if self.add_mode and c is None:
            self.add_mode = False
            self.cv.configure(cursor="")
            lat, lon = self._latlon(e.x, e.y)
            self._new_virtual(lat, lon)
            return
        if c:
            self.sel = c
            self.drag = c
            self._show_station()

    def _drag_move(self, e):
        if self.drag:
            lat, lon = self._latlon(e.x, e.y)
            st = self.band.stations.get(self.drag)
            if st:
                st.lat, st.lon = max(LAT0, min(LAT1, lat)), max(LON0, min(LON1, lon))
                self._draw_stations()

    def _drag_end(self, e):
        if self.drag:
            self.drag = None
            self._show_station()
            self._save_layout()

    def _add_mode(self):
        st = self._virtuals()
        if len(st) >= MAX_VIRTUAL:
            self.write("Limit is %d virtual stations." % MAX_VIRTUAL)
            return
        self.add_mode = True
        self.cv.configure(cursor="crosshair")
        self.write("Click on the map where the new station is.")

    def _virtuals(self):
        return [s for s in self.band.stations.values() if not s.real]

    def _new_call(self):
        while True:
            c = random.choice(FIRST) + random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + \
                "".join(random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(2))
            if c not in self.band.stations:
                return c

    def _new_virtual(self, lat, lon, call=None, **kw):
        if len(self._virtuals()) >= MAX_VIRTUAL:
            return None
        st = Station(call or self._new_call(), lat, lon, **kw)
        if self.band.add(st):
            self.sel = st.call
            self._show_station()
            self._save_layout()
            return st
        return None

    def _random_power(self):
        n = 0
        with self.band.lock:
            for st in self.band.stations.values():
                if not st.real:
                    st.power = float(random.randint(POWER_MIN, POWER_MAX))
                    n += 1
        self.write("Set %d virtual stations to a random %d-%d W." % (n, POWER_MIN, POWER_MAX))
        self._show_station()
        self._draw_stations()

    def _add_random(self):
        from tkinter import simpledialog
        room = MAX_VIRTUAL - len(self._virtuals())
        n = simpledialog.askinteger("Add random stations", "How many? (room for %d more; %d recommended total on PC1)"
                                    % (room, DEFAULT_VIRTUAL), initialvalue=min(room, max(0, DEFAULT_VIRTUAL - len(self._virtuals()))),
                                    minvalue=1, maxvalue=max(1, room), parent=self.root)
        if not n:
            return
        land = [(r, cc) for cc, _, rings in self.map if cc in ("US", "CA") for r in rings]
        for _ in range(n):
            for _try in range(200):
                lat, lon = random.uniform(26, 55), random.uniform(-124, -66)
                if any(cc for r, cc in land if _inside(lon, lat, r)):
                    break
            self._new_virtual(lat, lon, noise_s=random.choice([2, 3, 4, 4, 5, 6]))
        self.write("Added %d random stations." % n)

    def _load_csv(self):
        from tkinter import filedialog, simpledialog
        p = filedialog.askopenfilename(title="Roster CSV (uses Callsign and GRID6)", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            g = H.parse_roster_csv(p)
        except Exception as e:
            self.write("Could not read %s: %s" % (p, e))
            return
        regions = sorted({d.get("region") for d in g if d.get("region")})
        which = ""
        if regions:
            which = simpledialog.askstring("Region", "Which region? (%s, or ALL)" % ", ".join(regions),
                                           initialvalue=regions[0], parent=self.root) or ""
        if which.strip().upper() != "ALL" and which.strip():
            g = [d for d in g if d.get("region", "").upper() == which.strip().upper()]
        added = skipped = 0
        for d in g:
            if len(self._virtuals()) >= MAX_VIRTUAL:
                break
            pos = grid_to_latlon(d.get("grid", ""))
            st = self.band.stations.get(d["call"])
            if st is not None:                       # real station already here: just place it
                if pos and st.lat is None:
                    st.lat, st.lon = pos
                continue
            if not pos:
                skipped += 1
                continue
            if self._new_virtual(pos[0], pos[1], call=d["call"], name=d.get("name", ""), region=d.get("region", "")):
                added += 1
        self.write("Added %d stations from the roster%s%s." % (
            added, (" (%d without a grid square skipped)" % skipped) if skipped else "",
            ("; limit of %d virtual stations reached" % MAX_VIRTUAL) if len(self._virtuals()) >= MAX_VIRTUAL else ""))

    def _remove_all(self):
        for st in self._virtuals():
            self.band.remove(st.call)
        self.sel = None
        self._show_station()
        self._save_layout()

    def _offline(self, st):
        return st.real and (not st.addr or time.monotonic() - st.last_seen > 15) and st.call not in self.procs

    def _make_virtual(self):
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None or not self._offline(st):
            return
        if st.lat is None:
            self.write("Drag %s to its place on the map first." % st.call)
            return
        self.band.release_real(st.call)
        self.write("%s is a virtual station again." % st.call)
        self._show_station()
        self._draw_stations()

    def _remove(self):
        if self.sel:
            self.band.remove(self.sel)
            self.sel = None
            self._show_station()
            self._save_layout()

    # ---------------------------------------------------------- editors
    def _set_fading(self):
        self.band.model.fading = self.fade_v.get()
        self.write("Fading: %s%s" % (self.band.model.fading, "" if self.band.model.fading == "Off" else
                                      " (%.1f ms between paths, %.1f Hz Doppler spread)" % (
                                          FADING[self.band.model.fading][0] * 1000, FADING[self.band.model.fading][1])))
        self._save_layout()

    # ---------------------------------------------------------- live band conditions (HamQSL)
    def _live_start(self):
        if getattr(self, "_live_job", None):
            self.root.after_cancel(self._live_job)
        self._live_job = None
        self._live_fetch()

    def _live_fetch(self):
        def go():
            try:
                self.ui_q.put(("live", fetch_live()))
            except Exception as e:
                self.ui_q.put(("live", e))
        threading.Thread(target=go, daemon=True).start()
        self._live_job = self.root.after(30 * 60 * 1000, self._live_fetch)      # every 30 min

    def _live_apply(self, data=None):
        m = self.band.model
        if not m.live:
            return
        if isinstance(data, Exception):
            self.write("Live conditions: couldn't reach HamQSL.com (%s); will try again in 30 min." % data)
            if getattr(self, "_live_data", None) is None:     # nothing yet: typical conditions for the hour
                self._live_data = dict(bands={}, k=None, sfi=None)
            data = None
        if data is not None:
            self._live_data = data
        data = getattr(self, "_live_data", None)
        if data is None:
            return
        preset, off, fade, txt = live_conditions(m.live, data)
        changed = (preset, off, fade) != (m.preset, m.offset, m.fading)
        m.preset, m.offset, m.fading = preset, off, fade
        self.fade_v.set(fade)
        if changed:
            self.write("Live conditions - " + txt)
            self._save_layout()
            self._warm()
            self._draw_stations()
        if not getattr(self, "_live_tick", None):            # day/night can change between fetches
            def tick():
                self._live_tick = self.root.after(10 * 60 * 1000, tick)
                self._live_apply()
            self._live_tick = self.root.after(10 * 60 * 1000, tick)

    def _set_conditions(self):
        choice = self.cond_v.get()
        if choice in LIVE_BANDS:
            self.band.model.live = choice
            self.write("%s: following the current band conditions from HamQSL.com (N0NBH)..." % choice)
            self._live_start()
            return
        self.band.model.live = None
        self.band.model.offset = 0.0
        self.band.model.preset = choice
        if self.band.model.preset in COND_FADING:          # each band/time has its typical fading
            self.fade_v.set(COND_FADING[self.band.model.preset])
            self._set_fading()
        self.write("Conditions: %s%s" % (self.band.model.preset, "" if self.band.model.preset in CONDITIONS
                                          else " (band strength / loss / range / skip numbers)"))
        self._save_layout()
        self._warm()
        self._draw_stations()

    def _warm(self):
        self.band.cmd_q.put(("warm",))

    def _apply_model(self):
        try:
            for k, v in self.mvars.items():
                setattr(self.band.model, k, float(v.get()))
        except ValueError:
            self.write("Band settings must be numbers.")
            return
        self._show_station()
        self._save_layout()

    def _show_station(self):
        st = self.band.stations.get(self.sel) if self.sel else None
        if self.band.monitor != (st.call if st else None):
            self.band.monitor = st.call if st else None
            self.band.mon.clear()
            self.wf[:] = 0
            self.mon_l.configure(text="Hearing at: %s" % (st.call if st else "(select a station)"))
        self.tree.delete(*self.tree.get_children())
        if st is None:
            self.sinfo.configure(text="Click a station on the map")
            return
        self.svars["call"].set(st.call)
        self.svars["power"].set("%g" % st.power)
        self.svars["noise_s"].set(str(st.noise_s))
        self.svars["status"].set(st.status)
        self.svars["licence"].set(("Canada: " if st.country() == "CA" else "US: ") + st.licence)
        for k, v in self.bvars.items():
            v.set(bool(getattr(st, k)))
        if st.real:
            age = time.monotonic() - st.last_seen
            if st.call in self.procs:
                txt = "Operated in an HF Courier window on this PC (%s)" % ("online" if age < 15 else "starting...")
            else:
                txt = "REAL HF Courier station at %s  (%s)" % ("%s:%d" % st.addr if st.addr else "?",
                                                            "online" if age < 15 else "not heard for %.0f s" % age)
            if self._offline(st):
                txt += "\nOffline: click 'Make virtual' to have the simulator run it again."
            if st.noise_warn:
                txt += "\nThis PC has its own LAN noise set (%s). Set it to blank so this band controls the noise." % st.noise_warn
        else:
            txt = "Virtual  %s %s  state: %s  messages received: %d" % (st.name, st.region, st.state, st.inbox)
            if st.licence == "Basic only":
                txt += "\nCanadian Basic only: listens, but may not transmit on HF (so can't check in or relay)"
        if st.lat is not None:
            txt += "\n%.2f, %.2f" % (st.lat, st.lon)
        self.sinfo.configure(text=txt)
        m = self.band.model
        rows = []
        for o in self.band.stations.values():
            if o is st:
                continue
            d = km((st.lat, st.lon), (o.lat, o.lon)) if st.lat is not None and o.lat is not None else None
            s = m.snr(st, o)
            k = Model.key(st.call, o.call)
            ovr = ("none" if m.overrides[k] is None else "%g" % m.overrides[k]) if k in m.overrides else ""
            rows.append((s if s is not None else -999, o.call, d, s, ovr))
        for _, call, d, s, ovr in sorted(rows, reverse=True):
            self.tree.insert("", "end", iid=call, values=(call, "%.0f" % d if d is not None else "-",
                                                         "%+.0f" % s if s is not None else "no path", ovr))

    def _apply_station(self):
        if not self.sel:
            return
        try:
            ch = dict(power=float(self.svars["power"].get()), noise_s=int(self.svars["noise_s"].get()),
                      status=self.svars["status"].get().strip(),
                      licence=self.svars["licence"].get().split(": ", 1)[-1] or "General")
        except ValueError:
            self.write("Power and noise floor must be numbers.")
            return
        st = self.band.stations.get(self.sel)
        if st and not st.real:
            c = H.valid_call(self.svars["call"].get())
            if c and c != self.sel:
                ch["call"] = c
            for k, v in self.bvars.items():
                ch[k] = bool(v.get())
        self.band.apply(self.sel, ch)
        if "call" in ch:
            self.sel = ch["call"]
        self._show_station()
        self._save_layout()

    def _override(self, e):
        from tkinter import simpledialog
        item = self.tree.focus()
        if not item or not self.sel:
            return
        v = simpledialog.askstring("Link %s - %s" % (self.sel, item),
                                   "SNR in dB for this link (both directions),\n'none' = they can't hear each other,"
                                   "\nblank = use the map model:", parent=self.root)
        if v is None:
            return
        k = Model.key(self.sel, item)
        v = v.strip().lower()
        if v == "":
            self.band.model.overrides.pop(k, None)
        elif v == "none":
            self.band.model.overrides[k] = None
        else:
            try:
                self.band.model.overrides[k] = float(v)
            except ValueError:
                return
        self._show_station()
        self._save_layout()

    def _send_test(self):
        from tkinter import simpledialog
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None or st.real:
            self.write("Select a virtual station first (it will be the sender).")
            return
        dst = simpledialog.askstring("Send test message", "From %s to which callsign?" % st.call, parent=self.root)
        dst = H.valid_call(dst or "")
        if not dst:
            return
        size = simpledialog.askinteger("Attachment", "Attachment size in bytes (0 = text only)", initialvalue=2000,
                                       minvalue=0, maxvalue=200000, parent=self.root)
        if size is None:
            return
        self.band.cmd_q.put(("send", st.call, dst, size))

    # ---------------------------------------------------------- full HF Courier windows
    def _free_port(self):
        used = {v[1] for v in self.procs.values()}
        for port in range(47100, 47300):
            if port in used:
                continue
            t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                t.bind(("", port))
                return port
            except OSError:
                continue
            finally:
                t.close()
        return None

    def _operate(self):
        """Open the real HF Courier program as the selected map station: every HF Courier function
        (Connect, compose with attachments, Find, Roll Call, Outbox, EMERGENCY, Network, roster,
        Settings...) works on the simulated band. Closing the window makes it virtual again."""
        from tkinter import messagebox
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None:
            self.write("Select a station on the map first.")
            return
        if st.call in self.procs:
            messagebox.showinfo("Already open", "%s already has an HF Courier window open (check the taskbar)."
                                % st.call, parent=self.root)
            return
        if st.real:
            self.write("%s is a real HF Courier PC; operate it from that PC." % st.call)
            return
        if len(self.procs) >= MAX_WINDOWS:
            messagebox.showwarning("Too many windows", "%d HF Courier windows are already open. Close one first "
                                   "(each is a full HF Courier and uses CPU)." % MAX_WINDOWS, parent=self.root)
            return
        port = self._free_port()
        if port is None:
            self.write("No free UDP port (47100-47299) for another HF Courier window.")
            return
        home = os.path.join(SIM_HOME, st.call)
        os.makedirs(home, exist_ok=True)
        path = os.path.join(home, ".hfcourier.json")
        cfg = {}
        try:
            with open(path) as f:
                cfg = json.load(f)
        except Exception:
            pass
        c = st.country()
        cfg.update(call=st.call, sim_lock=True, audio_mode="lan", net_peers="127.0.0.1:%d" % self.band.port, net_port=port,
                   net_snr="", network=st.network, auto_checkin=st.auto_checkin,
                   checkin_text=st.status[:H.CHECKIN_TEXT_MAX], country=c, license_class=st.licence,
                   lic_ok="%s|%s" % (st.call, c), auto_setup_done=True, ptt_ok=True,
                   flrig_autostart=False, rx_dir=os.path.join(home, "received"),
                   lan_band=self.band.model.band_label(), js8_enabled=False,
                   heard_seed=self.band.seed_for(st.call),
                   group=[dict(call=x.call, name=x.name, region=x.region,
                               grid=latlon_to_grid(x.lat, x.lon) if x.lat is not None else "")
                          for x in sorted(self.band.stations.values(), key=lambda x: x.call)])
        if not cfg.get("sim_wf"):           # waterfall on (Low power off) unless changed in the window
            cfg["low_power"], cfg["sim_wf"] = False, True
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        try:
            proc = subprocess.Popen([sys.executable, "-c", _BOOT, HERE, path], cwd=home)
        except OSError as e:
            self.write("Could not start HF Courier: %s" % e)
            return
        self.procs[st.call] = (proc, port, path)
        self.write("Opening HF Courier as %s (settings and received files in %s). It takes over %s on the map; "
                   "close the window to make it virtual again." % (st.call, home, st.call))

    def _check_procs(self):
        for call, (proc, port, path) in list(self.procs.items()):
            if proc.poll() is None:
                continue
            del self.procs[call]
            st = self.band.stations.get(call)
            if st is not None:
                try:                    # keep what was changed in the HF Courier window
                    with open(path) as f:
                        cfg = json.load(f)
                    st.network = bool(cfg.get("network", st.network))
                    st.auto_checkin = bool(cfg.get("auto_checkin", st.auto_checkin))
                    st.status = cfg.get("checkin_text", st.status) or st.status
                    if cfg.get("license_class") in H.US_CLASSES + H.CA_CLASSES:
                        st.licence = cfg["license_class"]
                except Exception:
                    pass
            self.band.release_real(call)
            if self.sel == call:
                self._show_station()

    # ---------------------------------------------------------- monitor (waterfall + speakers)
    def _wf_scale(self):
        c = self.wf_lab
        c.delete("all")
        w = max(100, c.winfo_width())
        for f in range(0, int(WF_FMAX) + 1, 500):
            x = f / WF_FMAX * w
            c.create_text(min(max(x, 14), w - 16), 7, text="%d" % f, fill=DIM, font=("Segoe UI", 8))

    def _monitor_poll(self):
        blocks = []
        while self.band.mon:
            try:
                blocks.append(self.band.mon.popleft())
            except IndexError:
                break
        if not blocks:
            return
        x = np.concatenate(blocks)
        # waterfall rows (1024-point FFT, 0-3000 Hz)
        self.wf_buf = np.concatenate([self.wf_buf, x])
        rows = []
        while len(self.wf_buf) >= 1024:
            seg, self.wf_buf = self.wf_buf[:1024], self.wf_buf[1024:]
            S = np.abs(np.fft.rfft(seg * np.hanning(1024)))[:WF_BINS]
            rows.append(20 * np.log10(S + 1e-9))
        if rows:
            r = np.maximum(np.array(rows, np.float32)[::-1], -180)
            self.wf = np.vstack([r, self.wf])[:WF_ROWS]
            self._draw_wf()
        # speakers: receive filter + AGC like a radio, then 8 kHz -> 48 kHz
        if self.listen.get() and self.audio_stream is not None:
            from scipy.signal import butter, sosfilt, sosfilt_zi
            want = self.filt_v.get()
            if getattr(self, "_filt_kind", None) != want:
                lo, hi = (1200, 1800) if want.startswith("Data") else (200, 3000)
                self._sos = butter(4, [lo, hi], btype="band", fs=H.FS, output="sos")
                self._zi = sosfilt_zi(self._sos) * 0.0
                self._filt_kind = want
            y, self._zi = sosfilt(self._sos, x, zi=self._zi)
            rms = float(np.sqrt(np.mean(y ** 2)) + 1e-7)
            # noise floor: follows quiet moments quickly, rises only slowly
            self.nfl = rms if rms < getattr(self, "nfl", 1e9) else self.nfl * 1.01
            level = max(rms, 2.5 * self.nfl)        # hiss plays well below signals, never pumped up
            self.agc = level if level > self.agc else 0.92 * self.agc + 0.08 * level   # fast attack, slow release
            y = y / self.agc * 0.15 * (self.vol.get() / 50.0)
            y = np.tanh(y).astype(np.float32)
            y = np.repeat(y, 6)                       # 8000 -> 48000 Hz
            y = np.convolve(y, np.ones(6, np.float32) / 6, mode="same").astype(np.float32)
            if sum(len(a) for a in self.audio_q) < 48000:     # keep latency under 1 s
                self.audio_q.append(y)

    def _draw_wf(self):
        w = max(256, self.wf_c.winfo_width())
        a = self.wf
        live = a[a > -150]               # rows of silence (station transmitting / not started) stay black
        lo = np.percentile(live, 20) if live.size else 0
        v = np.clip((a - lo) / 30.0, 0, 1)
        v[a <= -150] = 0
        r = (np.clip(v * 2 - 0.6, 0, 1) * 230).astype(np.uint8)
        g = (np.clip(v * 1.6 - 0.3, 0, 1) * 180).astype(np.uint8)
        b = (np.clip(v * 1.5, 0, 0.6) * 160).astype(np.uint8)
        img = np.stack([r, g, b], -1)
        marks = []
        for c, off in H.CH_OFF.items():
            col = (208, 138, 46) if c == 2 else (70, 140, 230) if c == 1 else (70, 170, 90)
            marks += [(H.MAIN_HZ + off - 250, col), (H.MAIN_HZ + off + 250, col)]
        for f, col in marks:
            img[:, int(f / WF_FMAX * WF_BINS)] = col
        img = np.ascontiguousarray(img[:, (np.arange(w) * WF_BINS) // w])
        h, ww = img.shape[:2]
        self.wf_img = self.tk.PhotoImage(data=b"P6 %d %d 255\n" % (ww, h) + img.tobytes(), format="PPM")
        self.wf_c.delete("all")
        self.wf_c.create_image(0, 0, anchor="nw", image=self.wf_img)

    def _listen_toggle(self):
        if self.listen.get():
            try:
                import sounddevice as sd
            except Exception as e:
                self.write("Can't play audio: %s" % e)
                self.listen.set(False)
                return

            def cb(out, frames, t, status):
                buf = np.zeros(frames, np.float32)
                i = 0
                while i < frames and self.audio_q:
                    a = self.audio_q[0]
                    m = min(frames - i, len(a))
                    buf[i:i + m] = a[:m]
                    if m == len(a):
                        self.audio_q.popleft()
                    else:
                        self.audio_q[0] = a[m:]
                    i += m
                out[:, 0] = buf
            try:
                self.audio_stream = sd.OutputStream(samplerate=48000, channels=1, dtype="float32",
                                                    blocksize=2400, callback=cb)
                self.audio_stream.start()
                self.write("Listening on the default speakers to what %s hears." % (self.band.monitor or "?"))
            except Exception as e:
                self.write("Can't open the speakers: %s" % e)
                self.listen.set(False)
                self.audio_stream = None
        else:
            if self.audio_stream is not None:
                try:
                    self.audio_stream.stop()
                    self.audio_stream.close()
                except Exception:
                    pass
            self.audio_stream = None
            self.audio_q.clear()

    def _give_file(self):
        """Copy a file into the selected station's Received files (so it can offer it to Get file)."""
        from tkinter import filedialog
        import shutil
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None:
            self.write("Select a station first.")
            return
        p = filedialog.askopenfilename(title="File for %s's Received files" % st.call, parent=self.root)
        if not p:
            return
        d = os.path.join(SIM_HOME, st.call, "received")
        os.makedirs(d, exist_ok=True)
        shutil.copy2(p, d)
        self.write("%s now has %s in its Received files" % (st.call, os.path.basename(p)))

    def _get_file(self):
        from tkinter import simpledialog
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None or st.real:
            self.write("Select a virtual station (or use Get file in its HF Courier window).")
            return
        name = simpledialog.askstring("Get file", "File name to ask the net for:", parent=self.root)
        if name and name.strip():
            self.band.cmd_q.put(("getfile", st.call, name.strip()))
            self.log_get = name

    def _rollcall(self):
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None or st.real:
            self.write("Select a virtual station to act as net control.")
            return
        self.band.cmd_q.put(("rollcall", st.call))

    # ---------------------------------------------------------- misc
    def write(self, text):
        self.ui_q.put(("log", "%s  %s" % (time.strftime("%H:%M:%S"), text)))

    def _poll(self):
        try:
            while True:
                k, v = self.ui_q.get_nowait()
                if k == "log":
                    try:
                        d = os.path.join(os.path.expanduser("~"), "HFCourier", "virtual_net", "logs")
                        os.makedirs(d, exist_ok=True)
                        with open(os.path.join(d, time.strftime("%Y-%m-%d") + ".txt"), "a", encoding="utf-8") as f:
                            f.write(v + "\n")
                    except OSError:
                        pass
                    self.logt.configure(state="normal")
                    self.logt.insert("end", v + "\n")
                    self.logt.see("end")
                    if int(self.logt.index("end").split(".")[0]) > 800:
                        self.logt.delete("1.0", "200.0")
                    self.logt.configure(state="disabled")
                elif k == "error":
                    self.write(v)
                elif k == "live":
                    self._live_apply(v)
                elif k == "new_real":
                    self._save_layout_soon = True
        except queue.Empty:
            pass
        b = self.band
        b.force1 = bool(self.procs)
        want = b.speed
        if b.eff_speed != want and (b.force1 or b.eff_speed == 1) and want != 1:
            self.speed_l.configure(text="1x: real HF Courier station on the air")
        elif want == 0:
            self.speed_l.configure(text="running %dx" % getattr(b, "achieved", 1))
        elif want > 1 and getattr(b, "achieved", want) < want:
            self.speed_l.configure(text="PC keeps up %dx" % b.achieved)
        else:
            self.speed_l.configure(text="")
        ku, at = sum(b.keyups.values()), sum(b.airtime.values())
        self.keyup_l.configure(text="%d   (on the air %d:%02d, sim time %s)" % (
            ku, at // 60, at % 60, time.strftime("%H:%M", time.localtime(b.sim_wall()))))
        load = self.band.load
        col = GREEN if load < 0.5 else (YELLOW if load < 0.8 else RED)
        self.load_l.configure(text="CPU %3.0f%%" % (load * 100), bg=col, fg=BG)
        nv = len(self._virtuals())
        nr = len([s for s in self.band.stations.values() if s.real])
        self.count_l.configure(text="%d virtual (max %d, %d recommended on PC1)   %d real" % (
            nv, MAX_VIRTUAL, DEFAULT_VIRTUAL, nr))
        if self.sel and int(time.time()) % 2 == 0:
            st = self.band.stations.get(self.sel)
            if st and not st.real:
                self.sinfo.configure(text="Virtual  %s %s  state: %s  messages received: %d" % (
                    st.name, st.region, st.state, st.inbox)
                    + "\nkeyed up %d times, %.0f s on the air" % (self.band.keyups.get(st.call, 0),
                                                                 self.band.airtime.get(st.call, 0.0))
                    + ("\nCanadian Basic only: listens, but may not transmit on HF (so can't check in or relay)"
                       if st.licence == "Basic only" else "")
                    + ("\n%.2f, %.2f" % (st.lat, st.lon) if st.lat else ""))
        self._check_procs()
        self._monitor_poll()
        self._monitor_note()
        self.root.after(250, self._poll)

    def _set_speed(self):
        v = self.speed_v.get()
        self.band.speed = 0 if v == "Max" else int(v.rstrip("x"))

    def _monitor_note(self):
        st = self.band.stations.get(self.sel) if self.sel else None
        if st is None:
            txt = "Hearing at: (select a station)"
        elif st.real and (not st.addr or time.monotonic() - st.last_seen > 15):
            txt = "%s is offline - nothing to hear" % st.call
        elif (not st.real and st.tx is not None) or (st.real and len(st.rxbuf) > 0):
            txt = "%s is transmitting (receiver muted)" % st.call
        else:
            txt = "Hearing at: %s" % st.call
        if self.band.eff_speed != 1:
            txt += "   (speaker off above 1x)"
        if self.mon_l.cget("text") != txt:
            self.mon_l.configure(text=txt)
        show = st is not None and self._offline(st)
        if show and not self.mkv_b.winfo_ismapped():
            self._op_l.pack_forget()
            self.mkv_b.pack(side="left", padx=(4, 0), after=self._op_b)
        elif not show and self.mkv_b.winfo_ismapped():
            self.mkv_b.pack_forget()
            self._op_l.pack(side="left", padx=6)

    def _save_layout(self):
        m = self.band.model
        d = dict(model=dict(band=m.band, loss=m.loss, max_range=m.max_range, skip_from=m.skip_from,
                            skip_to=m.skip_to, overrides=m.overrides, preset=m.preset, fading=m.fading,
                            live=m.live),
                 stations=[dict(s.to_json(), real=False) if (s.call in self.procs or _sim_home_of(s.call))
                           else s.to_json() for s in self.band.stations.values()])
        try:
            with open(LAYOUT, "w") as f:
                json.dump(d, f, indent=1)
        except OSError:
            pass

    def _load_layout(self):
        try:
            d = json.load(open(LAYOUT))
        except Exception:
            self.write("New virtual net: use 'Add random...' or 'Load roster CSV...' to add stations.")
            self.band.model.live = "Live 40m"
            self.cond_v.set("Live 40m")
            self._live_start()
            return
        m = d.get("model", {})
        for k in ("band", "loss", "max_range", "skip_from", "skip_to"):
            if k in m:
                setattr(self.band.model, k, float(m[k]))
                self.mvars[k].set(str(m[k]))
        self.band.model.overrides = m.get("overrides", {})
        self.band.model.preset = m.get("preset", "Custom") if m.get("preset", "Custom") in CONDITIONS else "Custom"
        self.band.model.fading = m.get("fading", "Off") if m.get("fading") in FADING else "Off"
        self.fade_v.set(self.band.model.fading)
        if m.get("live") in LIVE_BANDS or "live" not in m:      # older layouts: start following live conditions
            self.band.model.live = m.get("live") if m.get("live") in LIVE_BANDS else "Live 40m"
            self.cond_v.set(self.band.model.live)
            self._live_start()
        self.cond_v.set(self.band.model.preset)
        n = 0
        for s in d.get("stations", []):
            if s.get("real") and _sim_home_of(s.get("call", "")):
                s = dict(s, real=False)      # was opened in an HF Courier window here: virtual again
            st = Station(**s)
            if st.real:
                self.band.stations[st.call] = st       # position remembered; goes online when it says hello
            elif n < MAX_VIRTUAL:
                self.band.add(st)
                n += 1
        self.write("Loaded %d virtual stations from last time." % n)
        self._warm()

    def _quit(self):
        self.listen.set(False)
        self._listen_toggle()
        self._save_layout()                 # (stations open in HF Courier windows are saved as virtual)
        for proc, port, path in self.procs.values():
            try:
                proc.terminate()
            except Exception:
                pass
        self.band.running = False
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def _inside(x, y, ring):
    c = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            c = not c
        j = i
    return c


if __name__ == "__main__":
    App().run()
