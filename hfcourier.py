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
HF Courier - an open HF emcomm file-sharing network: messages and files relayed station to station over HF SSB.

  * Four 500 Hz channels inside 300-2700 Hz: 600, 1200 (main / calling), 1800, 2400 Hz centers
  * Eight speed levels (HF1..HF8) that adapt automatically to conditions
      HF1  16-MFSK  31.25 baud, rate 1/2   (most robust, works well below the noise)
      HF2   8-MFSK  62.5  baud, rate 1/2
      HF3   8-MFSK  62.5  baud, rate 3/4
      HF4-HF8  16-carrier OFDM, 27.8 baud, pilot-aided coherent detection (pilot every
               4th symbol), QPSK / 16QAM / 64QAM
  * Every frame: a preamble whose pattern names the frame format, then ONE block coded
    with a K=7 convolutional code (soft-decision Viterbi) and interleaved over its whole
    length - header fields and data together, so a short fade can't take out the header.
    A failed block is kept and combined with its repeat.
    Every 98-byte chunk has its own CRC, and ACKs list the good chunks, so only
    damaged chunks are sent again (selective repeat)
  * ARQ adapts speed from measured SNR and from how many chunks got through
  * Emcomm use (no CQ): Roll Call with parallel check-ins (7 at a time), network
    relaying with Find (SNR-based path choice), group roster CSV import,
    unconnected broadcasts, connected chat, file transfer, automatic station ID
  * PTT through flrig (XML-RPC), or VOX / serial RTS / serial DTR
  * Windows, Linux and macOS (Python 3.9+)

Install:  double-click the installer for your system (or pip install -r requirements.txt)
Run:      python hfcourier.py
Protocol is fully described in this source file (public, per FCC 97.309).
"""
import base64
import binascii
import calendar
import json
import math
import os
import queue
import re
import shutil
import xmlrpc.client
import random
import struct
import sys
import threading
import time
import zlib
from collections import deque

import updater
import numpy as np
from reedsolo import RSCodec, ReedSolomonError

APP = "HF Courier"
VERSION = "2.0.10-dev"

# ------------------------------------------------------------------ modem constants
FS = 8000                  # internal modem sample rate
CENTER = 1500.0
BW = 500.0

COSTAS = [3, 1, 4, 0, 6, 5, 2]        # 7x7 Costas array (same idea as FT8 sync)
PRE_REPS = 2
PRE_NSYM = 7 * PRE_REPS
PRE_SPS = 128                          # 62.5 baud
PRE_SPACING = 62.5
PRE_LEN = PRE_NSYM * PRE_SPS           # 1792 samples = 224 ms

# Every frame (1.9.5): Costas-style preamble (14 tones, 224 ms) whose PATTERN tells the
# receiver which frame format follows, then ONE convolutionally coded block (K=7, soft
# Viterbi) holding the header fields and the data together, interleaved over the whole
# block. No separate fragile header. OFDM levels (HF4-HF8) send a short soft-coded header
# block, then the OFDM payload.
HDR_BYTES = 9                          # 7 header fields + CRC-16
SEG_CAP = 98                           # data segment (one ARQ chunk), each with its own CRC-16

AMP_FSK = 0.70

# MFSK modulations for the robust levels: (tones, baud). Tone spacing = baud.
MOD = {
    "M16": dict(order=16, baud=31.25),     # HF1
    "M8": dict(order=8, baud=62.5),        # HF2, HF3, OFDM header
}

# level table. maxp = data bytes per DATA transmission.
LEVELS = {
    1: dict(kind="mfsk", mod="M16", rate="1/2", maxp=98, name="HF1 16-MFSK 31 Bd 1/2"),
    2: dict(kind="mfsk", mod="M8", rate="1/2", maxp=98, name="HF2 8-MFSK 62 Bd 1/2"),
    3: dict(kind="mfsk", mod="M8", rate="3/4", maxp=196, name="HF3 8-MFSK 62 Bd 3/4"),
    # 16-carrier coherent OFDM with pilots + soft-decision convolutional code.
    # maxp = payload bytes per frame (multiple of 98-byte chunks), about 9 s of air time
    4: dict(kind="o2", bps=2, rate="1/2", maxp=392, name="HF4 QPSK 1/2"),
    5: dict(kind="o2", bps=2, rate="3/4", maxp=588, name="HF5 QPSK 3/4"),
    6: dict(kind="o2", bps=4, rate="1/2", maxp=784, name="HF6 16QAM 1/2"),
    7: dict(kind="o2", bps=4, rate="3/4", maxp=1176, name="HF7 16QAM 3/4"),
    8: dict(kind="o2", bps=6, rate="3/4", maxp=1764, name="HF8 64QAM 3/4"),
}
NLEVELS = max(LEVELS)

# Frame formats; the preamble pattern number = the format number.
#   lvl: how robust (frames may use any format at their level or below)
#   nseg/cap: data segments of cap bytes (each with CRC-16); 0 = header only
FORMATS = {
    0: dict(name="ACK", lvl=1, mod="M16", rate="1/2", nseg=0, cap=0),
    1: dict(name="CTL", lvl=1, mod="M16", rate="1/2", nseg=1, cap=24),
    2: dict(name="CTL2", lvl=1, mod="M16", rate="1/2", nseg=1, cap=48),
    3: dict(name="HF1", lvl=1, mod="M16", rate="1/2", nseg=1, cap=SEG_CAP),
    4: dict(name="HF2", lvl=2, mod="M8", rate="1/2", nseg=1, cap=SEG_CAP),
    5: dict(name="HF2x4", lvl=2, mod="M8", rate="1/2", nseg=4, cap=SEG_CAP),
    6: dict(name="HF3x2", lvl=3, mod="M8", rate="3/4", nseg=2, cap=SEG_CAP),
    7: dict(name="HF4", lvl=4, ofdm=4), 8: dict(name="HF5", lvl=5, ofdm=5), 9: dict(name="HF6", lvl=6, ofdm=6),
    10: dict(name="HF7", lvl=7, ofdm=7), 11: dict(name="HF8", lvl=8, ofdm=8),
    12: dict(name="HF2x2", lvl=2, mod="M8", rate="1/2", nseg=2, cap=SEG_CAP),
    13: dict(name="ACK3", lvl=3, mod="M8", rate="3/4", nseg=0, cap=0),       # short ACK on a good link
    14: dict(name="CTL3", lvl=3, mod="M8", rate="3/4", nseg=1, cap=48),      # short control on a good link
    # data (DATA/FDATA) gets its own patterns, so a station not in the transfer can skip decoding it
    15: dict(name="HF1D", lvl=1, mod="M16", rate="1/2", nseg=1, cap=SEG_CAP, data=True),
    16: dict(name="HF2D", lvl=2, mod="M8", rate="1/2", nseg=1, cap=SEG_CAP, data=True),
}
DATA_FORMATS = {6, 7, 8, 9, 10, 11, 15, 16}
OFDM_HDR = dict(mod="M8", rate="1/2", nseg=0, cap=0)     # header block before OFDM data
PRE_PATTERNS = [   # 14 tones each (0-6); chosen so any two share at most 4-5 tones at any shift
    [3, 1, 4, 0, 6, 5, 2, 3, 1, 4, 0, 6, 5, 2], [0, 3, 2, 6, 3, 5, 1, 0, 5, 3, 1, 2, 6, 0],
    [1, 3, 2, 5, 6, 1, 0, 4, 1, 3, 5, 0, 4, 2], [1, 0, 4, 6, 1, 5, 3, 0, 5, 1, 2, 4, 3, 1],
    [3, 5, 4, 2, 1, 5, 0, 5, 1, 0, 6, 0, 2, 4], [5, 4, 3, 1, 6, 2, 0, 6, 4, 6, 5, 0, 3, 1],
    [5, 1, 3, 1, 4, 2, 6, 2, 1, 0, 3, 6, 4, 0], [2, 0, 5, 4, 1, 3, 5, 3, 2, 0, 5, 3, 4, 1],
    [0, 5, 3, 2, 4, 6, 3, 4, 1, 3, 0, 4, 6, 5], [0, 3, 1, 0, 6, 2, 5, 1, 2, 5, 6, 3, 6, 0],
    [1, 4, 0, 5, 2, 6, 0, 2, 0, 1, 4, 6, 3, 4], [4, 6, 4, 3, 0, 1, 5, 6, 5, 2, 1, 4, 0, 3],
    [6, 0, 2, 5, 1, 2, 4, 2, 6, 0, 5, 4, 1, 0], [4, 0, 2, 3, 5, 3, 6, 4, 6, 2, 5, 3, 0, 6],
    [4, 2, 5, 1, 6, 0, 1, 5, 0, 6, 4, 2, 1, 2],
    [2, 1, 0, 5, 4, 0, 3, 4, 0, 5, 3, 1, 2, 0], [6, 0, 3, 0, 1, 4, 5, 3, 0, 2, 3, 5, 1, 4],
]
# SNR (dB in 2500 Hz) needed for each level, measured with HF fading, with margin
LEVEL_SNR = {1: -99, 2: -1.0, 3: 3.0, 4: 8.0, 5: 12.0, 6: 15.0, 7: 19.0, 8: 24.0}
HDR_SNR_CAP = 6        # the MFSK header SNR estimate stops being accurate around 20 dB

# Roll call / parallel check-ins (WSJT-X style, but no clock sync needed).
# The net control station (NCS) sends a ROLLCALL frame carrying its roster in order.
# The 500 Hz passband is split into 7 narrow check-in channels, 70 Hz apart.  Roster
# position p answers in group p//7, channel p%7, so up to 7 stations check in AT THE
# SAME TIME without overlapping.  Groups follow each other, timed from the end of the
# ROLLCALL frame itself (no PC clock / UTC timing).  Stations not on the roster pick
# a random free position.  Each station measures its frequency offset on the ROLLCALL
# and pre-corrects its tones (AFC), so check-ins land on the NCS's channel grid.
# The NCS decodes every narrow signal in the passband, then sends ROLLACK with the
# list of stations it logged.
CHECKIN_LEVEL = 2           # level used for ROLLCALL / ROLLACK frames
CHECKIN_TEXT_MAX = 8        # status text in a narrow check-in
ROSTER_MAX = 49             # 7 groups x 7 channels
ROLLCALL_GAP = 1.0          # seconds from end of ROLLCALL to start of group 1
# 2.0.9: fast roll call. The call carries no names; everyone on the air answers at once in one of 14 spots
# (7 narrow signals on channel 2 and 7 on channel 1). Stations still on 2.0.8 or older read it as a short roll
# call with 7 open positions on channel 2, so they answer too.
RC_FAST_LEN = 13.2          # seconds to listen for one group of answers (11.4 s signal + sound card and radio delays)
RC_FAST_ROUNDS = 4          # more chances after the first group, each only while it's needed
RC_QUIET_S = 5.0            # nobody has started this long after a group opens: that's the end
RC_LATE_S = 240.0           # a check-in heard this soon after our roll call still counts (JS8, operator said yes late)
RC_JS8_S = 75.0             # answers to the JS8 part come in within this time
HFC_GROUP = "@HFC"          # 2.0.9: the one JS8 group every HF Courier station uses
RC_EXTRA_ROUNDS = 1         # after the roll call: one "second chance" round for stations not logged

NB_SPS = 1024               # 7.8125 baud
NB_SPACING = FS / NB_SPS    # 7.8125 Hz tone spacing
NB_TONES = 8                # 8-FSK, 62.5 Hz wide
RC_TEXT = "Stations please check in"
NB_CHANNELS = 7
NB_CLASH = 4.5              # 2.0.9: an unreadable signal with a start and end this clean (8 = perfect) is two stations
NB_MIN_SNR = -22.0          # 2.0.9: a "check-in" weaker than this is noise (real ones stop decoding near -19)
NB_CH_SPACING = 70.0
NB_DATA_BYTES = 12          # callsign (10) + status (8), packed base-40
NB_RS = 14
NB_CODED = NB_DATA_BYTES + 2 + NB_RS            # + CRC16 = 28 bytes
NB_DATA_SYMS = math.ceil(NB_CODED * 8 / 3)      # 75
NB_NSYM = 7 + NB_DATA_SYMS + 7                  # Costas sync at start and end
NB_LEN = NB_NSYM * NB_SPS                       # 11.4 s
JS8_PERIOD = 15.0           # JS8 'Normal' transmit period: HF Courier starts announcements on it too
NB_GROUP = JS8_PERIOD                           # seconds per roll-call group (11.4 s signal + guard)
NB_CHARS = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ/.-"

# Network (relay) mode.
# FIND  = "ORIG|TARGET|qid|hops_left|relay1,relay2"   flooded by stations with Network ON
# FOUND = "FROM|TO|ORIG|TARGET|qid|relay1,relay2"     route reply, passed back hop by hop
# Messages for a station we can't reach directly are wrapped in a routed envelope
# (b"R" + JSON header + b"\n" + message) and sent over normal ARQ links, one hop at
# a time; each relay stores the message and forwards it (store-and-forward).
HAVE_SCAN_MAX = 200 * 1024  # 2.0.8: files bigger than this in Received files aren't fingerprinted
HEARD_FRESH = 2 * 3600      # a station heard directly in the last 2 h counts as reachable
NB_REPORT_N = 3             # stations listed in one SNR report / HFC? answer / Call Out
# how long ago a station was heard, in a report (4 bits): upper edges in minutes
AGE_EDGES_MIN = [1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 720]
WEAK_DIRECT_SNR = 3.0       # a known path with a hop weaker than this is re-checked with Find
HOP_OVERHEAD_S = 20.0       # connect + disconnect time per hop, used when comparing paths
EDGE_STALE_S = 600.0        # if one direction of a link was measured this much earlier than the
                            # other, the newer measurement decides (old news can't veto fresh)
DEAD_LINK_S = 1800.0        # a hop that didn't answer is avoided for this long
ONE_WAY_MARGIN = 3.0        # dB taken off a hop measured in one direction only
REACH_SNR = -8.0            # a hop at least this good counts as a usable path (data works to ~-9 dB);
                            # weak paths answer last and stay quiet if a better one was heard
TARGET_WINDOW_S = 0.5       # after a FIND, the target answers first (relays from 0.5 s on, best path first)
MAX_WAIT_S = 4.0            # 1.9.8: no wait before transmitting is longer than this
TARGET_REPEAT_S = 4.0       # the target repeats its answer once (listen-before-talk keeps it apart)
MEMO_S = 120.0              # 2.0.9: a damaged copy is kept this long (seconds of listening) to add repeats to
FRAME_MAX_S = 16.0          # 2.0.4: longest real frame (HF1 data, 14.3 s) plus margin
FIND_FIRST_S = 25.0         # 2.0.9: with JS8Call running, our own search waits this long before JS8 is used too
FIND_WAIT_S = 45.0          # how long a search waits for answers (2.0.4: through JS8Call, counted from
JS8_AIR_MAX_S = 75.0        # when JS8Call finishes sending it; at most this long for it to get on the air)
FIND_DECIDE_S = 4.5         # after the last Find answer, this long with nothing more heard: decide
JS8_DECIDE_S = 20.0         # the same through JS8Call (its answers come on 15 s periods)
ROUTE_FRESH = 3600
FWD_RETRIES = 3
CALL_BACKOFF_S = (300.0, 600.0, 1200.0)  # 2.0.6: a round of calls not answered: wait 5, 10, then 20 min
CALL_ROUNDS_HOUR = 3        # at most this many unanswered rounds of calls to one station an hour
WAKE_S = (15.0, 60.0)       # a station heard again: call it after a random 15-60 s (so two stations
                            # that both have traffic don't call each other at the same moment)
UNCONF_S = 30.0             # 2.0.6: the caller called again after our answer and then went quiet this long
QUIET_LINK_S = 120.0        # nothing from the other station this long while something is under way: end it
PEER_SILENT_DISC_S = 60.0   # ending a link and nothing heard from the other station this long: one DISC only
JS8_DUP_S = 60.0            # 2.0.6: the same JS8 search again within this long is a copy: answer it once
JS8_ONEWAY_N = 2            # answered this many searches from one station within JS8_ONEWAY_WIN ...
JS8_ONEWAY_WIN = 600.0
JS8_ONEWAY_QUIET = 900.0    # ... and it searches again: it doesn't hear us - stay quiet to it this long
NAK_MAX = 8                 # 2.0.9: "heard you, but the data was damaged" this many times in a row: pause
LOW_SNR_TURNS = 2           # 2.0.6: signal under the keep-going minimum this many answers in a row: pause the file
ONEWAY_HEARD_S = 900.0      # heard this recently but not answering our calls: probably a one-way path
# 1.9.9 limits (Settings > Limits, also in the New Message window); the operator sets each one
LIM_DEFAULTS = dict(lim_snr=-5.0, lim_path_snr=-3.0, lim_time_min=7.0, lim_size_kb=5.0, lim_cool_min=5.0,
                    lim_duty=50.0)
ASK_LONG_CHOICES = [0, 5, 8, 15, 30]   # 1.9.14: ask before sends longer than this (min, 0 = never)
LIM_CHOICES = dict(lim_snr=[-10, -8, -6, -5, -4, -3, -2, 0], lim_path_snr=[-8, -6, -5, -4, -3, -2, 0, 3], lim_time_min=[3, 5, 7, 10, 12, 15],
                   lim_size_kb=[2, 5, 10, 20, 30, 50], lim_cool_min=[0, 2, 5, 10, 15, 30],
                   lim_duty=[0, 30, 50, 75])
FILE_MIN_BYTES = 300        # a delivery with an attachment, or bigger than this, counts as a file
HAVE_WAIT_S = 60.0          # HAVE? not answered in this long (older version): send everything
RESUME_AUTO_S = 15.0        # Network ON: a cut-off file resumes by itself if nobody answers the pop-up
DUTY_WINDOW_S = 600.0       # TX duty limit: share of the last 10 minutes spent transmitting
RIG_OTHER_S = 6.0           # 2.0.10: flrig said "keyed by another program" this recently (asked every 2-5 s)


def now_mono():
    return time.monotonic()


LINK_HOLD_S = 25.0          # 2.0.9: heard one side of someone's transfer this recently: it's still going on
WEAK_LINK_SNR = -7.0        # a link this weak: even a faint "maybe a signal" may be the other station
LINK_SEEN_S = 20.0          # a channel with another HF Courier link decoded this recently is in use
CC_HOLD_S = 1800            # an offer to carry ("CC") stays in our notes for 30 min
PICKUP_GAP_S = 600          # ask the same holder for our traffic at most every 10 min
# rough net speed (bps) of one ARQ hop at a given SNR, from ARQ simulation with HF fading (1.9.5)
SPEED_TABLE = [(22, 620), (16, 450), (12, 300), (8, 220), (4, 95), (0, 52), (-4, 35), (-9, 22)]


def _kb(n):
    return "%.1f KB" % (n / 1024.0)


def _mmss(s):
    s = max(0, int(round(s)))
    return "%d:%02d" % (s // 60, s % 60)


def _ranges_of(cov, max_ranges=24):
    """Byte ranges marked 1 in a coverage map: '0-4095,5000-6143' (end exclusive)."""
    out, i, n = [], 0, len(cov)
    while i < n and len(out) < max_ranges:
        a = cov.find(1, i) if isinstance(cov, (bytes, bytearray)) else -1
        if a < 0:
            break
        b = cov.find(0, a)
        b = n if b < 0 else b
        if b - a >= 16:
            out.append("%d-%d" % (a, b))
        i = b
    return ",".join(out)


def _parse_byte_ranges(s):
    out = []
    for p in str(s).split(","):
        a, _, b = p.partition("-")
        try:
            a, b = int(a), int(b)
        except ValueError:
            continue
        if 0 <= a < b:
            out.append((a, b))
    return out


def est_bps(snr):
    for t, bps in SPEED_TABLE:
        if snr >= t:
            return bps
    return 5


def path_bps(snrs):
    """Store-and-forward: hops are sent one after another."""
    return 1.0 / sum(1.0 / est_bps(x) for x in snrs) if snrs else 0


def path_time(snrs, nbytes=3000):
    """Estimated seconds to deliver nbytes over this path (each hop in turn, plus link setup)."""
    return sum(nbytes * 8.0 / est_bps(x) + HOP_OVERHEAD_S for x in snrs) if snrs else 1e9


def fmt_hops(calls, snrs):
    return calls[0] + "".join(" > %s (%+d dB)" % (c, round(s)) for c, s in zip(calls[1:], snrs))


def parse_hops(txt):
    out = []
    for e in [x for x in txt.split(",") if x]:
        c, _, v = e.partition(":")
        try:
            out.append((c, float(v)))
        except ValueError:
            out.append((c, -20.0))
    return out

# frame types
(T_RESERVED, T_ROLLCALL, T_CONREQ, T_CONACK, T_DATA, T_ACK, T_NAK, T_DISC, T_DISCACK, T_ID, T_UNPROTO,
 T_CHECKIN, T_ROLLACK, T_FIND, T_FOUND) = range(1, 16)
TNAMES = {T_FIND: "FIND", T_FOUND: "FOUND", T_ROLLCALL: "ROLLCALL", T_CHECKIN: "CHECKIN", T_ROLLACK: "ROLLACK", T_CONREQ: "CONREQ", T_CONACK: "CONACK", T_DATA: "DATA",
          T_ACK: "ACK", T_NAK: "NAK", T_DISC: "DISC", T_DISCACK: "DISCACK", T_ID: "ID",
          T_UNPROTO: "UNPROTO"}
# file fill (two stations fill one file at once: 1500 Hz and the second channel at 850 Hz)
T_FREQ, T_FHAVE, T_FILL, T_FDATA = 16, 17, 18, 19
TNAMES.update({T_FREQ: "FREQ", T_FHAVE: "FHAVE", T_FILL: "FILL", T_FDATA: "FDATA"})
# network notes (ride along with Call Outs) and pickup requests
T_NOTE, T_PICKUP = 20, 21
TNAMES.update({T_NOTE: "NOTE", T_PICKUP: "PICKUP"})
# 1.9.11: the requester runs the Get file offers like net control - "next, please" (header only)
T_FNEXT = 22
TNAMES.update({T_FNEXT: "FNEXT"})
# 2.0.1: "are you there?" probe (header only) and "busy" for a station calling us during a link
T_POLL, T_BUSY = 23, 24
TNAMES.update({T_POLL: "POLL", T_BUSY: "BUSY"})
T_HAVE, T_HAVEA = 25, 26      # 2.0.2: "have it?" (8-char file check) rides with a direct file's first pieces;
TNAMES.update({T_HAVE: "HAVE", T_HAVEA: "HAVEA"})   # HAVEA = "have it, stop". No answer = need it.
POLL_MIN_SNR = 0.0         # "are you there?" only on links at least this good (dB)
BUSY_RETRY_S = 150         # a busy station: try again after about this long (not counted as a failure)
OFFER_GAP_S = 0.4          # a holder keys up this long after its turn is called
OFFER_SILENT_S = 2.0       # nothing heard this long into a turn: that station doesn't have it
OPEN_TURNS = 4             # turns for holders the requester didn't name, spread by callsign


def parse_notes(words):
    """'TW:A,B' 'D2D:7KQ9-W7KKK,...' 'CC:W7XYZ' -> dict(tw=[...], d2d=[(qid, dest)], cc=[...])"""
    out = dict(tw=[], d2d=[], cc=[])
    for w in words:
        if ":" not in w:
            continue
        k, _, v = w.partition(":")
        k = k.upper()
        for x in v.split(","):
            x = x.strip().upper()
            if not x:
                continue
            if k == "TW" and valid_call(x):
                out["tw"].append(valid_call(x))
            elif k == "CC" and valid_call(x):
                out["cc"].append(valid_call(x))
            elif k == "D2D" and "-" in x:
                q, _, d = x.partition("-")
                if q and valid_call(d):
                    out["d2d"].append((q, valid_call(d)))
    return out
# ---- channel plan (1.9.7): four 500 Hz channels inside 300-2700 Hz, so older radios with a
# 2.4 kHz filter hear all of them. Channel 2 is the main (calling) channel.
#   1: 350-850 (600)   2: 950-1450 (1200, main)   3: 1550-2050 (1800)   4: 2150-2650 (2400)
# Inside the engine everything is worked out with the main channel at CENTER (1500 Hz); the audio
# is moved to the real plan on the way in and out (feed / poll_tx).
MAIN_HZ = 1200.0
CH_OFF = {1: -600.0, 2: 0.0, 3: 600.0, 4: 1200.0}      # channel center relative to the main channel
CH_NAMES = {1: "1 (600 Hz)", 2: "2 (1200 Hz, main)", 3: "3 (1800 Hz)", 4: "4 (2400 Hz)"}
FILL_CH = [2, 1, 3, 4]                # Get file: holder k sends on FILL_CH[k]
FILL_MAX_HOLDERS = 4
SESSION_TYPES = {T_CONREQ, T_CONACK, T_DATA, T_ACK, T_NAK, T_DISC, T_DISCACK, T_POLL, T_HAVE, T_HAVEA}
FILL_BLOCK = 93                        # file bytes per block (block = one 98-byte chunk)
FILL_SLOTS = 5                         # offer slots after a file request
FREQ_WAIT_S = 6.0                      # offers start within 4 s; more keep the window open while they come
FILL_MAX_MISSES = 3
# header flags (low nibble of byte 1)
F_FOLLOW = 1   # another frame follows in this same transmission
F_LAST = 2     # last frame of an application message
F_MORE = 4     # sender has more queued data


def gray(v):
    return v ^ (v >> 1)


def inv_gray(g):
    v = 0
    while g:
        v ^= g
        g >>= 1
    return v


def mfsk_params(order):
    spacing = BW / order
    sps = int(round(FS / spacing))
    freqs = CENTER - BW / 2 + spacing * (np.arange(order) + 0.5)
    return spacing, sps, freqs


def pre_freq(t):
    return CENTER + (t - 3) * PRE_SPACING


_RS = {}


def rs(nsym):
    if nsym not in _RS:
        _RS[nsym] = RSCodec(nsym)
    return _RS[nsym]


# ------------------------------------------------------------------ FEC
def block_plan(D, r):
    kmax = int(254 / (1 + r))
    nb = max(1, math.ceil(D / kmax))
    sizes = [D // nb + (1 if i < D % nb else 0) for i in range(nb)]
    nsyms = [max(8, math.ceil(k * r)) for k in sizes]
    return sizes, nsyms


def interleave(blocks):
    out = bytearray()
    for j in range(max(len(b) for b in blocks)):
        for b in blocks:
            if j < len(b):
                out.append(b[j])
    return bytes(out)


def deinterleave(seq, lens):
    blocks = [[] for _ in lens]
    i = 0
    for j in range(max(lens)):
        for bi, L in enumerate(lens):
            if j < L:
                blocks[bi].append(seq[i])
                i += 1
    return blocks


def fec_encode(payload, r):
    data = payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
    sizes, nsyms = block_plan(len(data), r)
    blocks, p = [], 0
    for k, ns in zip(sizes, nsyms):
        blocks.append(bytes(rs(ns).encode(data[p:p + k])))
        p += k
    return interleave(blocks)


def coded_len(plen, r):
    sizes, nsyms = block_plan(plen + 4, r)
    return sum(sizes) + sum(nsyms)


def rs_decode_soft(blk, conf, ns):
    """Try plain RS decode, then retry marking the least reliable bytes as erasures."""
    codec = rs(ns)
    order = np.argsort(conf)
    for ne in (0, ns // 2, (3 * ns) // 4, ns - 1):
        try:
            if ne == 0:
                return bytes(codec.decode(bytearray(blk))[0])
            er = sorted(int(e) for e in order[:ne])
            return bytes(codec.decode(bytearray(blk), erase_pos=er)[0])
        except (ReedSolomonError, ZeroDivisionError, IndexError, ValueError):
            continue
    return None


def fec_decode(coded, conf, plen, r):
    sizes, nsyms = block_plan(plen + 4, r)
    lens = [k + n for k, n in zip(sizes, nsyms)]
    bl = deinterleave(list(coded), lens)
    cf = deinterleave(list(conf), lens)
    data = b""
    for b, c, ns in zip(bl, cf, nsyms):
        d = rs_decode_soft(bytes(b), np.array(c), ns)
        if d is None:
            return None
        data += d
    payload, crc = data[:-4], data[-4:]
    if struct.unpack(">I", crc)[0] != (zlib.crc32(payload) & 0xFFFFFFFF):
        return None
    return payload


def bytes_to_bits(b):
    return np.unpackbits(np.frombuffer(bytes(b), dtype=np.uint8))


def bits_to_values(bits, bps):
    pad = (-len(bits)) % bps
    bits = np.concatenate([bits, np.zeros(pad, np.uint8)])
    w = 1 << np.arange(bps - 1, -1, -1)
    return (bits.reshape(-1, bps) * w).sum(1)


def values_to_bits(vals, bps):
    vals = np.asarray(vals, dtype=np.int64)
    return ((vals[:, None] >> np.arange(bps - 1, -1, -1)) & 1).astype(np.uint8).ravel()


# ------------------------------------------------------------------ modulator
class ToneWriter:
    """Continuous-phase FSK writer."""

    def __init__(self):
        self.ph = 0.0
        self.parts = []

    def tone(self, f, n, amp=AMP_FSK):
        k = np.arange(n)
        self.parts.append(amp * np.sin(self.ph + 2 * np.pi * f * k / FS))
        self.ph = (self.ph + 2 * np.pi * f * n / FS) % (2 * np.pi)

    def raw(self, x):
        self.parts.append(x)

    def get(self):
        return np.concatenate(self.parts) if self.parts else np.zeros(0)


def mfsk_mod(tw, data_bytes, order):
    bps = int(math.log2(order))
    _, sps, freqs = mfsk_params(order)
    for v in bits_to_values(bytes_to_bits(data_bytes), bps):
        tw.tone(freqs[inv_gray(int(v))], sps)


# ------------------------------------------------------------------ high-speed modem (HF4-HF8)
# Convolutional code K=7 (133,171) with puncturing, soft-decision Viterbi.
CC_G = (0o133, 0o171)
CC_TAPS = [np.array([(g >> (6 - i)) & 1 for i in range(7)], np.uint8) for g in CC_G]
PUNCT = {"1/2": np.array([[1], [1]]), "2/3": np.array([[1, 1], [1, 0]]), "3/4": np.array([[1, 1, 0], [1, 0, 1]])}
RATE_VAL = {"1/2": 0.5, "2/3": 2 / 3, "3/4": 0.75}


def _cc_mask(n, rate):
    P = PUNCT[rate]
    reps = -(-n // P.shape[1])
    return np.stack([np.tile(P[0], reps)[:n], np.tile(P[1], reps)[:n]], 1).astype(bool)


def cc_len(nbits, rate):
    return int(_cc_mask(nbits + 6, rate).sum())


def cc_encode(bits, rate):
    u = np.concatenate([np.asarray(bits, np.uint8), np.zeros(6, np.uint8)])
    c0 = np.convolve(u, CC_TAPS[0])[:len(u)] % 2
    c1 = np.convolve(u, CC_TAPS[1])[:len(u)] % 2
    return np.stack([c0, c1], 1)[_cc_mask(len(u), rate)].astype(np.uint8)


def _vit_tables():
    pred = np.zeros((64, 2), np.int64)
    s0 = np.zeros((64, 2))
    s1 = np.zeros((64, 2))
    for ns in range(64):
        for b in range(2):
            s = ((ns & 31) << 1) | b
            reg = ((ns >> 5) << 6) | s
            pred[ns, b] = s
            s0[ns, b] = 1 - 2 * (bin(reg & CC_G[0]).count("1") & 1)
            s1[ns, b] = 1 - 2 * (bin(reg & CC_G[1]).count("1") & 1)
    return pred, s0, s1


VIT_PRED, VIT_S0, VIT_S1 = _vit_tables()


def cc_decode(llr, nbits, rate):
    """llr > 0 means bit 0. Returns decoded bits (uint8)."""
    n = nbits + 6
    full = np.zeros((n, 2))
    full[_cc_mask(n, rate)] = llr
    pm = np.full(64, -1e9)
    pm[0] = 0.0
    dec = np.zeros((n, 64), np.uint8)
    ar = np.arange(64)
    for t in range(n):
        cand = pm[VIT_PRED] + VIT_S0 * full[t, 0] + VIT_S1 * full[t, 1]
        ch = (cand[:, 1] > cand[:, 0]).astype(np.uint8)
        dec[t] = ch
        pm = cand[ar, ch]
        pm -= pm.max()
    out = np.zeros(n, np.uint8)
    s = 0
    for t in range(n - 1, -1, -1):
        out[t] = s >> 5
        s = ((s & 31) << 1) | dec[t, s]
    return out[:nbits]


# QAM with Gray mapping per axis
def _axis(nb):
    M = 2 ** nb
    lv = np.arange(-(M - 1), M, 2).astype(float)
    vals = np.array([gray(i) for i in range(M)])       # value carried by level i
    return lv, vals


QAM_AXIS = {1: _axis(1), 2: _axis(2), 3: _axis(3)}
QAM_SCALE = {bps: 1 / np.sqrt(2 * np.mean(QAM_AXIS[bps // 2][0] ** 2)) for bps in (2, 4, 6)}


def qam_map(bits, bps):
    nb = bps // 2
    lv, vals = QAM_AXIS[nb]
    inv = np.argsort(vals)                 # value -> level index
    b = bits.reshape(-1, bps)
    w = 1 << np.arange(nb - 1, -1, -1)
    vi = (b[:, :nb] * w).sum(1)
    vq = (b[:, nb:] * w).sum(1)
    return (lv[inv[vi]] + 1j * lv[inv[vq]]) * QAM_SCALE[bps]


def qam_llr(z, wgt, bps):
    """Max-log LLRs (>0 = bit 0) for equalized symbols z with weights |H|^2/sigma^2."""
    nb = bps // 2
    lv, vals = QAM_AXIS[nb]
    lv = lv * QAM_SCALE[bps]
    out = []
    for comp in (z.real, z.imag):
        d = (comp[:, None] - lv[None, :]) ** 2
        for j in range(nb):
            bit = (vals >> (nb - 1 - j)) & 1
            out.append((d[:, bit == 1].min(1) - d[:, bit == 0].min(1)) * wgt)
    return np.stack(out, 1).ravel()


O2_N, O2_CP = 256, 32
O2_SYM = O2_N + O2_CP                    # 288 samples = 36 ms
O2_BINS = np.arange(41, 57)              # 16 carriers, 1281.25 - 1750 Hz, 31.25 Hz apart
O2_NC = len(O2_BINS)
O2_PILOT_EVERY = 4                       # pilot symbol, then 3 data symbols (tracks 1-2 Hz Doppler)
O2_PILOT = np.exp(1j * (np.pi / 4 + np.pi / 2 * np.array([0, 2, 1, 3, 3, 0, 2, 1, 1, 3, 0, 2, 2, 1, 3, 0])))
CHUNK = 98                               # payload chunk; each gets a CRC-16
RMS_O2 = 0.30


def o2_layout(nd):
    """Total symbols and pilot positions for nd data symbols."""
    body = nd + -(-nd // (O2_PILOT_EVERY - 1))
    total = body + 1
    pil = [m for m in range(body) if m % O2_PILOT_EVERY == 0] + [total - 1]
    return total, np.array(pil)


def o2_chunks(plen):
    return [CHUNK] * (plen // CHUNK) + ([plen % CHUNK] if plen % CHUNK else [])


def o2_ndata(plen, bps, rate):
    ncoded = cc_len((plen + 2 * len(o2_chunks(plen))) * 8, rate)
    return -(-ncoded // (O2_NC * bps)), ncoded


def _o2_perm(n):
    return np.random.default_rng(n).permutation(n)


def o2_mod(payload, bps, rate):
    raw = b""
    p = 0
    for c in o2_chunks(len(payload)):
        piece = payload[p:p + c]
        raw += piece + struct.pack(">H", binascii.crc_hqx(piece, 0xFFFF))
        p += c
    coded = cc_encode(bytes_to_bits(raw), rate)
    nd, ncoded = o2_ndata(len(payload), bps, rate)
    bits = np.zeros(nd * O2_NC * bps, np.uint8)
    bits[_o2_perm(ncoded)] = coded            # interleave over the whole frame
    if len(bits) > ncoded:                     # fill bits: pseudo-random, not zeros
        bits[ncoded:] = np.random.default_rng(7).integers(0, 2, len(bits) - ncoded)
    data = qam_map(bits, bps).reshape(nd, O2_NC)
    total, pil = o2_layout(nd)
    X = np.zeros((total, O2_NC), complex)
    isp = np.zeros(total, bool)
    isp[pil] = True
    X[isp] = O2_PILOT
    X[~isp] = data
    n = np.arange(O2_SYM) - O2_CP
    basis = np.exp(2j * np.pi * O2_BINS[:, None] * n[None, :] / O2_N)     # (16, 288)
    x = np.real(X @ basis).ravel()
    x = o2_peak_limit(x, bps)
    # 2.0.1: OFDM peaks no higher than the Tune / MFSK tone, so a drive set on Tune (ALC 0) never
    # pushes the OFDM peaks into the radio's ALC. Before, peaks ran 3 dB above the tone (and were
    # hard-clipped in software, which splatters).
    return (x * (O2_PEAK / (np.max(np.abs(x)) + 1e-12))).astype(float)


O2_PEAK = 0.97 * AMP_FSK            # 2.0.1: OFDM peak = the Tune tone's peak


def o2_peak_limit(x, bps):
    """2.0.1: trim the OFDM peaks (WM8Q's point: 16 carriers at once have peaks ~12 dB over their average).
    Before, they were hard-clipped in software (splatter) and still ran 3 dB above the Tune tone, into the
    radio's ALC. Now a light clip, each followed by a filter that keeps only the 500 Hz channel, brings
    them to ~10 dB with no splatter. Kept light on purpose: harder clipping distorts the carriers enough
    that the receiver's SNR reading caps out and the link never climbs to the fast levels."""
    papr, it = 9.0, 2
    n = len(x)
    f = np.fft.rfftfreq(n, 1.0 / FS)
    keep = (f > CENTER - 350) & (f < CENTER + 380)
    x = x / (np.sqrt(np.mean(x ** 2)) + 1e-12)
    a = 10 ** (papr / 20.0)
    for _ in range(it):
        x = np.clip(x, -a, a)
        X = np.fft.rfft(x)
        X[~keep] = 0
        x = np.fft.irfft(X, n)
        x /= np.sqrt(np.mean(x ** 2)) + 1e-12
    return x


def o2_samples(plen, bps, rate):
    nd, _ = o2_ndata(plen, bps, rate)
    return o2_layout(nd)[0] * O2_SYM


def o2_demod(x, abs_start, plen, bps, rate, foff):
    """Returns list of (ok, chunk_bytes) and an SNR estimate (dB, per carrier)."""
    nd, ncoded = o2_ndata(plen, bps, rate)
    total, pil = o2_layout(nd)
    n = np.arange(O2_N)
    Y = np.zeros((total, O2_NC), complex)
    for m in range(total):
        o = m * O2_SYM + O2_CP // 2
        seg = x[o:o + O2_N] * np.exp(-2j * np.pi * foff * (abs_start + o + n) / FS)
        Y[m] = np.fft.fft(seg)[O2_BINS]
    Hp = Y[pil] / O2_PILOT
    # common phase drift (residual frequency error) from pilot to pilot
    if len(pil) > 1:
        z = 0
        for i in range(len(pil) - 1):
            d = pil[i + 1] - pil[i]
            c = np.sum(Hp[i + 1] * np.conj(Hp[i]))
            z = z + abs(c) * np.exp(1j * np.angle(c) / d)
        w = np.angle(z)
    else:
        w = 0.0
    rot = np.exp(-1j * w * np.arange(total))[:, None]
    Y = Y * rot
    Hp = Y[pil] / O2_PILOT
    isp = np.zeros(total, bool)
    isp[pil] = True
    dm = np.nonzero(~isp)[0]
    H = np.zeros((len(dm), O2_NC), complex)
    for k in range(O2_NC):
        H[:, k] = np.interp(dm, pil, Hp[:, k].real) + 1j * np.interp(dm, pil, Hp[:, k].imag)
    Z = Y[dm] / (H + 1e-12)
    g = np.abs(H) ** 2
    # noise from decisions
    zf = Z.ravel()
    lv, _ = QAM_AXIS[bps // 2]
    lv = lv * QAM_SCALE[bps]
    hard = lv[np.argmin(np.abs(zf.real[:, None] - lv), 1)] + 1j * lv[np.argmin(np.abs(zf.imag[:, None] - lv), 1)]
    sig2 = max(np.mean(g.ravel() * np.abs(zf - hard) ** 2), 1e-9)
    snr = 10 * math.log10(np.mean(g) / sig2 + 1e-12)
    llr = qam_llr(zf, (g.ravel() / sig2), bps)
    llr = np.clip(llr, -50, 50)
    dl = llr[_o2_perm(ncoded)]
    bits = cc_decode(dl, (plen + 2 * len(o2_chunks(plen))) * 8, rate)
    raw = np.packbits(bits).tobytes()
    out, p = [], 0
    for c in o2_chunks(plen):
        piece, crc = raw[p:p + c], raw[p + c:p + c + 2]
        ok = len(crc) == 2 and struct.unpack(">H", crc)[0] == binascii.crc_hqx(piece, 0xFFFF)
        out.append((ok, piece))
        p += c + 2
    return out, snr


# 2.0.6: signal report. Answers say how well this station hears the other one, so each side knows
# both directions instead of guessing that the path is the same both ways. In the spare header byte
# (0 = no report, so older versions read as "none"); ACK frames carry it in the top 6 bits of their
# 24-bit chunk bitmap (HF8 uses 18 chunks at most).
REPORT_TYPES = frozenset((T_CONREQ, T_CONACK, T_DATA, T_NAK, T_DISC, T_DISCACK, T_POLL))
ACK_REP_SHIFT = 18


def ver_num(v):
    """'2.0.8-dev' -> '2.0.8'."""
    m = re.match(r"\d+(\.\d+)*", str(v or ""))
    return m.group(0) if m else "?"


def ver_key(v):
    return [int(x) for x in re.findall(r"\d+", ver_num(v))]


VER_TAG = "|V" + ver_num(VERSION)      # 2.0.8: at the end of CONACK and DISC; older versions ignore it


def ver_of_payload(p):
    m = re.search(rb"\|V(\d+(?:\.\d+){1,3})", p or b"")
    return m.group(1).decode() if m else None


def snr_byte(snr):
    return 0 if snr is None else max(1, min(255, int(round(snr)) + 128))


def byte_snr(b):
    return None if not b else b - 128


def snr_bits6(snr):
    return 0 if snr is None else max(1, min(63, int(round(snr)) + 21))


def bits6_snr(b):
    return None if not b else b - 21


def header_bytes(htype, lvl, flags, sid, seq, plen, aux):
    h = struct.pack(">BBBBHB", htype, ((lvl & 15) << 4) | (flags & 15), sid & 255, seq & 255, plen, aux & 255)
    return h + struct.pack(">H", binascii.crc_hqx(h, 0xFFFF))


def mod_params(mod):
    m = MOD[mod]
    sps = int(round(FS / m["baud"]))
    spacing = FS / sps
    freqs = CENTER - spacing * m["order"] / 2 + spacing * (np.arange(m["order"]) + 0.5)
    return m["order"], sps, freqs


def cw_info_bits(fm):
    return (HDR_BYTES + fm["nseg"] * (fm["cap"] + 2)) * 8


def cw_nsym(fm):
    order = MOD[fm["mod"]]["order"]
    return -(-cc_len(cw_info_bits(fm), fm["rate"]) // int(math.log2(order)))


def cw_samples(fm):
    return cw_nsym(fm) * mod_params(fm["mod"])[1]


def _cw_perm(n, fid):
    return np.random.default_rng(n * 16 + fid).permutation(n)


def cw_bytes(hb, payload, fm):
    """Header (9 bytes, with its CRC) + data segments of cap bytes, each with a CRC-16."""
    raw = hb
    for i in range(fm["nseg"]):
        piece = payload[i * fm["cap"]:(i + 1) * fm["cap"]].ljust(fm["cap"], b"\0")
        raw += piece + struct.pack(">H", binascii.crc_hqx(piece, 0xFFFF))
    return raw


def cw_mod(tw, raw, fm, fid):
    coded = cc_encode(bytes_to_bits(raw), fm["rate"])
    n = len(coded)
    order, sps, freqs = mod_params(fm["mod"])
    bps = int(math.log2(order))
    ns = -(-n // bps)
    buf = np.zeros(ns * bps, np.uint8)
    buf[_cw_perm(n, fid)] = coded                      # spread every bit over the whole block
    if ns * bps > n:
        buf[n:] = np.random.default_rng(7).integers(0, 2, ns * bps - n)
    for v in bits_to_values(buf, bps):
        tw.tone(freqs[inv_gray(int(v))], sps)


def cw_llr(x, fm, foff):
    """Soft bit values (>0 = bit 0) for one coded block, plus the tone powers."""
    order, sps, freqs = mod_params(fm["mod"])
    bps = int(math.log2(order))
    ns = cw_nsym(fm)
    X = x[:ns * sps].reshape(ns, sps)
    k = np.arange(sps)
    E = np.exp(-2j * np.pi * (freqs[:, None] + foff) * k[None, :] / FS)
    P = np.abs(X @ E.T) ** 2
    srt = np.sort(P, 1)
    n0 = np.mean(srt[:, :-1]) + 1e-12
    m = np.minimum(P / n0, 60.0)
    lab = LABELS[order]
    llr = np.zeros((ns, bps))
    for j in range(bps):
        b = (lab >> (bps - 1 - j)) & 1
        llr[:, j] = _lse(m[:, b == 0]) - _lse(m[:, b == 1])
    return np.clip(llr.ravel(), -30, 30), P


LLR_CLIP = 6.0          # 2.0.9: no single tone counts for more than this in a noisy block


def cw_llr_robust(P, fm):
    """2.0.9: soft bit values for a block with interference in it (voice, static crashes). Each tone's
    and each symbol's own noise is measured, so a burst or a steady carrier only spoils the bits it
    really hit, and no single tone can outvote the rest of the block. P = tone powers from cw_llr."""
    order = mod_params(fm["mod"])[0]
    bps = int(math.log2(order))
    srt = np.sort(P, 1)
    g = np.mean(srt[:, :-1]) + 1e-12
    tone = np.median(P, 0) / math.log(2) + 1e-12
    sym = np.median(P, 1) / math.log(2)
    n0 = np.maximum(np.maximum(tone[None, :], sym[:, None]), 0.3 * g)
    m = np.minimum(P / n0, 60.0)
    lab = LABELS[order]
    llr = np.zeros((len(P), bps))
    for j in range(bps):
        b = (lab >> (bps - 1 - j)) & 1
        llr[:, j] = _lse(m[:, b == 0]) - _lse(m[:, b == 1])
    return np.clip(llr.ravel(), -LLR_CLIP, LLR_CLIP)


def cw_data_bits(fm, fid):
    """2.0.9: where a block's data bits are (everything after the header). A repeat carries a new
    header (block number, signal report) but the same data, so only these bits can be added up."""
    nb = cw_info_bits(fm)
    n = cc_len(nb, fm["rate"])
    first = int(math.ceil((HDR_BYTES * 8 + 6) * n / float(nb))) + 2      # + the coder's 6-bit memory
    return _cw_perm(n, fid)[first:]


def _lse(a):
    mx = a.max(1)
    return mx + np.log(np.exp(a - mx[:, None]).sum(1))


LABELS = {o: np.array([gray(t) for t in range(o)]) for o in (8, 16)}


def cw_decode(llr, fm, fid):
    """Returns (header 9 bytes or None, [(ok, segment)])."""
    nb = cw_info_bits(fm)
    n = cc_len(nb, fm["rate"])
    bits = cc_decode(llr[_cw_perm(n, fid)], nb, fm["rate"])
    raw = np.packbits(bits).tobytes()
    hb = raw[:HDR_BYTES]
    hok = struct.unpack(">H", hb[7:9])[0] == binascii.crc_hqx(hb[:7], 0xFFFF)
    segs, p = [], HDR_BYTES
    for i in range(fm["nseg"]):
        piece, crc = raw[p:p + fm["cap"]], raw[p + fm["cap"]:p + fm["cap"] + 2]
        segs.append((len(crc) == 2 and struct.unpack(">H", crc)[0] == binascii.crc_hqx(piece, 0xFFFF), piece))
        p += fm["cap"] + 2
    return (hb if hok else None), segs


def tone_snr(P, sps):
    """SNR in 2500 Hz from MFSK tone powers (strongest tone = signal)."""
    srt = np.sort(P, 1)
    sig = np.mean(srt[:, -1])
    noise = np.mean(srt[:, :-1]) + 1e-12
    R = max(sig - noise, 1e-9) / noise
    return 10 * math.log10(R * (FS / sps) / 2500.0)


def pick_format(htype, lvl, plen):
    """Frame format for a frame: header only, OFDM, or the shortest coded block that fits
    at this robustness level (or a more robust one)."""
    if plen == 0:
        return 13 if lvl >= 3 else 0
    if htype in (T_DATA, T_FDATA):
        if LEVELS.get(lvl, {}).get("kind") == "o2":
            return 3 + lvl
        if plen <= 48:                       # a short last piece: the short control block is quicker
            return 14 if lvl >= 3 else 2
        if lvl >= 3 and plen > SEG_CAP:
            return 6
        if plen > SEG_CAP:
            raise ValueError("data frame too long for level %d" % lvl)
        return 16 if lvl >= 2 else 15
    best = None
    for top in (max(1, min(lvl, 3)), 2, 3):
        for fid, fm in FORMATS.items():
            if "ofdm" in fm or fm["nseg"] == 0 or fm["lvl"] > top or fm["nseg"] * fm["cap"] < plen \
                    or (fid == 14 and lvl < 3) or fid in DATA_FORMATS:
                continue
            t = cw_samples(fm)
            if best is None or t < best[0]:
                best = (t, fid)
        if best:
            return best[1]
    raise ValueError("payload too long for one frame (%d bytes)" % plen)


def build_frame(htype, lvl, flags, sid, seq, aux=0, payload=b""):
    """8 kHz audio for one frame: preamble (pattern = format) + coded block [+ OFDM data]."""
    if htype == T_ACK:      # ACK: plen+aux fields carry a 24-bit bitmap of good chunks
        hb = header_bytes(htype, lvl, flags, sid, seq, (aux >> 8) & 0xFFFF, aux & 255)
        payload = b""
    else:
        hb = header_bytes(htype, lvl, flags, sid, seq, len(payload), aux)
    fid = pick_format(htype, lvl, len(payload))
    fm = FORMATS[fid]
    tw = ToneWriter()
    for t in PRE_PATTERNS[fid]:
        tw.tone(pre_freq(t), PRE_SPS)
    if "ofdm" in fm:
        cw_mod(tw, cw_bytes(hb, b"", OFDM_HDR), OFDM_HDR, fid)
        L = LEVELS[fm["ofdm"]]
        tw.raw(o2_mod(payload, L["bps"], L["rate"]))
    else:
        cw_mod(tw, cw_bytes(hb, payload, fm), fm, fid)
    x = tw.get()
    ramp = int(0.005 * FS)
    w = np.ones(len(x))
    w[:ramp] = np.linspace(0, 1, ramp)
    w[-ramp:] = np.linspace(1, 0, ramp)
    return (x * w).astype(np.float32)


def frame_airtime(lvl, plen, htype=None):
    htype = T_DATA if htype is None else htype
    fid = pick_format(htype, lvl, plen)
    fm = FORMATS[fid]
    if "ofdm" in fm:
        L = LEVELS[fm["ofdm"]]
        return (PRE_LEN + cw_samples(OFDM_HDR) + o2_samples(plen, L["bps"], L["rate"])) / FS
    return (PRE_LEN + cw_samples(fm)) / FS


# ------------------------------------------------------------------ FCC Part 97 compliance
# RTTY/data segments (MHz) by license class, 47 CFR 97.301 / 97.305(c). 60 m is excluded
# (channelized, special rules, no automatic control).
DATA_SEGMENTS = {
    "Extra": [(1.800, 2.000), (3.500, 3.600), (7.000, 7.125), (10.100, 10.150), (14.000, 14.150),
              (18.068, 18.110), (21.000, 21.200), (24.890, 24.930), (28.000, 28.300), (50.100, 54.000),
              (144.100, 148.000)],
    "General": [(1.800, 2.000), (3.525, 3.600), (7.025, 7.125), (10.100, 10.150), (14.025, 14.150),
                (18.068, 18.110), (21.025, 21.200), (24.890, 24.930), (28.000, 28.300), (50.100, 54.000),
                (144.100, 148.000)],
    "Technician": [(28.000, 28.300), (50.100, 54.000), (144.100, 148.000)],
}
DATA_SEGMENTS["Advanced"] = DATA_SEGMENTS["General"]
# 97.221(b): segments where a station may be AUTOMATICALLY controlled (unattended) on HF;
# 6 m and shorter are also allowed.
ACDS_SEGMENTS = [(3.585, 3.600), (7.100, 7.105), (10.140, 10.150), (14.0950, 14.0995), (14.1005, 14.112),
                 (18.105, 18.110), (21.090, 21.100), (24.925, 24.930), (28.120, 28.189)]
SIG_LO_HZ, SIG_HI_HZ = CENTER - BW / 2, CENTER + BW / 2      # our signal, audio Hz above the USB dial

# ------------------------------------------------------------------ Canada (ISED)
# RBR-4 Schedule I: amateur bands and MAXIMUM BANDWIDTH (Hz). Canada has no regulated
# data sub-bands: any mode may be used anywhere in the band within the bandwidth limit
# (the RAC band plan is voluntary). Below 30 MHz needs Basic with Honours, Morse Code or
# Advanced (Basic alone = above 30 MHz only).
CA_BANDS = [(1.800, 2.000, 6000), (3.500, 4.000, 6000), (5.3515, 5.3665, 2800), (7.000, 7.300, 6000),
            (10.100, 10.150, 1000), (14.000, 14.350, 6000), (18.068, 18.168, 6000), (21.000, 21.450, 6000),
            (24.890, 24.990, 6000), (28.000, 29.700, 20000), (50.000, 54.000, 30000),
            (144.000, 148.000, 30000)]
CA_60M_CHANNELS = [5.332, 5.348, 5.373, 5.405]     # centre frequencies, 2.8 kHz bandwidth
US_CLASSES = ["Extra", "Advanced", "General", "Technician"]
CA_CLASSES = ["Basic with Honours", "Basic + Morse", "Basic + Advanced", "Basic only"]

# Country rule sets. The choice decides which licence classes are offered, which rules are
# checked before transmitting and which rules are cited in prompts. The modem, protocol and
# network are identical for every country, so stations under different rules interoperate.
COUNTRIES = {
    "US": dict(name="United States (FCC Part 97)", short="FCC", classes=US_CLASSES, default="General"),
    "CA": dict(name="Canada (ISED: Radiocommunication Regulations, RBR-4)", short="ISED", classes=CA_CLASSES,
               default="Basic with Honours"),
}

# What each country's rules say and what HF Courier does about it (shown in Settings > Rules...).
RULES_TEXT = {
    "US": [
        ("Bandwidth - 97.307(f)", "HF data up to 2.8 kHz. HF Courier is 500 Hz wide."),
        ("Data segments - 97.305", "Outside your licence class's data segments, a reminder shows before "
                                   "sending (Send anyway / Cancel)."),
        ("Automatic control - 97.221", "HF Courier doesn't guess whether you're at the station. What it does on its "
                                       "own (relaying, answering roll calls, Call Out timer) is set by you in "
                                       "Settings; automatic-control rules are the operator's responsibility."),
        ("Station ID - 97.119", "Callsign in every link, roll call, check-in, Find and broadcast frame. The "
                                "separate ID (default every 10 min and at the end) is set in Settings."),
        ("No encryption - 97.113(a)(4)", "HF Courier never encrypts. What you send is your responsibility."),
        ("Public technique - 97.309(a)(4)", "PROTOCOL.md and the source code are included."),
        ("EMERGENCY button", "Puts your station first in line to transmit."),
    ],
    "CA": [
        ("Bands and bandwidth - RBR-4 Schedule I", "No legal data sub-bands: any part of a band within its "
                                                   "bandwidth limit (1 kHz on 30 m). HF Courier is 500 Hz wide. "
                                                   "Please follow the voluntary RAC band plan."),
        ("Qualification below 30 MHz - RBR-4", "Basic only: no HF. Honours, Morse or Advanced: all HF bands."),
        ("Station ID - RBR-4", "Start and end of each exchange and at least every 30 min. HF Courier IDs every "
                               "frame type; in Canadian mode the separate ID goes at least every 30 min "
                               "(0 or a longer setting counts as 30). No HF Courier transmitting on 60 m."),
        ("Retransmission - RBR-4 s.11", "Automatic retransmission below 29.5 MHz only of signals from "
                                        "HF-qualified operators. Relaying is on only when you turn Network ON."),
        ("Codes and ciphers - Regs s.47", "Only codes that are not secret. HF Courier's codes are public "
                                          "(PROTOCOL.md)."),
        ("Emergencies - Regs s.48", "Emergency messages for a person, government or relief organization, "
                                    "amateur stations only."),
    ],
}


def country(cfg):
    c = cfg.get("country")
    if c in COUNTRIES:
        return c
    return "CA" if str(cfg.get("license_class", "")).startswith("Canada") else "US"


BANDS = [("160m", 1.8, 2.0), ("80m", 3.5, 4.0), ("60m", 5.25, 5.45), ("40m", 7.0, 7.3), ("30m", 10.1, 10.15),
         ("20m", 14.0, 14.35), ("17m", 18.068, 18.168), ("15m", 21.0, 21.45), ("12m", 24.89, 24.99),
         ("10m", 28.0, 29.7), ("6m", 50.0, 54.0), ("2m", 144.0, 148.0)]


def fmt_age(sec):
    sec = max(0.0, float(sec or 0))
    if sec < 90:
        return "now"
    if sec < 5400:
        return "%d min ago" % round(sec / 60)
    return "%.0f h ago" % (sec / 3600)


def js8_entries(ents):
    """Heard list for a JS8 message: 'CALL SNR HHMM' (UTC) x up to 3, e.g. 'W7MID -05 1830'."""
    out = []
    for c, snr, age in ents:
        t = time.gmtime(time.time() - age)
        out.append("%s %+03d %02d%02d" % (c, int(round(snr)), t.tm_hour, t.tm_min))
    return " ".join(out)


def band_of(hz):
    """Band name ('40m') for a dial frequency in Hz, or None."""
    try:
        mhz = float(hz) / 1e6
    except (TypeError, ValueError):
        return None
    for name, lo, hi in BANDS:
        if lo <= mhz <= hi:
            return name
    return None


def is_canada(cfg):
    return country(cfg) == "CA"


def canadian_call(call):
    c = str(call or "").upper()
    return c[:2] in ("VA", "VE", "VO", "VY", "CY", "CF", "CG", "CH", "CJ", "CK", "CZ", "XJ", "XK", "XL", "XM",
                     "XN", "XO")


def ca_band_ok(cfg, lo, hi):
    """(ok, reason) for a Canadian operator: inside an RBR-4 band, within its bandwidth, and
    qualified for HF."""
    bw_hz = (hi - lo) * 1e6
    if hi <= 30.0 and cfg.get("license_class") in ("Basic only", "Canada: Basic only"):
        return False, ("Basic Qualification alone does not permit transmitting below 30 MHz (RBR-4 s.3; needs "
                       "Honours, Morse Code or Advanced). Change 'Licence' in Settings if you hold one of those.")
    if lo < 5.45 and hi > 5.25:
        # 1.9.10: 60 m in Canada (RBR-4 condition C21) allows only certain emission designators;
        # HF Courier's 500 Hz signal may not be one of them, so HF Courier doesn't transmit there
        return False, "HF Courier doesn't transmit on 60 m in Canada (RBR-4 limits 60 m to set emission types)"
    for a, b, maxbw in CA_BANDS:
        if a <= lo and hi <= b:
            if bw_hz > maxbw:
                return False, "signal is wider than the %d Hz RBR-4 limit for this band" % maxbw
            return True, ""
    for c in CA_60M_CHANNELS:
        if c - 0.0014 <= lo and hi <= c + 0.0014:
            return True, ""
    return False, ("signal would be at %.4f-%.4f MHz, outside the Canadian amateur bands" % (lo, hi))


SEND_OK_HZ = 500.0      # a dial that moved less than this is still the same frequency


def send_ok(cfg, dial_hz):
    """2.0.8: did the operator answer Send anyway on this frequency? cfg["send_ok"] is the dial (Hz) it was
    said on, or "unknown" when the dial couldn't be read. Never saved, never logged."""
    v = cfg.get("send_ok")
    if v is None:
        return False
    if v == "unknown" or dial_hz is None:
        return v == "unknown" and dial_hz is None
    return abs(float(v) - float(dial_hz)) < SEND_OK_HZ


def rf_span(dial_hz, span=None):
    """RF range (MHz) our signal occupies for a USB dial frequency in Hz."""
    lo, hi = span or (SIG_LO_HZ, SIG_HI_HZ)
    return (dial_hz + lo) / 1e6, (dial_hz + hi) / 1e6


def in_segments(lo, hi, segs):
    return any(a <= lo and hi <= b for a, b in segs)


def tx_check(cfg, dial_hz, mode, attended=True, span=None):
    """Decide whether we may transmit. Returns (policy, reason):
       'ok'    - anything may be sent
       'block' - wait for the operator: the friendly reminder shows, with Send anyway / Cancel
    2.0.8: "Send anyway" (cfg["send_ok"], memory only) holds until the frequency changes. EMERGENCY has
    nothing to do with it any more: it only puts the station first in line.
    HF Courier never decides whether the operator is at the station: what the station does on its
    own is set by the operator in Settings, and the operator is responsible for it."""
    if cfg.get("audio_mode") == "lan":
        return "ok", ""
    if send_ok(cfg, dial_hz):               # the operator said Send anyway on this frequency
        return "ok", ""
    if dial_hz is None:
        if cfg.get("freq_unknown") == "allow":
            return "ok", ""
        return "block", ("can't read the dial frequency from flrig, so HF Courier can't confirm you're in a "
                         "data segment (Settings: 'If the frequency is unknown')")
    m = str(mode or "").upper()
    if "LSB" in m or m.endswith("-L") or m in ("CW", "CW-R", "AM", "FM", "WFM", "RTTY", "RTTY-R"):
        return "block", "radio is in %s mode; HF Courier needs USB / DATA-U" % mode
    lo, hi = rf_span(dial_hz, span)
    if is_canada(cfg):
        ok, why = ca_band_ok(cfg, lo, hi)
        if not ok:
            return "block", why
        return "ok", ""
    cls = cfg.get("license_class", "General")
    if not in_segments(lo, hi, DATA_SEGMENTS.get(cls, DATA_SEGMENTS["General"])):
        return "block", ("signal would be at %.4f-%.4f MHz, outside the data segments for %s %s licensee"
                          % (lo, hi, "an" if cls[0] in "AEIOU" else "a", cls))
    return "ok", ""


def plain_where(why):
    """' Your signal would be at 8.1153-8.1177 MHz.' from a tx_check reason (no rule numbers), or ''."""
    m = re.search(r"at (\d+\.\d+)-(\d+\.\d+) MHz", str(why or ""))
    return " Your signal would be at %s-%s MHz." % m.groups() if m else ""


def tx_block_is_band(why):
    """True when tx_check stopped for band/segment/licence privileges (not for the radio's mode
    or an unknown frequency)."""
    w = str(why or "")
    return bool(w) and "mode; HF Courier needs" not in w and "can't read the dial frequency" not in w


SHARE_FOLDERS = (("courier_dir", "HF Courier"), ("flamp_dir", "FLAMP"), ("flmsg_dir", "FLMSG"))


def share_dir(cfg, key):
    """2.0.1: a shared-files folder from Settings > Shared files ('' if not set). The HF Courier
    folder defaults to HFCourier/files."""
    d = str((cfg or {}).get(key) or "").strip()
    if not d and key == "courier_dir":
        d = os.path.join(app_home(cfg), "files")
    return d


def folder_files(d):
    """Files in a folder (not subfolders), names sorted. [] if it isn't there."""
    try:
        return sorted((os.path.join(d, n) for n in os.listdir(d) if os.path.isfile(os.path.join(d, n))
                       and not n.startswith(".")), key=lambda p: os.path.basename(p).lower())
    except OSError:
        return []


def file_id(data):
    """2.0.1: short ID for a shared file, from its contents (same file = same ID at every station).
    Stand-in until FLMSG/FLAMP IDs are settled."""
    import hashlib
    h = hashlib.sha1(data).digest()
    a = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    n = int.from_bytes(h[:3], "big")
    return "".join(a[(n >> s) & 31] for s in (15, 10, 5, 0))


def open_folder(d):
    os.makedirs(d, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(d)
    elif sys.platform == "darwin":
        import subprocess
        subprocess.Popen(["open", d])
    else:
        import subprocess
        subprocess.Popen(["xdg-open", d])


def app_home(cfg=None):
    """HF Courier's data folder (the folder holding 'received'), e.g. ~/HFCourier."""
    rx = (cfg or {}).get("rx_dir") or os.path.join(os.path.expanduser("~"), "HFCourier", "received")
    return os.path.dirname(rx)


def emergency_active(cfg):
    try:
        v = float(cfg.get("emergency_until", 0) or 0)
        return v == -1 or v > time.time()          # -1 = until the operator ends it
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ narrow check-in modem
def nb_channel_base(k):
    """Frequency of tone 0 for check-in channel k (0..6)."""
    return CENTER + (k - 3) * NB_CH_SPACING - 3.5 * NB_SPACING


def nb_clean(text, n):
    t = "".join(c if c in NB_CHARS else " " for c in str(text).upper())
    return t[:n]


def nb_pack(call, status):
    v = 0
    for c in nb_clean(call, 10).ljust(10) + nb_clean(status, CHECKIN_TEXT_MAX).ljust(CHECKIN_TEXT_MAX):
        v = v * 40 + NB_CHARS.index(c)
    d = v.to_bytes(NB_DATA_BYTES, "big")
    d += struct.pack(">H", binascii.crc_hqx(d, 0xFFFF))
    return bytes(rs(NB_RS).encode(d))


NB_REPORT_BASE = 40 ** (10 + CHECKIN_TEXT_MAX)   # values above every check-in = SNR report


def call_hash(call):
    """16-bit callsign hash used in SNR reports (0 is reserved for 'empty')."""
    return (zlib.crc32(str(call).upper().encode()) & 0xFFFF) or 1


def _age_code(age_s):
    m = max(0.0, float(age_s or 0)) / 60.0
    for i, e in enumerate(AGE_EDGES_MIN):
        if m < e:
            return i
    return len(AGE_EDGES_MIN)


def _age_seconds(code):
    lo = AGE_EDGES_MIN[code - 1] if code > 0 else 0
    hi = AGE_EDGES_MIN[code] if code < len(AGE_EDGES_MIN) else 1440
    return 60.0 * (lo + hi) / 2


def nb_pack_report(reporter, entries):
    """Report (HFC? answer, roll-call report, Call Out): reporter hash + up to 3 x
    (heard-station hash 16 bits, SNR 5 bits in 2 dB steps, how long ago 4 bits).
    Fits the same 12 data bytes as a check-in: values above 40^18, marker bit 92."""
    v = (1 << 16) | call_hash(reporter)          # the 1 becomes the marker bit
    for i in range(NB_REPORT_N):
        if i < len(entries):
            c, snr = entries[i][0], entries[i][1]
            age = entries[i][2] if len(entries[i]) > 2 else 0
            sc = max(0, min(31, int(round((float(snr) + 30) / 2))))
            e = (call_hash(c) << 9) | (sc << 4) | _age_code(age)
        else:
            e = 0
        v = (v << 25) | e
    v += NB_REPORT_BASE
    d = v.to_bytes(NB_DATA_BYTES, "big")
    d += struct.pack(">H", binascii.crc_hqx(d, 0xFFFF))
    return bytes(rs(NB_RS).encode(d))


def nb_unpack(d):
    if struct.unpack(">H", d[NB_DATA_BYTES:NB_DATA_BYTES + 2])[0] != binascii.crc_hqx(d[:NB_DATA_BYTES], 0xFFFF):
        return None
    v = int.from_bytes(d[:NB_DATA_BYTES], "big")
    if v >= NB_REPORT_BASE:
        v -= NB_REPORT_BASE
        ents = []
        if v >> (16 + 25 * NB_REPORT_N) == 1:        # current format (with times)
            for i in range(NB_REPORT_N):
                e = (v >> (25 * (NB_REPORT_N - 1 - i))) & 0x1FFFFFF
                if e:
                    ents.append((e >> 9, ((e >> 4) & 31) * 2 - 30, _age_seconds(e & 15)))
            rep = (v >> (25 * NB_REPORT_N)) & 0xFFFF
            return ("#R%04X" % rep, ents)
        for i in range(NB_REPORT_N):                 # 1.9.x format (no times)
            e = (v >> (22 * (NB_REPORT_N - 1 - i))) & 0x3FFFFF
            if e:
                ents.append((e >> 6, (e & 63) - 30, 0.0))
        rep = v >> (22 * NB_REPORT_N)
        if rep >> 16:
            return None
        return ("#R%04X" % rep, ents)
    chars = []
    for _ in range(10 + CHECKIN_TEXT_MAX):
        v, r = divmod(v, 40)
        chars.append(NB_CHARS[r])
    if v:
        return None
    t = "".join(reversed(chars))
    call = t[:10].strip()
    return (call, t[10:].strip()) if valid_call(call) else None


def nb_build(call, status, chan, afc=0.0, coded=None):
    """Narrow check-in (or SNR report, if coded is given) on channel chan, shifted by afc Hz."""
    coded = coded if coded is not None else nb_pack(call, status)
    vals = bits_to_values(bytes_to_bits(coded), 3)
    tones = list(COSTAS) + [inv_gray(int(v)) for v in vals] + list(COSTAS)
    f0 = nb_channel_base(chan) + afc
    tw = ToneWriter()
    for t in tones:
        tw.tone(f0 + t * NB_SPACING, NB_SPS)
    x = tw.get()
    ramp = int(0.01 * FS)
    x[:ramp] *= np.linspace(0, 1, ramp)
    x[-ramp:] *= np.linspace(1, 0, ramp)
    return x.astype(np.float32)


def nb_snr(x, s0, f0, d):
    r = nb_fit(x, s0, f0, d)
    return None if r is None else r["snr"]


def nb_subtract(x, fit):
    """Remove a decoded narrow signal from x (in place), symbol by symbol: least-squares fit of
    the known tone (amplitude and phase) in each symbol window. Lets the decoder find a weak
    station right next to a strong one."""
    N = NB_SPS
    n = np.arange(N)
    for i, t in enumerate(fit["tones"]):
        a = fit["start"] + i * N
        if a < 0 or a + N > len(x):
            continue
        w = 2 * np.pi * (fit["f"] + t * NB_SPACING) * n / FS
        c, s_ = np.cos(w), np.sin(w)
        seg = x[a:a + N]
        A = np.dot(seg, c) / np.dot(c, c)
        B = np.dot(seg, s_) / np.dot(s_, s_)
        x[a:a + N] = seg - (A * c + B * s_).astype(np.float32)


def nb_fit(x, s0, f0, d):
    """Accurate SNR (dB in 2500 Hz) of a decoded narrow signal. The tones that were sent are
    rebuilt from the decoded data d; timing and frequency are refined so the symbol windows line
    up exactly (no leakage from neighbouring symbols); noise is the median power of tone bins at
    least two tones away from the one being sent (robust to a signal in the next channel).
    Returns None if the signal isn't fully inside x."""
    N = NB_SPS
    vals = bits_to_values(bytes_to_bits(bytes(rs(NB_RS).encode(bytearray(d)))), 3)
    tones = np.array(list(COSTAS) + [inv_gray(int(v)) for v in vals] + list(COSTAS))
    nsym = len(tones)
    n = np.arange(N)
    x = np.asarray(x, np.float32)
    seq = tones * NB_SPACING

    def segs(start):
        if start < 0 or start + nsym * N > len(x):
            return None
        return x[start:start + nsym * N].reshape(nsym, N)

    def phas(f):
        return np.exp(-2j * np.pi * np.outer(f + seq, n) / FS).astype(np.complex64)

    def energy(sg, ph):
        return float(np.sum(np.abs(np.einsum("ij,ij->i", sg, ph)) ** 2))

    ph0 = phas(f0)
    best = None
    for step, span in ((16, NB_SPS // 8), (2, 16)):
        c = s0 if best is None else best[1]
        for dd in range(-span, span + 1, step):
            sg = segs(c + dd)
            if sg is not None:
                e = energy(sg, ph0)
                if best is None or e > best[0]:
                    best = (e, c + dd)
    if best is None:
        return None
    sg = segs(best[1])
    em, e0, ep = energy(sg, phas(f0 - 1.0)), best[0], energy(sg, phas(f0 + 1.0))
    den = em - 2 * e0 + ep
    df = 0.5 * (em - ep) / den if den < 0 else 0.0
    fb = f0 + max(-1.5, min(1.5, df))
    # Hann-windowed tone powers: a strong signal in the next channel then only reaches our edge
    # tones (which the median ignores), and our own tone has nothing beyond +-1 tone
    pt = np.exp(-2j * np.pi * np.outer(fb + np.arange(NB_TONES) * NB_SPACING, n) / FS).astype(np.complex64)
    P = np.abs((sg * np.hanning(N).astype(np.float32)) @ pt.T) ** 2    # (nsym, 8) power per tone
    ps = P[np.arange(nsym), tones].mean()
    far = np.abs(np.arange(NB_TONES)[None, :] - tones[:, None]) >= 2
    pn = float(np.median(P[far])) / math.log(2) + 1e-12             # median of noise power = mean x ln2
    # Hann: coherent gain 1/2, noise gain 3/8 -> SNR(2500 Hz) = 4.8 * Ps / (N * Pn)
    snr = 10 * math.log10(max(ps - pn, 1e-9 * pn) / pn * 4.8 / N)
    return dict(snr=snr, start=best[1], f=fb, tones=tones)


def nb_decode(x, max_sigs=12, _second=False, _seen=None, center=CENTER, info=None):
    """Find and decode every narrow check-in in x (any frequency in the passband).
    Returns list of dict(call, status, snr, freq). After a first pass, the signals found are
    subtracted and the rest is decoded again, so a weak station next to a strong one is found."""
    hop, nfft = NB_SPS // 4, 2 * NB_SPS            # 32 ms steps, 3.9 Hz bins
    x = np.asarray(x, np.float32)
    nfr = (len(x) - NB_SPS) // hop + 1
    M = nfr - 4 * (NB_NSYM - 1)
    if M < 1:
        return []
    binhz = FS / nfft
    bmin = int((center - BW / 2 - 25) / binhz)
    bmax = int((center + BW / 2 + 25) / binhz)
    frames = np.lib.stride_tricks.sliding_window_view(x, NB_SPS)[::hop][:nfr]
    S = np.fft.rfft(frames, nfft, axis=1)[:, bmin:bmax]
    P = (S.real ** 2 + S.imag ** 2).astype(np.float64)
    nb = P.shape[1] - 2 * (NB_TONES - 1)
    sync = [(s, COSTAS[s]) for s in range(7)] + [(7 + NB_DATA_SYMS + s, COSTAS[s]) for s in range(7)]
    num = np.zeros((M, nb))
    den = np.zeros((M, nb))
    for si, c in sync:
        rows = P[4 * si: 4 * si + M]
        num += rows[:, 2 * c: 2 * c + nb]
        for k in range(NB_TONES):
            den += rows[:, 2 * k: 2 * k + nb]
    score = num / (den / NB_TONES + 1e-12)
    out, seen = [], (_seen if _seen is not None else set())
    fits, bad = [], []
    for _ in range(max_sigs):
        t0, b0 = np.unravel_index(np.argmax(score), score.shape)
        if score[t0, b0] < 2.2:
            break
        top = score[t0, b0]
        lo, hi = max(0, b0 - 9), min(nb, b0 + 10)
        score[:, lo:hi] = 0                       # one signal per ~35 Hz
        idx = 4 * (7 + np.arange(NB_DATA_SYMS)) + t0
        tp = P[idx][:, b0 + 2 * np.arange(NB_TONES)]
        pos = np.argmax(tp, 1)
        srt = np.sort(tp, 1)
        conf = (srt[:, -1] - srt[:, -2]) / (srt[:, -1] + 1e-12)
        vals = [gray(int(p)) for p in pos]
        bits = values_to_bits(vals, 3)[:NB_CODED * 8]
        coded = np.packbits(bits).tobytes()
        bconf = np.repeat(conf, 3)[:NB_CODED * 8].reshape(-1, 8).min(1)
        d = rs_decode_soft(coded, bconf, NB_RS)
        res = nb_unpack(d) if d is not None else None
        if res is None:
            if info is not None and top >= NB_CLASH:               # a real signal's start and end, but unreadable:
                bad.append((bmin + b0) * binhz + 3.5 * NB_SPACING)      # two stations on the same spot?
            continue
        if res[0] in seen:
            continue
        seen.add(res[0])
        fit = nb_fit(x, int(t0) * hop, (bmin + b0) * binhz, d)
        snr = fit["snr"] if fit else None
        if fit:
            fits.append(fit)
        if snr is None:                           # signal cut off at the edge of x: rough estimate
            sig = srt[:, -1].mean()
            noise = srt[:, :-1].mean() + 1e-12
            snr = 10 * math.log10(max(sig - noise, 1e-9) / noise * 3.2 / NB_SPS)
        f = (bmin + b0) * binhz + 3.5 * NB_SPACING
        if res[0].startswith("#R"):
            out.append(dict(report=True, rep=int(res[0][2:], 16), entries=res[1], snr=snr, freq=f))
        else:
            out.append(dict(call=res[0], status=res[1], snr=snr, freq=f))
    if not _second and fits and (info is not None or max(f_["snr"] for f_ in fits) > 3.0):
        xr = x.copy()
        for f_ in fits:
            nb_subtract(xr, f_)
        if info is not None:              # count clashes in what's left: a strong signal's edges look like one
            info["got"] = [f_["f"] + 3.5 * NB_SPACING for f_ in fits]
        bad = []
        out += nb_decode(xr, max_sigs, _second=True, _seen=seen, center=center, info=info)
    elif info is not None:
        spots = []
        for f in sorted(bad):
            if all(abs(f - g) > 40 for g in info.get("got", [])) and (not spots or f - spots[-1] > 45):
                spots.append(f)
        info["clash"] = len(spots)
    return out


# ------------------------------------------------------------------ demodulator
class Frame:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def __repr__(self):
        return "<%s lvl=%d sid=%d seq=%d plen=%d ok=%s snr=%.1f>" % (
            TNAMES.get(self.type, self.type), self.lvl, self.sid, self.seq, self.plen,
            self.payload is not None, self.snr)


def mfsk_demod(x, order, foff):
    """x: samples exactly nsym*sps long. Returns values, per-symbol confidence, power matrix."""
    _, sps, freqs = mfsk_params(order)
    nsym = len(x) // sps
    X = x[:nsym * sps].reshape(nsym, sps)
    n = np.arange(sps)
    E = np.exp(-2j * np.pi * (freqs[:, None] + foff) * n[None, :] / FS)
    P = np.abs(X @ E.T) ** 2
    idx = np.argmax(P, 1)
    srt = np.sort(P, 1)
    conf = (srt[:, -1] - srt[:, -2]) / (srt[:, -1] + 1e-12)
    vals = np.array([gray(int(i)) for i in idx])
    return vals, conf, P


def _fmt_ranges(idx):
    out, i = [], 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and idx[j + 1] == idx[j] + 1:
            j += 1
        out.append(str(idx[i]) if i == j else "%d-%d" % (idx[i], idx[j]))
        i = j + 1
    return " ".join(out)


def _parse_ranges(txt):
    out = []
    for part in txt.split():
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                out.extend(range(int(a), min(int(b), int(a) + 64) + 1))
            else:
                out.append(int(part))
        except ValueError:
            continue
    return out[:64]


def shift_audio(x, df):
    """Move a whole transmission by df Hz (single-sideband shift)."""
    from scipy.signal import hilbert
    n = np.arange(len(x))
    return np.real(hilbert(x) * np.exp(2j * np.pi * df * n / FS)).astype(np.float32)


class Shifter:
    """Streaming frequency shift (received audio, block by block) with a Hilbert FIR."""

    def __init__(self, df, ntaps=129):
        from scipy.signal import lfilter_zi
        self.df = df
        m = np.arange(ntaps) - ntaps // 2
        h = np.zeros(ntaps)
        odd = m % 2 != 0
        h[odd] = 2.0 / (np.pi * m[odd])
        self.h = h * np.hamming(ntaps)
        self.zi = np.zeros(ntaps - 1)
        self.dz = np.zeros(ntaps // 2)
        self.n = 0

    def __call__(self, x):
        from scipy.signal import lfilter
        x = np.asarray(x, float)
        q, self.zi = lfilter(self.h, 1.0, x, zi=self.zi)
        xd = np.concatenate([self.dz, x])
        i, self.dz = xd[:len(x)], xd[len(x):]
        t = (self.n + np.arange(len(x))) / FS
        self.n += len(x)
        w = 2 * np.pi * self.df * t
        return (i * np.cos(w) - q * np.sin(w)).astype(np.float32)


class Receiver:
    """Streaming receiver: finds preambles (the pattern names the frame format), then decodes
    the coded block. Several candidates can be pending at once, so a false sync never blinds
    it to a real frame starting a moment later."""

    THRESH = 2.4
    BUSY_SCORE = 3.2
    BUSY_LBT = 3.0

    def __init__(self):
        self.buf = np.zeros(0, np.float32)
        self.base = 0
        self.search_pos = 0
        self.cands = []
        self.pats = np.array(PRE_PATTERNS)           # (formats, 14)
        self.want_payload = None      # optional filter(header) -> bool (OFDM data of others)
        self.memo = {}                # H4: soft values of failed blocks, for combining with a repeat
        self.skip_data = None         # optional () -> bool: skip decoding data frames (not ours)

    @property
    def end(self):
        return self.base + len(self.buf)

    @property
    def busy(self):
        return bool(self.cands)          # a frame may be arriving (used for turn-taking in a link)

    @property
    def busy_real(self):
        """2.0.4: a frame may be arriving that a real HF Courier frame could be: its expected end is
        no more than FRAME_MAX_S away. A 'maybe a frame' claiming more (a false header, a frame cut up
        by network delays) never finishes and is ignored for turn-taking."""
        lim = self.end + int(FRAME_MAX_S * FS)
        return any(c.get("need", 0) <= lim for c in self.cands)

    BUSY_LINK = 2.7

    def busy_link(self, weak=False):
        """2.0.9: in a link: is a real HF Courier signal arriving? Voices on the frequency look a little like
        one (44% of the time at the lowest score, 2% at this one), and they must not hold up a transfer.
        weak: the other station is near the limit, so take the faint ones seriously too."""
        lim = self.end + int(FRAME_MAX_S * FS)
        th = 0.0 if weak else self.BUSY_LINK
        return any(c.get("need", 0) <= lim and c["score"] >= th for c in self.cands)

    @property
    def busy_strong(self):
        # for listen-before-talk when idle: a preamble well above what noise produces (noise peaks
        # at ~2.6, real frames score 3.8+ at -6 dB), so starting a transmission isn't held up by noise
        return any(c["score"] >= self.BUSY_LBT for c in self.cands)

    def reset(self):
        self.base = self.end
        self.buf = np.zeros(0, np.float32)
        self.search_pos = self.base
        self.cands = []

    def seg(self, a, n):
        i = a - self.base
        if i < 0:
            return None
        s = self.buf[i:i + n]
        return s if len(s) == n else None

    def feed(self, x):
        self.buf = np.concatenate([self.buf, np.asarray(x, np.float32)])
        out = []
        while True:
            c = self._search()
            if c is None:
                break
            self.cands.append(c)
        done_upto = None
        for c in sorted(list(self.cands), key=lambda c: c["pos"]):
            if c not in self.cands:
                continue
            if self.end < c["need"]:
                continue
            f = self._decode(c)
            self.cands.remove(c)
            if f is None:
                continue
            out.append(f)
            fend = f.ppos + f.nsamp
            # a real frame: drop other candidates inside it, resume searching after it
            self.cands = [o for o in self.cands if not (c["pos"] - 256 <= o["pos"] < fend - 256)]
            self.search_pos = max(self.search_pos, fend - 256)
            done_upto = fend
        keep = self.search_pos - 2048
        for c in self.cands:
            keep = min(keep, c["pos"] - 2048)
        if keep > self.base:
            cut = min(keep - self.base, len(self.buf))
            self.buf = self.buf[cut:]
            self.base += cut
        return out

    def _search(self):
        start = self.search_pos - self.base
        if start < 0:
            start = 0
            self.search_pos = self.base
        x = self.buf[start:len(self.buf) - 32]
        nfr = (len(x) - 128) // 16 + 1
        M = nfr - 8 * (PRE_NSYM - 1)
        if M <= 16:
            return None
        idx = np.arange(nfr)[:, None] * 16 + np.arange(128)
        S = np.fft.rfft(x[idx], 512, axis=1)[:, 60:135]
        P = S.real ** 2 + S.imag ** 2
        rows = np.arange(M)[:, None] + 8 * np.arange(PRE_NSYM)[None, :]
        best = np.zeros(M)
        bk = np.zeros(M, int)
        bp = np.zeros(M, int)
        ii = np.arange(PRE_NSYM)[None, :]
        for ki, k in enumerate(range(-3, 4)):
            T = P[:, 36 + (np.arange(7) - 3) * 4 + k]
            T = T / (T.mean(1, keepdims=True) + 1e-12)       # each symbol on its own: 1 = noise, 7 = clean
            Tr = T[rows]                                     # (M, 14, 7)
            sc = Tr[:, ii, self.pats].sum(2) / PRE_NSYM      # (M, patterns)
            pm = sc.argmax(1)
            v = sc[np.arange(M), pm]
            better = v > best
            best[better], bk[better], bp[better] = v[better], ki, pm[better]
        above = np.nonzero(best > self.THRESH)[0]
        if len(above) == 0:
            self.search_pos += (M - 16) * 16
            return None
        i0 = above[0]
        span = PRE_LEN // 16                                 # best alignment within one preamble length
        if i0 + span > M:
            self.search_pos += i0 * 16
            return None
        j = i0 + int(np.argmax(best[i0:i0 + span]))
        pos, foff, pid = self.search_pos + j * 16, (bk[j] - 3) * 15.625, int(bp[j])
        self.search_pos = pos + PRE_LEN // 2                 # keep looking (false syncs happen)
        pos, foff = self._refine(pos, foff, pid)
        fm = FORMATS[pid]
        need = pos + PRE_LEN + (cw_samples(OFDM_HDR) if "ofdm" in fm else cw_samples(fm)) + 64
        return dict(pos=pos, foff=foff, pid=pid, score=float(best[j]), need=need, stage="cw")

    def _pre_metric(self, pos, foff, pid, fine=False):
        x = self.seg(pos, PRE_LEN)
        if x is None:
            return -1, 0
        X = x.reshape(PRE_NSYM, PRE_SPS)
        f = np.array([pre_freq(t) for t in PRE_PATTERNS[pid]]) + foff
        n = np.arange(PRE_SPS)
        E = np.exp(-2j * np.pi * f[:, None] * n[None, :] / FS)
        if not fine:
            return np.sum(np.abs(np.sum(X * E, 1)) ** 2), 0
        h = PRE_SPS // 2
        A1 = np.sum(X[:, :h] * E[:, :h], 1)
        A2 = np.sum(X[:, h:] * E[:, h:], 1)
        z = np.sum(A2 * np.conj(A1))
        return 0, np.angle(z) * FS / (2 * np.pi * h)

    def _refine(self, pos, foff, pid):
        def tbest(p, f, span, step):
            best = (-1, p)
            for d in range(-span, span + 1, step):
                e, _ = self._pre_metric(p + d, f, pid)
                if e > best[0]:
                    best = (e, p + d)
            return best[1]
        pos = tbest(pos, foff, 12, 2)
        for _ in range(2):
            _, df = self._pre_metric(pos, foff, pid, fine=True)
            if abs(df) < 40:
                foff += df
        pos = tbest(pos, foff, 3, 1)
        return pos, foff

    def _decode(self, c):
        """Decode a candidate whose audio is complete. Returns a Frame or None."""
        pid, fm = c["pid"], FORMATS[c["pid"]]
        if pid in DATA_FORMATS and c["stage"] == "cw" and self.skip_data is not None and self.skip_data():
            return None             # someone else's data: it kept us "busy" while on the air; no decode
            h = c["frame"]
            h.payload = self._o2(h)
            return h
        cf = OFDM_HDR if "ofdm" in fm else fm
        cpos = c["pos"] + PRE_LEN
        x = self.seg(cpos, cw_samples(cf))
        if x is None:
            return None
        llr, P = cw_llr(x, cf, c["foff"])
        hb, segs = cw_decode(llr, cf, pid)
        good = lambda h, sg: h is not None and all(ok for ok, _ in sg)
        combined = False
        if not good(hb, segs):
            # 2.0.9: damaged. Try again without trusting the worst bursts, then together with earlier
            # damaged copies of the same block. Before, a copy whose header was readable was thrown
            # away, and a repeat's new header spoiled the sum.
            rob = cw_llr_robust(P, cf)
            h2, s2 = cw_decode(rob, cf, pid)
            if h2 is not None and (hb is None or sum(ok for ok, _ in s2) > sum(ok for ok, _ in segs)):
                hb, segs = h2, s2
            old = self.memo.get(pid)
            if old is not None and (len(old[1]) != len(rob) or self.end - old[0] > MEMO_S * FS
                                    or abs(old[2] - c["foff"]) >= 15):
                old = None
            if old is not None and not good(hb, segs):
                if hb is None:                          # an exact repeat (a call): add everything
                    hb, segs = cw_decode(rob + old[1], cf, pid)
                    combined = hb is not None
                if cf["nseg"] and not good(hb, segs):   # a repeat with a new header: add the data only
                    both = rob.copy()
                    db = cw_data_bits(cf, pid)
                    both[db] += old[1][db]
                    h2, s2 = cw_decode(both, cf, pid)
                    if h2 is not None and (hb is None or sum(ok for ok, _ in s2) > sum(ok for ok, _ in segs)):
                        hb, segs, combined = h2, s2, True
            if not good(hb, segs):
                self.memo[pid] = (self.end, rob if old is None else rob + old[1], c["foff"])
            if hb is None:
                return None
        if good(hb, segs):
            self.memo.pop(pid, None)
        htype, lf, sid, seq, plen, aux = struct.unpack(">BBBBHB", hb[:7])
        lvl, flags = lf >> 4, lf & 15
        bitmap = 0
        if htype == T_ACK:
            bitmap, plen, aux = (plen << 8) | aux, 0, 0
        if htype not in TNAMES or plen > 2400 or (lvl not in LEVELS and htype != T_ACK):
            return None
        sps = mod_params(cf["mod"])[1]
        snr = tone_snr(P, sps)
        ppos = cpos + cw_samples(cf)
        f = Frame(type=htype, lvl=lvl, flags=flags, sid=sid, seq=seq, plen=plen, aux=aux, snr=snr,
                  foff=c["foff"], ppos=ppos, bitmap=bitmap, chunks=[], o2snr=None, nsamp=0, payload=None,
                  fmt=pid, combined=combined)
        if "ofdm" in fm:
            L = LEVELS[fm["ofdm"]]
            f.lvl = fm["ofdm"]
            f.nsamp = o2_samples(plen, L["bps"], L["rate"]) if plen else 0
            if plen == 0:
                f.payload = b""
                return f
            if self.want_payload is not None and not self.want_payload(f):
                f.payload, f.skipped = None, True        # not for us: skip the (costly) decode
                return f
            self.cands.append(dict(pos=c["pos"], foff=c["foff"], pid=pid, score=99.0,
                                   need=ppos + f.nsamp + 64, stage="pay", frame=f))
            return None if not self._ready(f) else self._finish_o2(f)
        n = -(-plen // fm["cap"]) if fm["cap"] else 0
        f.chunks = [(ok, piece) for ok, piece in segs[:n]]
        if n and f.chunks:
            f.chunks[-1] = (f.chunks[-1][0], f.chunks[-1][1][:plen - (n - 1) * fm["cap"]])
        f.payload = b"".join(pc for _, pc in f.chunks) if all(ok for ok, _ in f.chunks) else None
        if plen == 0:
            f.payload = b""
        return f

    def _ready(self, f):
        return self.end >= f.ppos + f.nsamp + 64

    def _finish_o2(self, f):
        self.cands = [o for o in self.cands if o.get("frame") is not f]
        f.payload = self._o2(f)
        return f

    def _o2(self, h):
        L = LEVELS[h.lvl]
        x = self.seg(h.ppos, h.nsamp)
        if x is None:
            return None
        h.chunks, h.o2snr = o2_demod(x, h.ppos, h.plen, L["bps"], L["rate"], h.foff)
        return b"".join(c for _, c in h.chunks) if all(ok for ok, _ in h.chunks) else None


# ------------------------------------------------------------------ protocol engine
def level_for_snr(snr):
    lvl = 1
    for L, t in LEVEL_SNR.items():
        if snr >= t:
            lvl = L
    return lvl


def re_call(payload):
    """First callsign in a payload like 'W1AW>N0CALL' or 'W1AW|...'."""
    s = payload.decode("utf-8", "replace")
    for sep in (">", "|"):
        s = s.split(sep, 1)[0]
    return s


def valid_call(c):
    c = c.strip().upper()
    return c if 3 <= len(c) <= 10 and all(ch.isalnum() or ch == "/" for ch in c) else None


# 2.0.9: what an amateur callsign looks like: optional prefix/, prefix + digit(s) + suffix ending in a
# letter, optional /suffix. Only used to tell a real check-in from noise that passed the error check.
CALL_SHAPE = re.compile(r"^([A-Z0-9]{1,4}/)?([A-Z]{1,2}|[0-9][A-Z]{1,2}|[A-Z][0-9])[0-9]{1,3}[A-Z0-9]{0,3}[A-Z](/[A-Z0-9]{1,4})?$")


NETNOW_LIST = "On the network now"


def looks_like_call(c):
    return bool(CALL_SHAPE.match(c or ""))


class Engine:
    """Protocol state machine. Time is passed in, so it runs the same live or in simulation.

    Driver contract:
      feed(samples_8k, now)  -- received audio (not while transmitting)
      poll_tx(now)           -- returns 8 kHz audio to transmit, or None
      tx_done(now)           -- call when that transmission has finished
    """

    # retries (Settings > Speed & Links): default 3, the operator can raise it to 5
    @property
    def MAX_RETRIES(self):
        return max(1, min(5, int(cfg_float(self.cfg, "retries", 3))))

    @property
    def CONNECT_TRIES(self):
        return max(1, min(5, int(cfg_float(self.cfg, "retries", 3))))
    REPLY_DELAY = 0.3
    FOLLOW_WAIT = 2.0
    ID_INTERVAL = 570               # default; Settings 'Station ID every (min)' overrides it

    def __init__(self, cfg, emit=None):
        self.cfg = cfg
        self.emit = emit or (lambda ev, **kw: None)
        # one receiver per channel (1.9.7); self.rx is the one for the channel our session uses
        self.rxs = {}
        self.ch_dsp = {}
        self.sess_ch = 2              # channel of the current session (2 = main)
        self._tx_off = 0.0            # channel offset of the transmission being rendered
        self._fed = set()             # channels being listened to right now
        self.ch_energy = {c: deque(maxlen=5) for c in CH_OFF}
        self.ch_noise = {c: None for c in CH_OFF}
        self.edge_noise = {c: None for c in CH_OFF}
        self.ch_last_busy = {c: -1e9 for c in CH_OFF}    # last time each channel was in use
        self.pb_off = set()           # channels outside the radio's receive filter (passband check)
        self.in_sh = None
        self._main_hz = None
        self.serve = {}
        self.fill = None
        self.state = "idle"
        self._session_only = False
        self._setup_channels()
        self.ctrlq = deque()          # unconnected frames waiting (CQ, beacon, unproto)
        self.msgq = deque()           # outgoing application messages
        self.energy = deque(maxlen=5)
        self.noise_floor = None
        self.tx_busy = False
        self.last_id = -1e9
        self.msg_counter = random.randint(0, 255)
        self.roster = [c for c in (cfg.get("roster") or []) if valid_call(c)]
        self.checkin_at = None        # time of our check-in slot
        self.checkin_ncs = None
        self.checkin_chan = 0
        self.report_at = None         # time of our SNR report slot (roll call with sound-off)
        self.rc_seen = set()          # stations heard checking in during the current roll call
        self.nbm = None               # always-on narrow-channel listener (Call Outs, missed roll calls)
        self.nb_seen = {}             # narrow decodes already handled (key -> time)
        self.nb_txq = []              # narrow transmissions waiting for their JS8 period
        self.hidden_rc = None         # heard roll-call replies without hearing the roll call itself
        self.last_callout = -1e9
        self.rc_start_at = 0.0        # roll call waits for the next JS8 period
        self.rc_gap = ROLLCALL_GAP
        self.checkin_afc = 0.0
        self.nb = None                # narrow check-in window we are listening to
        self.heard = {}               # call -> (time, snr) heard directly        } for the band
        self.links = {}               # (from, to) -> (snr, time): "to" heard "from" at snr } in use
        self.band = None              # current band ('40m'); readings on another band don't count
        self._bands = {}              # band -> (heard, links, routes, dead)
        self._station_emit = {}       # call -> last time we told the GUI about it
        self.seen_q = {}              # FIND query id -> copies heard
        self.timed = []               # [fire_at, frame, qid, meta] delayed FIND/FOUND frames
        self.fill = None              # file fill we asked for (requester)
        self.serve = {}               # file fills we help with (holder): qid -> state
        self.fill_tx = None           # holder: (due, frames, shift Hz)
        self.offer_tx = None          # holder: our offer, waiting for our turn (1.9.11)
        self.tx_span = None           # audio range (Hz) of the transmission being made
        self._frame_sid = 0
        self.find_pending = {}        # target -> dict(qid, until)
        self.js8_find = {}            # target -> qid of a search sent through JS8Call
        self.js8 = None               # JS8Link when JS8Call is running
        self.js8_out = []             # [(send_at, text, meta)] replies waiting for their moment
        self.js8_queries = {}         # caller -> time we heard its HFC?
        self.js8_hidden = None        # heard HFC answers without hearing the HFC? itself
        self.js8_last_hfl = -1e9
        self.routes = {}              # target -> (relays, time)        (per band)
        self.waiting = {}             # target -> [items waiting for a route]
        self.fwdq = []                # items to deliver: dict(next, body, tries, not_before, ...)
        self.auto_batch = None        # items being delivered on the current auto link
        self.now_feed = 0.0
        self.policy = None            # callable(now) -> (policy, reason); see tx_check()
        self._last_why = None
        self.id_pending = False
        self.failed = []              # Outbox: messages that could not be delivered (never dropped)
        self.dead = {}                # (a, b) sorted pair -> time until which that hop is avoided
        self.fwdbox = []              # traffic held for other stations (Forward box)
        self.d2d_out = {}             # "QID>DEST" -> wall time: delivered, to mention in our next notes
        self.cc_out = {}              # dest -> time: we offered to carry traffic for dest
        self.holders = {}             # dest -> {holder: time}: who said they hold traffic for dest
        self.pickups = {}             # holder -> time: holds traffic for us
        self._pickup_asked = {}
        self.js8_relays = {}
        # 1.9.7: blocks of Get file transfers heard by this station (any of them), and FLMSG
        self.partials = {}           # "name|sha" -> dict(name, size, sha, blocks{idx: bytes}, ...)
        self.ov_q = {}               # file request id -> dict(name, req, size, sha) heard on the air
        self.ov_sid = {}             # frame sid -> request id (from FILL frames heard)
        self._partials_dirty = False
        self.fldigi = None
        self.fl_text = ""            # fldigi text not yet searched for forms
        self.fl_copies = {}          # (name, checksum) -> [damaged copies]
        self.fl_done = set()
        self.wall = time.time            # wall clock (the simulator gives engines a faster one)
        self._wl_logged = {}
        self.archive = deque(maxlen=300)   # delivered / handed on / D2D heard / expired
        self.force_tx = False         # operator said "transmit anyway" (busy channel)
        self.busy_since = None
        self._prompted = set()        # prompts already shown for the current situation
        self.rc_active = False        # we are NCS and listening to slots
        self.rc_until = 0.0
        self.rc_heard = {}
        self.rc_pending = None
        self.rc_round = 0             # NCS: 0 = main roll call, 1-2 = second-chance groups
        self.checkin_tries = 0
        # 2.0.9: fast roll call
        self.rc_fast = 0              # NCS: spots in our roll call (14, or 7 on channel 2 only); 0 = the old kind
        self.rc_told = set()          # stations already in a list we sent
        self.rc_clash = 0             # spots where stations landed on each other in this group
        self.rc_done_t = -1e9         # when our last roll call ended
        self.rc_js8_until = None      # JS8 part of our roll call: collecting answers until this time
        self._rc_js8_due = False
        self._after_tx = []           # JS8 texts to send once our own signal has gone out
        self.checkin_ch = 2
        self.checkin_spot = None
        self.logged_by = {}           # net control -> time it last logged us (so we answer once)
        self.net_now = {}             # call -> dict(t, snr, via): on the network since the last roll call
        self._nn_dirty = False
        # 1.9.9
        self.asks = {}                # key -> pending "Send now?" question for the operator
        self.tx_log = deque(maxlen=400)   # (start, end) of our key-ups, for the TX duty limit
        self._tx_start = None
        self.last_file_tx = -1e9      # when our radio last sent a file (cooldown)
        self.lim_override = False     # operator said "Send now anyway" (one file delivery)
        self._limit_state = None
        self.ch_link_seen = {c: -1e9 for c in CH_OFF}   # another HF Courier link decoded on this channel
        self.link_who = {}                              # channel -> (call, call, time): whose link it is
        self._op_press = -1e9                           # the operator last pressed something that transmits
        self._busy_said = None
        self.rig_other = -1e9                           # 2.0.10: another program had the radio keyed (flrig) just now
        self.force_rig = False                          # Transmit anyway: also over another program
        self._list_due = -1e9                           # a roll call's list is expected until this time
        self.rx_qids = {}             # queue IDs of messages delivered to us -> wall time (HAVE?)
        self.rx_partial = {}          # "QID|sha" -> cut-off incoming message we can resume
        self.rx_next_key = None
        self.have_wait = None         # HAVE? sent on this link, waiting for the answer
        self.checkin_offer = None     # Network OFF: roll-call check-in waiting for the operator
        # 2.0.6: not tying up the radio on paths that don't work
        self.link_items = []          # messages queued while already linked to that station (resumable)
        self.call_rounds = {}         # call -> times of unanswered rounds of calls (last hour)
        self.oneway = {}              # call -> when it looked one-way (we hear it, it doesn't answer)
        self._js8_ans = {}            # call -> times we answered its JS8 searches
        self._js8_quiet = {}          # call -> stay quiet to its JS8 searches until this time
        self._our_tx_end = -1e9
        self._reset_session()
        self.state = "idle"

    # ---------------------------------------------------------- helpers
    @property
    def mycall(self):
        return self.cfg.get("call", "N0CALL").upper()

    def _reset_session(self):
        self._keep_rx_partials()
        self.have_wait = None
        self.have_direct = []         # 2.0.2: direct files sent with a HAVE frame: [(sha, msg)]
        self._havea = None            # 2.0.2: [sha, turns left] - we told the peer we already have it
        self.rx_next_key = None
        self.rx_expect = deque()
        self.sess_ch = 2
        self.peer = None
        self.sid = 0
        self.seq = random.randint(0, 255)
        self.cur = None               # dict(id, data, ptr)
        self.outstanding = {}         # seq -> (off, ln)
        self.unacked = False
        self.need_ack = None
        self.need_nak = False
        self.peer_rec = None          # level recommended by peer
        self._polled = False          # 2.0.1: "are you there?" already asked for this frame
        self._last_ack = None
        self.pending_ctrl = []
        self.reply_at = None
        self.await_until = None
        self.await_kind = None
        self.retries = 0
        self.want_disc = False
        self.rx_msgs = {}
        self.we_initiated = False
        self.peer_report = None       # 2.0.6: (snr, when) - how the other station says it hears us
        self._unconf = None           # 2.0.6: we answered a call; the caller hasn't confirmed the link yet
        self._peer_last = 0.0         # last time anything came from the other station in this link
        self._low_turns = 0
        self._naks = 0                # 2.0.9: damaged-data answers in a row
        self._wait_said = 0.0
        self._auto_answered = False
        self.delivered = deque(maxlen=32)
        self.tx_level = int(self.cfg.get("start_level", 2))
        self.last_activity = 0.0
        self.next_unsolicited = 0.0
        self.link_snr = None

    def max_level(self):
        return int(self.cfg.get("max_level", NLEVELS))

    def status(self):
        return dict(state=self.state, peer=self.peer, level=self.tx_level, ch=getattr(self, "sess_ch", 2),
                    snr=self.link_snr, them=self.peer_report[0] if self.peer_report else None, busy=self.channel_busy(), queued=len(self.msgq) + (1 if self.cur else 0) + len(self.fwdq),
                    network=self.network_on)

    # ---------------------------------------------------------- channels (1.9.7)
    @property
    def rx(self):
        return self.rxs.get(self.sess_ch) or self.rxs[2]

    def _skip_data(self):
        # light listening (simulator, slow PCs): don't decode other stations' data frames
        return bool(self.cfg.get("light_rx")) and self.state == "idle" and self.fill is None \
            and not any(v.get("active") for v in self.serve.values())

    def policy_span(self):
        """Audio range all our channels can use (for the band-edge / sub-band check)."""
        hz = [self.ch_hz(c) for c in self.rx_channels()]
        return (min(hz) - BW / 2, max(hz) + BW / 2)

    def main_hz(self):
        return cfg_float(self.cfg, "main_hz", MAIN_HZ)

    def ch_hz(self, c):
        """Real audio center of channel c."""
        return self.main_hz() + CH_OFF[c]

    def _setup_channels(self):
        from scipy.signal import butter
        main = self.main_hz()
        if main != self._main_hz:
            self._main_hz = main
            self.in_sh = Shifter(CENTER - main) if abs(main - CENTER) > 0.5 else None
        for c, off in CH_OFF.items():
            if c not in self.rxs:
                r = Receiver()
                r.want_payload = self._want_payload
                r.skip_data = self._skip_data
                self.rxs[c] = r
                sos = butter(10, [CENTER + off - 270, CENTER + off + 270], btype="bandpass", fs=FS, output="sos")
                self.ch_dsp[c] = [sos, np.zeros((sos.shape[0], 2)), Shifter(-off) if off else None]

    def rx_channels(self):
        """Channels we listen to: 1 and 2 always, 3 and 4 with the JS8 area channels button,
        only the main channel on slower computers. Channels outside the radio's filter drop out."""
        if self.cfg.get("slow_pc"):
            return [2]
        chs = [1, 2] + ([3, 4] if self.cfg.get("js8_channels") else [])
        return [c for c in chs if c == 2 or c not in self.pb_off]

    def tx_channels(self, now):
        """Channels we may transmit on right now."""
        return self.rx_channels()

    def channel_busy(self, ch=2):
        r = self.rxs.get(ch)
        if self.js8 is not None and self.js8.ptt:      # JS8Call is transmitting on this radio
            return True
        if now_mono() - self.rig_other < RIG_OTHER_S:  # 2.0.10: so is some other program
            return True
        if self._in_link():                 # 2.0.9: push through interference; wait only for HF Courier signals
            return r is not None and ch in self._fed and self._frame_coming(ch)
        if r is not None and ch in self._fed and r.busy_strong:
            return True
        if ch == 2:
            if not self.energy or self.noise_floor is None:
                return False
            return np.mean(self.energy) > 3.0 * self.noise_floor
        e, nf = self.ch_energy[ch], self.ch_noise[ch]
        return bool(e) and nf is not None and np.mean(e) > 3.0 * nf

    def _frame_coming(self, ch):
        return self.rxs[ch].busy_link(weak=self.link_snr is not None and self.link_snr < WEAK_LINK_SNR)

    def _others_link(self, ch, now):
        """2.0.9: other stations are in a transfer on this channel, even if we hear only one of them (its
        answers): the other one may be sending right now without us hearing it. Returns who, or None."""
        if now - self.ch_link_seen.get(ch, -1e9) >= LINK_HOLD_S:
            return None
        w = self.link_who.get(ch)
        return ("%s and %s are in a transfer" % w[:2]) if w and now - w[2] < 1800 else "two stations are in a transfer"

    def _busy_why(self, now):
        """Why we shouldn't start something of our own now, or None."""
        if now_mono() - self.rig_other < RIG_OTHER_S and not (self.js8 is not None and self.js8.ptt):
            return "another program is transmitting on this radio"
        if self._in_link():
            return "a signal is arriving" if self.channel_busy(self.sess_ch) else None
        if now < self._list_due:
            return "net control is about to send who checked in"
        ch = (self._call_channel(now) or 2) if self.state == "connecting" else self._lbt_ch(now)
        who = self._others_link(ch, now)
        if who:
            return who
        if self.js8 is not None and self.js8.ptt:
            return "JS8Call is transmitting"
        return "something is on the frequency" if self.channel_busy(ch) else None

    def _lbt_ch(self, now):
        """The channel to listen to before talking: our session's, or the main channel - or,
        when the main channel isn't listened to, the first channel we may use."""
        if self.state != "idle":
            return self.sess_ch
        allowed = self.tx_channels(now)
        if not allowed:
            return 2
        main_work = self.ctrlq or any(tm[0] <= now for tm in self.timed) or self.fill is not None
        if 2 in allowed and (main_work or not self.fwdq):
            return 2
        # only our own delivery is waiting: listen on the channel it would use
        return self._call_channel(now, allowed) or (2 if 2 in allowed else allowed[0])

    CLEAR_S = 15.0                  # a channel is clear after one JS8 period with nothing on it

    def _clear_channel(self, now, allowed=None):
        allowed = self.tx_channels(now) if allowed is None else allowed
        for c in FILL_CH:
            if c in allowed and now - self.ch_last_busy[c] > self.CLEAR_S and not self.channel_busy(c):
                return c
        return None

    TURN_STEP = 1.5                 # seconds per place in line

    def turn_delay(self, now):
        """How long to wait after the channel clears before starting something of our own.
        Few stations around: a random 1-4 s, as before. A crowd (4+ stations heard in the last
        2 minutes): take turns, with no airtime spent agreeing on it - everyone works out the
        same order from what they hear: EMERGENCY first, roster order, guests last, rotating
        every JS8 period so nobody is always last. 1.5 s per place in line."""
        crowd = sorted(c for c, (t, _) in self.heard.items() if now - t < 120 and c != self.mycall)
        if emergency_active(self.cfg):
            return random.uniform(0.3, 0.8)
        if len(crowd) < 4:
            return random.uniform(1.0, 4.0)
        n = len(crowd) + 1
        step = min(self.TURN_STEP, 3.0 / max(1, n - 1))       # the whole line fits in 4 s
        return 0.5 + step * self.turn_place(crowd, self.wall()) + random.uniform(0, 0.3)

    def turn_place(self, crowd, wall):
        # only the imported group roster: it's the same at every station (what each station has
        # heard is not, so it can't set the order)
        order = [valid_call(d.get("call", "")) for d in (self.cfg.get("group") or [])]
        rank = {}
        for c in order:
            if c and c not in rank:
                rank[c] = len(rank)
        everyone = sorted(set(crowd) | {self.mycall})
        members = sorted((c for c in everyone if c in rank), key=lambda c: rank[c])
        guests = [c for c in everyone if c not in rank]
        if not members:                     # no roster: callsign order
            members, guests = guests, []
        k = int(wall // JS8_PERIOD) % len(members)
        line = members[k:] + members[:k] + guests
        return line.index(self.mycall)

    def _in_link(self):
        """In a link (a frame from the other station may be on its way): any preamble counts as busy.
        Otherwise (idle, or about to call): only a clear preamble does."""
        return self.state in ("connected", "disconnecting") or (self.state == "connecting" and self.await_kind)

    def _link_on(self, c, now):
        """Another HF Courier link (connect, data, ACKs) was decoded on channel c just now."""
        return now - self.ch_link_seen.get(c, -1e9) < LINK_SEEN_S

    def _call_channel(self, now, allowed=None):
        """1.9.9: calls go out on the main channel (1200 Hz), where every station listens - even a
        Slow PC station that hears only that one. Only another HF Courier link actually running there
        moves a call to the next channel. Noise and other modes don't (listen-before-talk still
        waits for a clear moment)."""
        allowed = [c for c in FILL_CH if c in (self.tx_channels(now) if allowed is None else allowed)]
        if not allowed:
            return None
        for c in allowed:
            if not self._link_on(c, now):
                return c
        return allowed[0]

    def _pick_session_channel(self, now):
        """Calling: the main channel unless another HF Courier link is running there."""
        allowed = [c for c in FILL_CH if c in self.tx_channels(now)]
        if not allowed:
            return
        if self.sess_ch in allowed and self.retries and not self._link_on(self.sess_ch, now):
            return
        c = self._call_channel(now, allowed)
        if c != self.sess_ch:
            self.emit("log", text="Calling %s on channel %s%s" % (
                self.peer, CH_NAMES[c], " (another HF Courier link is on the main channel)" if c != 2 else ""))
        self.sess_ch = c

    def _set_state(self, s):
        self.state = s
        self.emit("status", **self.status())

    # ---------------------------------------------------------- user commands
    def cmd_connect(self, call, now):
        call = valid_call(call)
        if not call or self.state != "idle":
            return
        self._reset_session()
        self.peer = call
        self.we_initiated = True
        self.sid = random.randint(1, 255)
        self.retries = 0
        self._set_state("connecting")
        self.next_unsolicited = now
        self.emit("log", text="Calling %s ..." % call)

    def cmd_disconnect(self, now):
        if self.state in ("connected", "connecting"):
            if self.state == "connecting":
                self._link_down("Connect cancelled")
                return
            self.want_disc = True
            self.msgq.clear()
            self.cur = None
            self.unacked = False
            self.outstanding = {}
            self.next_unsolicited = now

    def cmd_abort(self, now):
        if self.state == "idle":
            return                            # 2.0.6: nothing to abort (no second "Aborted" line)
        self._link_down("Aborted by you")

    def _next_msg_id(self):
        self.msg_counter = (self.msg_counter + 1) & 255
        return self.msg_counter

    def cmd_send_text(self, text):
        self._queue_msg(b"T" + text.encode("utf-8"))

    def cmd_send_file(self, name, data):
        if len(data) > self.lim_bytes():
            self.emit("limit_refused", text="Not sent: %s is %s, over your %g KB file size limit (Settings > Limits)."
                      % (os.path.basename(name), _kb(len(data)), self.lim("lim_size_kb")))
            return
        nb = os.path.basename(name).encode("utf-8")[:200]
        body = b"F" + bytes([len(nb)]) + nb + data
        if self.state == "connected":
            # 2.0.2: "have it?" no longer waits for an answer: a tiny HAVE frame goes out in the same
            # transmission as the file's first pieces. The peer answers only if it already has it.
            sha = self._sha8(data)              # 2.0.8: the contents only, so a new name doesn't matter
            self._queue_msg(body)
            self.have_direct.append([sha, self.msgq[-1][0], os.path.basename(name), len(data), False])
            return
        self._queue_msg(body)

    def _queue_msg(self, body, item=None):
        z = zlib.compress(body, 9)
        msg = (b"\x01" + z) if len(z) < len(body) else (b"\x00" + body)
        self.msgq.append((msg, item))
        self.emit("status", **self.status())

    # ---------------------------------------------------------- network / relay
    @property
    def network_on(self):
        return bool(self.cfg.get("network", False))

    def export_net(self):
        """What this station has learned about the network (all bands), so a restart
        (e.g. after saving Settings) doesn't forget Stations heard, links and routes."""
        bands = dict(self._bands)
        if self.band is not None:
            bands[self.band] = (self.heard, self.links, self.routes, self.dead)
        waiting = [i for its in self.waiting.values() for i in its]
        sending = [i for i in (self.auto_batch or []) if not i.get("done")]
        sending += [m[1] for m in self.msgq if m[1] is not None and m[1] not in sending]
        if self.cur is not None and self.cur.get("item") is not None and self.cur["item"] not in sending:
            sending.append(self.cur["item"])
        return dict(bands=bands, band=self.band, roster=list(self.roster),
                    fwdq=list(self.fwdq) + sending, failed=list(self.failed) + waiting,
                    fwdbox=list(self.fwdbox), archive=list(self.archive), d2d=dict(self.d2d_out),
                    rx_qids=dict(self.rx_qids), rx_partial=dict(self.rx_partial), last_file_tx=self.last_file_tx,
                    tx_log=list(self.tx_log))

    def import_net(self, d):
        if not d:
            return
        for i in d.get("fwdq", []):                   # Outbox survives too, including what was
            i["done"] = False                         # being sent when Settings restarted HF Courier
            self.fwdq.append(i)
        self.failed.extend(d.get("failed", []))
        self.fwdbox.extend(d.get("fwdbox", []))
        self.archive.extend(d.get("archive", []))
        self.d2d_out.update(d.get("d2d", {}))
        self.rx_qids.update(d.get("rx_qids", {}))
        self.rx_partial.update(d.get("rx_partial", {}))
        self.last_file_tx = d.get("last_file_tx", self.last_file_tx)
        self.tx_log.extend(d.get("tx_log", []))
        self._bands = {b: tuple(t) for b, t in d["bands"].items()}
        cur = self.band
        self.band = None
        if cur in self._bands:
            self.heard, self.links, self.routes, self.dead = self._bands.pop(cur)
            self.band = cur
        elif d.get("band"):
            self.set_band(d["band"], quiet=True)
        for c in d.get("roster", []):
            if c not in self.roster:
                self.learn(c)
        if d.get("fwdq") or d.get("failed") or d.get("fwdbox"):
            self._outbox_changed()

    def set_band(self, band, quiet=False):
        """Switch Stations heard / links / routes to another band. Each band keeps its own:
        propagation on 20 m tonight says nothing about 40 m."""
        if not band or band == self.band:
            return
        if self.band is not None:
            self._bands[self.band] = (self.heard, self.links, self.routes, self.dead)
        self.heard, self.links, self.routes, self.dead = self._bands.get(band, ({}, {}, {}, {}))
        old, self.band = self.band, band
        self._station_emit = {}
        if quiet:
            return
        self.emit("band", band=band, old=old)
        if old is not None:
            self.emit("log", text="Band %s: using Stations heard for %s (%d stations)" % (band, band, len(self.heard)))

    def _hear(self, call, snr, now, ch=None, src="HFC"):
        """Every properly decoded HF Courier transmission lands here (whoever it was meant for).
        1.9.14: src = HFC (HF Courier's own modem) or JS8 (an HF Courier command heard through JS8Call).
        HF Courier's own reading wins: a JS8 report doesn't replace an HFC one from the last 30 min."""
        call = valid_call(call or "")
        if call and call != self.mycall:
            self._net_add(call, now, snr=snr)
            self.heard_src = getattr(self, "heard_src", {})
            self.marks = getattr(self, "marks", {})
            if src == "HFC":
                self.hfl_heard = getattr(self, "hfl_heard", {})
                self.hfl_heard[call] = (snr, now)
                self._wake(call, snr, now)
                if ch in CH_OFF:
                    self.marks[call] = ("HFC", snr, now, self.main_hz() + CH_OFF[ch])
            else:
                hf = getattr(self, "hfl_heard", {}).get(call)
                if hf is not None and now - hf[1] < 1800:
                    return
            self.heard_src[call] = src
            self.heard[call] = (now, snr)
            self.links[(call, self.mycall)] = (snr, now)
            if call not in self.roster:
                self.learn(call)
            last = self._station_emit.get(call)
            if last is None or now - last > 5:
                self._station_emit[call] = now
                self.emit("station", call=call, snr=snr, text="", src=src)

    def seed_heard(self, entries, now):
        """Load a Stations heard list (e.g. from the Virtual Net): [(call, snr, seconds ago)] and
        optional links [(a, b, snr, seconds ago)] meaning b hears a at snr."""
        for e in entries.get("heard", []):
            c, snr, age = e[0], float(e[1]), float(e[2])
            c = valid_call(c)
            if c and c != self.mycall:
                self.heard[c] = (now - age, snr)
                self.links[(c, self.mycall)] = (snr, now - age)
                self.emit("station", call=c, snr=snr, text="")
        for e in entries.get("links", []):
            self._link(e[0], e[1], float(e[2]), now - float(e[3]))

    def _link(self, a, b, snr, now):
        if a and b and a != b:
            self.links[(a, b)] = (snr, now)

    def _edge(self, a, b, now):
        """SNR to use for the hop a<->b, or None if unknown, stale or recently dead.
        Both directions matter (each side must decode the other), so normally the weaker one
        counts - but a measurement much older than the other direction's doesn't override it."""
        k = (a, b) if a < b else (b, a)
        if self.dead.get(k, 0) > now:
            return None
        ms = [m for m in (self.links.get((a, b)), self.links.get((b, a)))
              if m is not None and now - m[1] <= HEARD_FRESH]
        if not ms:
            return None
        newest = max(t for _, t in ms)
        ms = [m for m in ms if newest - m[1] <= EDGE_STALE_S]
        if len(ms) == 1:                 # only one direction measured: the other may be worse
            return ms[0][0] - ONE_WAY_MARGIN
        return min(snr for snr, _ in ms)

    def _direct_ok(self, dst, now):
        """(ok, snr, minutes ago): dst is in Stations heard recently enough and strongly
        enough to send to it directly, without searching the network."""
        h = self.heard.get(dst)
        if not h or now - h[0] > HEARD_FRESH:
            return False, None, None
        e = self._edge(self.mycall, dst, now)
        return (e is not None and e >= WEAK_DIRECT_SNR), e, (now - h[0]) / 60.0

    def suggest_path(self, target, now):
        """Best path to target from the SNRs we know (our own receptions plus every
        route we've overheard). Links are treated as two-way; the weaker known
        direction is used. Returns (calls, snrs, est_bps) or None."""
        edge = {}
        for k in {(a, b) if a < b else (b, a) for (a, b) in self.links}:
            v = self._edge(k[0], k[1], now)
            if v is not None and v >= -9.0:          # weaker than ~-9 dB carries no data
                edge[k] = v
        nbr = {}
        for (a, b), snr in edge.items():
            nbr.setdefault(a, []).append((b, snr))
            nbr.setdefault(b, []).append((a, snr))
        import heapq
        best = {self.mycall: 0.0}
        prev = {}
        pq = [(0.0, self.mycall)]
        while pq:
            cost, u = heapq.heappop(pq)
            if u == target:
                break
            if cost > best.get(u, 1e9):
                continue
            for v, snr in nbr.get(u, []):
                c2 = cost + path_time([snr])
                if c2 < best.get(v, 1e9):
                    best[v] = c2
                    prev[v] = (u, snr)
                    heapq.heappush(pq, (c2, v))
        if target not in prev:
            return None
        calls, snrs, x = [target], [], target
        while x != self.mycall:
            p, snr = prev[x]
            snrs.insert(0, snr)
            calls.insert(0, p)
            x = p
        return calls, snrs, path_bps(snrs)

    def cmd_suggest(self, target, now):
        target = valid_call(target)
        if not target:
            return
        p = self.suggest_path(target, now)
        if p:
            self.emit("suggest", target=target, text=fmt_hops(p[0], p[1]), bps=p[2], known=True)
        else:
            self.emit("suggest", target=target, text="", bps=0, known=False)

    def reachable_direct(self, call, now):
        h = self.heard.get(call)
        return h is not None and now - h[0] < HEARD_FRESH

    def cmd_find(self, target, now):
        target = valid_call(target)
        if not target or target == self.mycall:
            return
        hops = int(self.cfg.get("max_hops", 3))
        qid = "%04X" % random.randint(0, 0xFFFF)
        self.seen_q[qid] = 1
        prev = self.find_pending.get(target)
        tries = prev["tries"] + 1 if prev else 1
        self.find_pending[target] = dict(qid=qid, until=now + FIND_WAIT_S, answers=[], decide=None,
                                         tries=tries, fallback=prev.get("fallback") if prev else None)
        if tries == 1:
            self.cmd_suggest(target, now)
        if self.js8_ok():                   # 2.0.9: our own modem first; JS8 only if nobody answers there
            self.find_pending[target].update(js8_next=True, until=now + FIND_FIRST_S)
        p = "%s|%s|%s|%d|" % (self.mycall, target, qid, hops)
        self.ctrlq.append((T_FIND, 1, p.encode()))
        self.emit("log", text="Searching the network for %s: stations with a path to it will answer..." % target)

    def _find_js8(self, target, fp, now):
        """2.0.9: nobody answered on our own modem: ask through JS8Call, which gets through on weaker paths."""
        fp["js8_next"] = False
        if not self.js8_ok() or not self.js8_send(self.js8_net("HC30 %s" % target), now):
            return False
        self.js8_find[target] = fp["qid"]
        j = self.js8
        fp["air"] = (getattr(j, "tx_starts", 0), getattr(j, "tx_ends", 0))   # 2.0.4: wait from on-air
        fp["until"] = now + JS8_AIR_MAX_S + FIND_WAIT_S
        self.emit("log", text="No answer yet - searching for %s through JS8Call too..." % target)
        return True

    @staticmethod
    def pack_message(subject, text, files):
        """Message with attachments: b"M" + JSON header + b"\n" + attachment bytes."""
        meta = dict(subj=subject or "", text=text or "",
                    files=[dict(name=os.path.basename(n)[:120], size=len(d)) for n, d in files])
        return b"M" + json.dumps(meta, separators=(",", ":")).encode("utf-8") + b"\n" + b"".join(d for _, d in files)

    def cmd_send_msg(self, dst, subject, text, files, now=0.0):
        """Send a message (with optional attachments) to dst. No manual connect needed:
        HF Courier connects by itself (directly or through relays), delivers and disconnects."""
        dst = valid_call(dst)
        if not dst:
            return
        inner = self.pack_message(subject, text, files)
        fb = sum(len(d) for _, d in files)
        if files and fb > self.lim_bytes():
            self.emit("limit_refused", text="Not sent: the attachments are %s, over your %g KB file size limit "
                                            "(Settings > Limits)." % (_kb(fb), self.lim("lim_size_kb")))
            return
        what = subject or (text[:30] + ("..." if len(text) > 30 else "")) or "message"
        if files:
            what += " + %d attachment%s" % (len(files), "" if len(files) == 1 else "s")
        if self.state == "connected" and self.peer == dst:
            # already linked to that station: it goes now, but as an Outbox item (2.0.6), so a file
            # stopped by the time limit or a weak signal resumes later instead of being dropped
            q = self._new_oid()
            item = dict(hdr=dict(src=self.mycall, dst=dst, id=q, hops=[]), inner=inner, tries=0,
                        not_before=now, desc="%s to %s" % (what, dst), oid=q, t0=self.wall(), next=dst,
                        done=False, answered=True)
            tw, need = self.two_way(), self.lim("lim_path_snr")
            if (self._item_is_file(item) and tw is not None and tw < need and not self.lim_override
                    and self.peer_report is not None):
                # 2.0.9: same rule as when HF Courier connects by itself: too weak one way to start a file
                item["not_before"] = now + 300 + random.uniform(*WAKE_S)
                item["snr_wait"] = now
                item["lim_why"] = "path %+.1f dB, files need %+.1f dB to start" % (tw, need)
                item.pop("answered", None)
                self.fwdq.append(item)
                self.emit("log", text="%s: we hear it at %+.1f dB, it hears us at %+.1f dB - too weak to start "
                                      "%s (files need %+.1f dB both ways). It waits in the Outbox."
                          % (dst, self.link_snr, self.peer_report[0], item["desc"], need))
                self._outbox_changed()
                return
            self.link_items.append(item)
            self._queue_msg(self._routed_body(item), item)
            return
        self._submit(dst, inner, "%s to %s" % (what, dst), now)

    def cmd_send_net(self, dst, kind, a, b=None, now=0.0):
        """Deliver a text (kind T) or file (kind F) to dst, through relays if needed."""
        if kind == "T":
            self.cmd_send_msg(dst, "", a, [], now)
        else:
            self.cmd_send_msg(dst, "", "", [(a, b)], now)

    # ---------------------------------------------------------- Outbox
    def _new_oid(self):
        """Queue ID: 4 characters, unique on this station and almost surely across the net
        (e.g. 7KQ9). It stays with the message through every relay (D2D notices use it)."""
        taken = {i["oid"] for i in self._all_items()}
        while True:
            q = "".join(random.choice(QID_CHARS) for _ in range(4))
            if q not in taken:
                return q

    def _all_items(self):
        out = list(self.fwdq) + list(self.failed) + [i for i in (self.auto_batch or [])] + list(self.fwdbox)
        for its in self.waiting.values():
            out.extend(its)
        return out

    def outbox(self):
        rows = []
        now = self.now_feed
        block = self.limit_block(now)
        for i in self.fwdq:
            st = "queued (next hop %s)" % i.get("next")
            if self._item_is_file(i) and block:
                st = "%s, sends at %s" % ("cooling down" if block.startswith("cooling") else "TX duty limit",
                                          time.strftime("%H:%M", time.localtime(time.time() + self.limit_wait_s(now))))
            elif i.get("lim_why"):
                st = "waiting for a better path (%s)" % i["lim_why"]
            elif i.get("why"):
                st = i["why"]                      # 2.0.6: e.g. no answer - tries again at 14:10
            rows.append(dict(oid=i["oid"], desc=i["desc"], status=st))
        for i in self.auto_batch or []:
            if not i.get("done"):
                rows.append(dict(oid=i["oid"], desc=i["desc"], status="sending to %s" % i.get("next")))
        for dst, items in self.waiting.items():
            for i in items:
                rows.append(dict(oid=i["oid"], desc=i["desc"], status="searching for %s" % dst))
        hold_h = cfg_float(self.cfg, "hold_hours", 24.0)
        for i in self.failed:
            left = ""
            if hold_h > 0:
                left = ", kept %.0f h more" % max(0, hold_h - (self.wall() - i.get("t0", self.wall())) / 3600)
            if i.get("resume") and not i.get("resume_declined"):
                rows.append(dict(oid=i["oid"], desc=i["desc"], status="cut off at %d%%, resumes %s" % (
                    round(100 * i.get("sent_frac", 0)), ("after the cooldown (%s)" % time.strftime(
                        "%H:%M", time.localtime(time.time() + self.limit_wait_s(now)))) if block else "now")))
                continue
            rows.append(dict(oid=i["oid"], desc=i["desc"],
                             status="HELD for %s: %s%s" % (i["hdr"].get("dst"), i.get("why", ""), left)))
        return rows

    def _outbox_changed(self):
        self.emit("outbox", rows=self.outbox())
        self.emit("forward", rows=self.forward_rows(), archive=list(self.archive)[-200:],
                  pickups=sorted(self.pickups, key=lambda h: -self.pickups[h]))
        self.save_state()

    # ---------------------------------------------------------- saved state (survives restarts/crashes)
    def _state_path(self, name):
        d = self.cfg.get("state_dir")
        return os.path.join(d, name) if d else None

    @staticmethod
    def _atomic_write(path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def _ser_item(self, i, now):
        d = {}
        for k, v in i.items():
            if k == "inner":
                d["inner_b64"] = base64.b64encode(v).decode()
            elif k == "not_before":
                d["nb_in"] = max(0.0, float(v) - now)
            elif isinstance(v, (str, int, float, bool, type(None), list, dict)):
                d[k] = v
        return d

    def _deser_item(self, d, now):
        i = dict(d)
        i["inner"] = base64.b64decode(i.pop("inner_b64", ""))
        i["not_before"] = now + float(i.pop("nb_in", 0.0))
        i.setdefault("tries", 0)
        i.setdefault("oid", self._new_oid())
        i.setdefault("t0", self.wall())
        return i

    def save_state(self):
        """Outbox, Forward box and archive to disk (atomic), on every change."""
        p = self._state_path("outbox.json")
        if not p:
            return
        now = self.now_feed
        try:
            self._atomic_write(p, dict(
                version=1, call=self.mycall,
                fwdq=[self._ser_item(i, now) for i in self.fwdq],
                sending=[self._ser_item(i, now) for i in (self.auto_batch or []) if not i.get("done")],
                waiting=[self._ser_item(i, now) for its in self.waiting.values() for i in its],
                failed=[self._ser_item(i, now) for i in self.failed],
                fwdbox=[self._ser_item(i, now) for i in self.fwdbox],
                linked=[self._ser_item(i, now) for i in self.link_items if not i.get("done")],
                archive=list(self.archive), d2d=self.d2d_out, rx_qids=self.rx_qids,
                calls=dict(rounds={c: [now - x for x in v if now - x < 3600] for c, v in self.call_rounds.items()},
                           oneway={c: now - x for c, x in self.oneway.items() if now - x < 3600},
                           quiet={c: x - now for c, x in self._js8_quiet.items() if x > now}),
                rx_partial={k: dict(buf=base64.b64encode(v["buf"]).decode(), cov=_ranges_of(v["cov"], 400),
                                    n=len(v["cov"]), total=v["total"], t=v["t"])
                            for k, v in self.rx_partial.items()}))
        except (OSError, TypeError, ValueError) as e:
            self.emit("log", text="Could not save the Outbox: %s" % e)

    def load_state(self, now):
        p = self._state_path("outbox.json")
        if not p or not os.path.exists(p):
            return 0
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError) as e:
            self.emit("log", text="Could not read the saved Outbox (%s); keeping a copy as outbox.bad" % e)
            try:
                os.replace(p, p + ".bad")
            except OSError:
                pass
            return 0
        n = 0
        cs = d.get("calls", {})
        try:
            self.call_rounds = {c: [now - float(a) for a in v] for c, v in cs.get("rounds", {}).items()}
            self.oneway = {c: now - float(a) for c, a in cs.get("oneway", {}).items()}
            self._js8_quiet = {c: now + float(a) for c, a in cs.get("quiet", {}).items()}
        except (TypeError, ValueError, AttributeError):
            pass
        for key in ("fwdq", "sending", "linked"):          # anything that was on its way: send again
            for x in d.get(key, []):
                self.fwdq.append(self._deser_item(x, now))
                n += 1
        for x in d.get("waiting", []) + d.get("failed", []):
            self.failed.append(self._deser_item(x, now))
            n += 1
        for x in d.get("fwdbox", []):
            self.fwdbox.append(self._deser_item(x, now))
            n += 1
        self.archive.extend(d.get("archive", [])[-300:])
        self.d2d_out.update(d.get("d2d", {}))
        self.rx_qids.update(d.get("rx_qids", {}))
        for k, v in d.get("rx_partial", {}).items():
            try:
                cov = bytearray(int(v["n"]))
                for a, b in _parse_byte_ranges(v["cov"]):
                    cov[a:b] = b"\x01" * (min(b, len(cov)) - a)
                self.rx_partial[k] = dict(buf=base64.b64decode(v["buf"]), cov=bytes(cov), total=v.get("total"),
                                          t=float(v.get("t", self.wall())))
            except (KeyError, ValueError, TypeError):
                pass
        if n:
            self.emit("log", text="Outbox restored: %d message(s) from the last session" % n)
            self._outbox_changed()
        return n

    def save_net(self, now):
        """Stations heard, links, routes (every band) to disk, as wall-clock ages."""
        p = self._state_path("network.json")
        if not p:
            return
        wall = self.wall()
        conv = lambda t: wall - (now - t)
        bands = dict(self._bands)
        if self.band is not None:
            bands[self.band] = (self.heard, self.links, self.routes, self.dead)
        out = {}
        for b, (heard, links, routes, dead) in bands.items():
            out[str(b)] = dict(
                heard=[[c, conv(t), snr] for c, (t, snr) in heard.items()],
                links=[[a, bb, snr, conv(t)] for (a, bb), (snr, t) in links.items()],
                routes=[[d, list(r[0]), conv(r[1])] for d, r in routes.items()],
                dead=[[k[0], k[1], conv(u)] for k, u in dead.items() if u > now])
        try:
            self._atomic_write(p, dict(version=1, band=self.band, bands=out))
        except (OSError, TypeError, ValueError):
            pass

    def load_net(self, now):
        p = self._state_path("network.json")
        if not p or not os.path.exists(p):
            return
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        wall = self.wall()
        back = lambda w: now - (wall - float(w))
        for b, t in d.get("bands", {}).items():
            heard = {c: (back(w), float(snr)) for c, w, snr in t.get("heard", [])}
            links = {(a, bb): (float(snr), back(w)) for a, bb, snr, w in t.get("links", [])}
            routes = {dd: (list(r), back(w)) for dd, r, w in t.get("routes", [])}
            dead = {tuple(sorted((a, bb))): back(w) for a, bb, w in t.get("dead", [])}
            if b == str(self.band):
                for c, v in heard.items():
                    if c not in self.heard or self.heard[c][0] < v[0]:
                        self.heard[c] = v
                for k, v in links.items():
                    if k not in self.links or self.links[k][1] < v[1]:
                        self.links[k] = v
                self.routes.update({k: v for k, v in routes.items() if k not in self.routes})
                self.dead.update(dead)
            else:
                self._bands.setdefault(b, (heard, links, routes, dead))
        for c in list(self.heard):
            self.learn(c)
            self.emit("station", call=c, snr=self.heard[c][1], text="")

    def _fail(self, item, why):
        item["why"] = why
        if item["hdr"].get("src") not in (None, self.mycall):
            if item not in self.fwdbox:            # someone else's: held in the Forward box
                self.fwdbox.append(item)
            self.emit("log", text="Holding %s for %s: %s" % (item["oid"], item["hdr"].get("dst"), why))
            self._outbox_changed()
            return
        if item not in self.failed:
            self.failed.append(item)
        self.emit("outbox_fail", desc=item["desc"], why=why)
        self._outbox_changed()

    def cmd_retry(self, oid, now):
        for item in list(self.failed):
            if item["oid"] == oid:
                if item.get("resume") and item.get("next"):
                    self.asks.pop("resume:" + oid, None)
                    self.emit("ask_done", key="resume:" + oid)
                    self._resume_go(item, now)          # same next hop: it continues from where it stopped
                    continue
                self.failed.remove(item)
                item["tries"] = 0
                item["not_before"] = now
                dst = item["hdr"]["dst"]
                route = self._route_to(dst, now) if item["hdr"].get("src") == self.mycall else None
                if route is not None:
                    self._enqueue_fwd(item, route)
                elif item.get("next") and item["hdr"].get("src") != self.mycall:
                    self.fwdq.append(item)              # relay: try the same next hop again
                else:
                    self.waiting.setdefault(dst, []).append(item)
                    if dst not in self.find_pending:
                        self.cmd_find(dst, now)
                self.emit("log", text="Retrying: %s" % item["desc"])
        self._outbox_changed()

    def cmd_delete(self, oid, now=0):
        self.failed = [i for i in self.failed if i["oid"] != oid]
        self.fwdq = [i for i in self.fwdq if i["oid"] != oid]
        for d in list(self.waiting):
            self.waiting[d] = [i for i in self.waiting[d] if i["oid"] != oid]
            if not self.waiting[d]:
                del self.waiting[d]
        self._outbox_changed()

    def cmd_force_tx(self, now=0):
        self.force_tx = True
        self.force_rig = now_mono() - self.rig_other < 2 * RIG_OTHER_S    # 2.0.10: yes, also over that program

    def has_own_traffic(self):
        return bool(self.msgq or self.cur or self.fwdq or self.ctrlq or self.state == "connecting"
                    or self.want_disc or self.nb_txq)

    def cmd_op_press(self):
        """2.0.9: the operator pressed something that transmits: if the frequency is busy, ask right away."""
        self._op_press = self.now_feed
        self._prompted.discard("busy")

    def cmd_prompt_again(self):
        """2.0.8: the operator pressed something: if it can't go out yet, show the reminder again."""
        self._prompted = {k for k in self._prompted if not k.startswith("block:")}

    def _prompt_once(self, key, ev, **kw):
        if key not in self._prompted:
            self._prompted.add(key)
            self.emit(ev, **kw)

    def _submit(self, dst, inner, desc, now):
        q = self._new_oid()
        hdr = dict(src=self.mycall, dst=dst, id=q, hops=[])
        item = dict(hdr=hdr, inner=inner, tries=0, not_before=now, desc=desc, oid=q, t0=self.wall())
        route = self._route_to(dst, now)
        weak = self._weak_path(dst, now) if route is not None else None
        if route is not None and weak is None:
            ok, e, mins = self._direct_ok(dst, now)
            if route == [] and ok:
                self.emit("log", text="Sending directly to %s (path %+.0f dB, heard %.0f min ago)" % (dst, e, mins))
            self._enqueue_fwd(item, route)
        else:
            # unknown, or only a weak path known (e.g. a far station that checked in at -6 dB):
            # ask the network, then pick the fastest of the answers and the path we already know
            self.waiting.setdefault(dst, []).append(item)
            if dst not in self.find_pending:
                if weak is not None:
                    self.emit("log", text="Known path to %s is weak (%s); checking for a better one"
                              % (dst, fmt_hops(weak[0], weak[1])))
                self.cmd_find(dst, now)
                if weak is not None:
                    self.find_pending[dst]["fallback"] = (weak[0][1:-1], weak[1])
        self._outbox_changed()

    def _route_dead(self, relays, dst, now):
        hops = [self.mycall] + list(relays) + [dst]
        return any(self.dead.get(tuple(sorted(hops[i:i + 2])), 0) > now for i in range(len(hops) - 1))

    def _weak_path(self, dst, now):
        """(calls, snrs) if the path we'd use to dst has a hop weaker than WEAK_DIRECT_SNR,
        else None. Stations heard well directly, and paths confirmed by a recent Find, are trusted."""
        if self._direct_ok(dst, now)[0]:
            return None
        r = self.routes.get(dst)
        if r and now - r[1] < ROUTE_FRESH and not self._route_dead(r[0], dst, now):
            return None
        p = self.suggest_path(dst, now)
        if p and min(p[1]) < WEAK_DIRECT_SNR:
            return p[0], p[1]
        return None

    def _route_to(self, dst, now):
        r = self.routes.get(dst)
        ok, _, _ = self._direct_ok(dst, now)
        if ok and (not r or self.heard[dst][0] >= r[1]):
            return []                   # heard it well, more recently than any search result: go direct
        if r and now - r[1] < ROUTE_FRESH and not self._route_dead(r[0], dst, now):
            return list(r[0])
        p = self.suggest_path(dst, now)
        if p:
            return p[0][1:-1]           # relays only
        return None

    def _enqueue_fwd(self, item, route):
        item["next"] = route[0] if route else item["hdr"]["dst"]
        item["hdr"]["via"] = route[1:] if route else []
        self.fwdq.append(item)
        self.emit("log", text="Queued %s via %s" % (item["desc"], " > ".join(route + [item["hdr"]["dst"]])))
        self.emit("status", **self.status())

    @staticmethod
    def _routed_body(item):
        return b"R" + json.dumps(item["hdr"], separators=(",", ":")).encode() + b"\n" + item["inner"]

    def my_path(self, target, now):
        """Our own measured path to target on this band: (relays, snrs) with every hop at least
        REACH_SNR, or None. Direct first, then through stations we know."""
        e = self._edge(self.mycall, target, now)
        if e is not None and e >= REACH_SNR and self.dead.get(tuple(sorted((self.mycall, target))), 0) <= now:
            return [], [e]
        p = self.suggest_path(target, now)
        if p and min(p[1]) >= REACH_SNR:
            return list(p[0][1:-1]), list(p[1])
        return None

    def _on_find(self, f, now):
        """Someone is searching. Only stations with a measured path answer (strongest first);
        stations without one stay quiet. The target answers first, then repeats once."""
        try:
            orig, target, qid, hops, path = f.payload.decode().split("|", 4)
            hops = int(hops)
        except ValueError:
            return
        hp = parse_hops(path)                   # [(relay, snr it heard the previous hop at)]
        calls = [orig] + [c for c, _ in hp]
        for i, (c, snr) in enumerate(hp):       # learn links from the search itself
            self._link(calls[i], c, snr, now)
        sender = calls[-1]
        self._hear(sender, f.snr, now, ch=getattr(f, "ch", None))
        if orig == self.mycall:
            return
        if qid in self.seen_q:
            self.seen_q[qid] += 1
            return
        self.seen_q[qid] = 1
        if len(self.seen_q) > 500:
            self.seen_q.pop(next(iter(self.seen_q)))
        relays = [c for c, _ in hp]
        # how well we hear the sender: our Stations heard value if we have a fresh one (a reading
        # taken while other stations were transmitting can be far too low)
        e_in = self._edge(sender, self.mycall, now)
        first = e_in if e_in is not None else f.snr
        if target == self.mycall:
            # report what we actually measured (no one-way allowance: the caller applies its own)
            raw = self.links.get((sender, self.mycall))
            meas = raw[0] if raw is not None and now - raw[1] <= HEARD_FRESH else f.snr
            p = ("%s|%s|%s|%s|%s|%s|%d" % (self.mycall, sender, orig, target, qid, path, round(meas))).encode()
            self.timed.append([now + random.uniform(0.3, 1.5), (T_FOUND, 1, p), None, None])
            self.timed.append([now + TARGET_REPEAT_S + random.uniform(0, 2.0), (T_FOUND, 1, p), None,
                               ("repeat", qid)])
            self.emit("log", text="%s is looking for us; answering" % orig)
            self.emit("find_decision", orig=orig, target=target, what="answering: that's us")
            return
        if self.mycall in relays:
            return
        if not self.network_on:
            self.emit("find_decision", orig=orig, target=target, what="quiet: Network is OFF")
            return
        mp = self.my_path(target, now)
        if mp is None:                          # no measured path: stay quiet
            p = self.suggest_path(target, now)
            if p is None:
                why = "quiet: no path known"
            else:
                i = min(range(len(p[1])), key=lambda j: p[1][j])
                why = "quiet: path too weak (%s>%s %+.0f dB, needs %+.0f)" % (
                    p[0][i], p[0][i + 1], p[1][i], REACH_SNR)
            self.emit("find_decision", orig=orig, target=target, what=why)
            return
        rel, snrs = mp
        entries = [x for x in path.split(",") if x] + ["%s:%d" % (self.mycall, round(first))]
        entries += ["%s:%d" % (r, round(snrs[i])) for i, r in enumerate(rel)]
        whole = [first] + snrs
        t_mine = path_time(whole)
        p = ("%s|%s|%s|%s|%s|%s|%d" % (self.mycall, sender, orig, target, qid, ",".join(entries),
                                       round(snrs[-1]))).encode()
        # better path = earlier (within 4 s); others hear it start, wait, and drop out if it's as good
        delay = TARGET_WINDOW_S + min(3.0, t_mine / 60.0) + random.uniform(0, 0.4)
        self.timed.append([now + delay, (T_FOUND, 1, p), None, ("found", qid, t_mine)])
        self.emit("log", text="%s is looking for %s; we have a path (%s), answering in %.0f s"
                  % (orig, target, fmt_hops([self.mycall] + rel + [target], snrs), delay))
        self.emit("find_decision", orig=orig, target=target, what="answering in %.0f s: %s" % (
            delay, fmt_hops([self.mycall] + rel + [target], snrs)))

    def _on_found(self, f, now):
        try:
            frm, to, orig, target, qid, route, tsnr = f.payload.decode().split("|", 6)
            tsnr = float(tsnr)
        except ValueError:
            return
        self._hear(frm, f.snr, now, ch=getattr(f, "ch", None))
        hp = parse_hops(route)
        calls = [orig] + [c for c, _ in hp] + [target]
        snrs = [x for _, x in hp] + [tsnr]
        for i in range(len(snrs)):              # every overheard answer teaches us links
            self._link(calls[i], calls[i + 1], snrs[i], now)
        if to != self.mycall:
            # someone else offered a path for the same search: if it's at least as good as the
            # one we're about to offer, stay quiet
            their = path_time(snrs)
            self._answers_heard = getattr(self, "_answers_heard", {})
            nh = self._answers_heard[qid] = self._answers_heard.get(qid, 0) + 1
            for tm in list(self.timed):
                m = tm[3] if len(tm) > 3 else None
                # quiet network: after two answers, only a much better path is still offered
                if m and m[0] == "found" and m[1] == qid and (their <= m[2] * 1.05 or
                                                              (nh >= 2 and their <= m[2] * 1.5)):
                    self.timed.remove(tm)
                    self.emit("log", text="%s already offered an equal or better path; not answering" % frm)
                    self.emit("find_decision", orig=orig, target=target,
                              what="cancelled: %s offered an equal or better path" % frm)
            return
        relays = [c for c, _ in hp]
        if orig == self.mycall:
            fp = self.find_pending.get(target)
            if fp is None:
                return
            # our own Stations heard knows the first hop better than a reading taken mid-search
            mine = self._edge(self.mycall, relays[0] if relays else target, now)
            if mine is not None:
                snrs = [mine] + snrs[1:]
            fp["answers"].append((relays, snrs))
            fp["decide"] = now + FIND_DECIDE_S       # another (maybe better) answer may follow right away
            return
        if self.mycall in relays and self.network_on:      # pass it back toward the originator
            i = relays.index(self.mycall)
            back = relays[i - 1] if i > 0 else orig
            p = "%s|%s|%s|%s|%s|%s|%d" % (self.mycall, back, orig, target, qid, route, round(tsnr))
            self.timed.append([now + random.uniform(0.3, 2.0), (T_FOUND, 1, p.encode()), None, None])

    def _net_tick(self, now):
        j = getattr(self, "js8", None)
        for target, fp in list(self.find_pending.items()):
            air = fp.get("air")
            if air and j is not None:
                if getattr(j, "tx_starts", 0) > air[0] and getattr(j, "tx_ends", 0) > air[1] and not j.ptt:
                    fp["air"] = None             # JS8Call has sent our Find: answers come from now on
                    fp["until"] = now + FIND_WAIT_S
                    if fp.get("decide") is not None:
                        fp["decide"] = max(fp["decide"], now + FIND_DECIDE_S)
        for target, fp in list(self.find_pending.items()):
            if fp.get("js8_next") and not fp["answers"] and now > fp["until"]:
                self._find_js8(target, fp, now)
                if now <= fp["until"]:
                    continue
            nbytes = max(500, sum(len(i["inner"]) for i in self.waiting.get(target, [])))
            if fp["answers"] and ((now >= fp["decide"] and not self.channel_busy()) or now > fp["until"]):
                del self.find_pending[target]
                cands = [a for a in list(fp["answers"]) + ([fp["fallback"]] if fp.get("fallback") else [])
                         if not self._route_dead(a[0], target, now)]
                if not cands:
                    fp["answers"], fp["decide"] = [], None
                    self.find_pending[target] = fp
                    continue
                relays, snrs = min(cands, key=lambda a: (path_time(a[1], nbytes), len(a[0])))
                self.routes[target] = (relays, now)
                calls = [self.mycall] + relays + [target]
                for i, x in enumerate(snrs):
                    self._link(calls[i], calls[i + 1], x, now)
                self.emit("route", target=target, route=list(relays), text=fmt_hops(calls, snrs),
                          bps=path_bps(snrs), n=len(fp["answers"]))
                for item in self.waiting.pop(target, []):
                    self._enqueue_fwd(item, list(relays))
            elif now > fp["until"] and fp.get("fallback") and fp["tries"] >= 1:
                del self.find_pending[target]
                relays, snrs = fp["fallback"]
                self.emit("log", text="No better path to %s found; using the known one" % target)
                for item in self.waiting.pop(target, []):
                    self._enqueue_fwd(item, list(relays))
            elif now > fp["until"]:
                # 1.9.9: one search only (no repeat) - the message is held and the next Call Out
                # tells the net we hold it
                del self.find_pending[target]
                p = self.suggest_path(target, now)
                if p and not self._route_dead(p[0][1:-1], target, now):
                    # nobody answered, but our own Stations heard / HFC? answers show a path that
                    # should carry data (every hop -9 dB or better): try it rather than give up
                    relays = p[0][1:-1]
                    self.emit("log", text="No answers to the search; trying the path we know: %s"
                              % fmt_hops(p[0], p[1]))
                    for item in self.waiting.pop(target, []):
                        self._enqueue_fwd(item, list(relays))
                    continue
                items = self.waiting.pop(target, [])
                for item in items:
                    self._fail(item, "no station reported a path to %s - try HFC? or ask %s to Call Out"
                               % (target, target))
                self.emit("route_fail", target=target, dropped=0, kept=len(items))

    def _start_fwd(self, now):
        """Idle and something to deliver: connect to the next hop."""
        ready = [i for i in self.fwdq if i["not_before"] <= now]
        if not ready:
            return False
        # 1.9.9 local check (no airtime): already reported delivered -> don't send
        gone = {a.get("oid") for a in self.archive if str(a.get("status", "")).startswith("D2D")}
        for i in [i for i in ready if i["oid"] in gone]:
            self._archive(i, "not sent: already delivered (local check)")
            ready.remove(i)
            self.emit("log", text="%s was already delivered - not sending it" % i["oid"])
        # 1.9.9 limits for files: cooldown, TX duty, minimum SNR
        block = self.limit_block(now)
        ok = []
        for i in ready:
            if self._item_is_file(i):
                if block:
                    continue
                e = self._measured_snr(i["next"], now)
                need = self.lim("lim_path_snr")        # 2.0.6: to start a file (the -5 dB one keeps it going)
                ow = self.oneway.get(i["next"])
                if ow is not None and now - ow < 1800 and not self.lim_override:
                    # 2.0.6: we hear it but it doesn't answer us: no files until it does (texts still go)
                    i["lim_why"] = "one-way path: %s hasn't answered us since %s" % (i["next"], self._clock(ow - now))
                    continue
                if e is not None and e < need and not self.lim_override:
                    i.setdefault("snr_wait", now)
                    i["lim_why"] = "path %+.1f dB, files need %+.1f dB to start" % (e, need)
                    if now - i["snr_wait"] > 1800:
                        self.fwdq.remove(i)
                        i.pop("snr_wait", None)
                        self._fail(i, "path to %s too weak for files for 30 min (%s)" % (i["next"], i["lim_why"]))
                    continue
                i.pop("snr_wait", None)
                i.pop("lim_why", None)
            ok.append(i)
        if not ok:
            return False
        hop = ok[0]["next"]
        batch = [i for i in ok if i["next"] == hop]
        files = [i for i in batch if self._item_is_file(i)]
        if len(files) > 1 and (self.lim("lim_cool_min") > 0 or self.lim("lim_duty") > 0):
            batch = [i for i in batch if i not in files[1:]]   # one file per link: the cooldown sits between files
        for i in batch:
            self.fwdq.remove(i)
        self.cmd_connect(hop, now)
        if self.state != "connecting":
            self.fwdq.extend(batch)
            return False
        if any(self._item_is_file(i) for i in batch):
            self.lim_override = False             # 'Send now anyway' covers this one delivery
        self.auto_batch = batch
        self.emit("log", text="Delivering %d message(s) to %s" % (len(batch), hop))
        self._outbox_changed()
        return True

    def _auto_connected(self):
        """Linked to the next hop. Short messages go straight away. Files first ask HAVE? (one short
        exchange): only what the other station doesn't already have is sent, and a file it holds part
        of resumes from where it stopped."""
        big = []
        tw, need = self.two_way(), self.lim("lim_path_snr")
        weak = tw is not None and tw < need and not self.lim_override and self.peer_report is not None
        for item in list(self.auto_batch or []):
            item["done"] = False
            item["answered"] = True       # the hop answered: the path is real
            if self._item_is_file(item):
                if weak:
                    # 2.0.6: now we know both directions, and one is too weak to start a file
                    self.auto_batch.remove(item)
                    item["not_before"] = self.now_hint + 300 + random.uniform(*WAKE_S)
                    item.setdefault("snr_wait", self.now_hint)
                    item["lim_why"] = "path %+.1f dB, files need %+.1f dB to start" % (tw, need)
                    self.fwdq.append(item)
                    self.emit("log", text="%s: we hear it at %+.1f dB, it hears us at %+.1f dB - too weak to start "
                                          "%s (files need %+.1f dB both ways). It waits in the Outbox."
                              % (self.peer, self.link_snr, self.peer_report[0], item["desc"], need))
                    continue
                big.append(item)
            else:
                self._queue_msg(self._routed_body(item), item)
        if big:
            q = " ".join(self._have_tok(i) for i in big)
            self._queue_msg(b"H" + ("? " + q).encode())     # 2.0.2: "?" (older versions read "HAVE?" the same)
            self.have_wait = dict(items=big, until=self.now_hint + HAVE_WAIT_S)
            self.emit("log", text="Asking %s HAVE? %s" % (self.peer, " ".join(i["oid"] for i in big)))

    def _delivered_item(self, it, hop):
        """An item is off our hands: delivered to its destination (D2D) or handed to a relay."""
        dst = it["hdr"].get("dst")
        if hop == dst:
            self.d2d_out["%s>%s" % (it["oid"], dst)] = self.wall()
            status = "D2D %s" % dst
        else:
            status = "handed to %s for %s" % (hop, dst)
        self._archive(it, status)

    def _archive(self, it, status):
        self.archive.append(dict(oid=it["oid"], desc=it["desc"], status=status, when=self.wall(),
                                 src=it["hdr"].get("src"), dst=it["hdr"].get("dst")))
        for lst in (self.fwdq, self.failed, self.fwdbox):
            if it in lst:
                lst.remove(it)

    def forward_rows(self):
        """The Forward box: traffic we hold for other stations (red count) + pickups offered to us."""
        rows = [dict(oid=i["oid"], dst=i["hdr"].get("dst"), src=i["hdr"].get("src"), desc=i["desc"],
                     size=len(i.get("inner", b"")), held=self.wall() - i.get("t0", self.wall()),
                     note=i.get("why", "")) for i in self.fwdbox]
        return rows

    def _link_items_down(self, peer, now):
        """2.0.6: the link ended with messages queued in it by hand: unfinished ones go to the Outbox
        (part of a file got through: it resumes from there after the cooldown)."""
        items, self.link_items = self.link_items, []
        for it in items:
            if it.get("done"):
                continue
            if it.pop("cut", False) or (it.get("sent_frac", 0) > 0.02 and self._item_is_file(it)):
                it["cut"] = True
                self._hold_resume(it, now)
            else:
                it.pop("sent_frac", None)
                it["not_before"] = now + random.uniform(*WAKE_S)
                self.fwdq.append(it)
                self.emit("log", text="%s didn't finish in the link - it goes from the Outbox" % it["desc"])
        self._outbox_changed()

    def _half_open(self, why, now):
        """2.0.6: we answered a call but the caller never heard our answer. It isn't in the link, so
        nothing is sent (no DISC): our side just ends it."""
        peer = self.peer
        self.oneway[peer] = now
        self.emit("log", text="%s - ending our side of the link (no DISC: it isn't linked). "
                              "We hear %s, but it doesn't hear us: one-way path." % (why, peer))
        self._link_down("Link ended: %s never heard our answer" % peer)

    def _auto_link_down(self, now):
        batch, self.auto_batch = self.auto_batch, None
        rounded = False
        for item in batch or []:
            if item.get("done"):
                continue
            if item.pop("busy", False):               # 2.0.1: it was busy, not gone: try later, no penalty
                item.pop("_have", None)
                item["not_before"] = now + BUSY_RETRY_S + random.uniform(0, 60)
                self.fwdq.append(item)
                continue
            if item.get("refused"):
                why = item.pop("refused")
                item.pop("sent_frac", None)
                self._fail(item, why)
                continue
            if item.get("cut") or (item.get("sent_frac", 0) > 0.02 and self._item_is_file(item)):
                self._hold_resume(item, now)        # 1.9.9: part of it got through - resume later
                continue
            item.pop("_have", None)
            item["tries"] += 1
            noanswer = not getattr(self, "_last_answered", False)
            if not rounded:
                rounded = True
                info = self._round_failed(item["next"], now, noanswer)
                said = False
            if ((item["tries"] >= FWD_RETRIES or noanswer)
                    and item["hdr"].get("src") == self.mycall and not item.get("searched")):
                # our own message and the path we knew didn't answer (one full connect attempt
                # with no reply at all, or repeated drops): avoid that hop for a while and look
                # for another path before giving up
                hop = item["next"]
                self.dead[tuple(sorted((self.mycall, hop)))] = now + DEAD_LINK_S
                self.routes.pop(item["hdr"]["dst"], None)
                item["searched"], item["tries"] = True, 0
                dst = item["hdr"]["dst"]
                if not said:
                    said = True
                    self.emit("log", text="%s Searching the network for another path to %s."
                              % (info or "%s did not answer." % hop, dst))
                self.waiting.setdefault(dst, []).append(item)
                if dst not in self.find_pending:
                    self.cmd_find(dst, now)
                continue
            if item["tries"] >= FWD_RETRIES:
                if info and not said:
                    said = True
                    self.emit("log", text=info)
                self.emit("relay_fail", desc=item["desc"], hop=item["next"])
                self.routes.pop(item["hdr"]["dst"], None)
                self._fail(item, "next hop %s did not answer (%d tries)" % (item["next"], item["tries"]))
                # (a relay holds it in its Forward box; the next Call Out tells the net: no extra TX)
            else:
                wait = self._call_wait(item["next"], now) if noanswer else 90 * item["tries"] + random.uniform(0, 30)
                item["not_before"] = now + wait
                item["backoff"] = bool(noanswer)
                item["why"] = "no answer from %s - tries again at %s, or when it's heard" % (
                    item["next"], self._clock(wait)) if noanswer else ""
                self.fwdq.append(item)
                if not said:
                    said = True
                    if noanswer:
                        self.emit("log", text="%s Trying again at %s, or sooner if it's heard again."
                                  % (info, self._clock(wait)))
                    else:
                        self.emit("log", text="%s didn't get through - trying again at %s"
                                  % (item["desc"], self._clock(wait)))
        self._outbox_changed()

    def _clock(self, secs):
        return time.strftime("%H:%M", time.localtime(self.wall() + secs))

    def _call_wait(self, hop, now):
        """2.0.6: how long to wait before calling hop again after unanswered rounds: 5, 10, then
        20 min, never more than CALL_ROUNDS_HOUR rounds an hour, plus 15-60 s at random so two
        stations that both have traffic don't call each other at the same moment."""
        r = [x for x in self.call_rounds.get(hop, []) if now - x < 3600]
        k = max(1, len(r))
        wait = CALL_BACKOFF_S[min(k - 1, len(CALL_BACKOFF_S) - 1)]
        if len(r) >= CALL_ROUNDS_HOUR:
            wait = max(wait, r[-CALL_ROUNDS_HOUR] + 3600 - now)
        return wait + random.uniform(*WAKE_S)

    def _round_failed(self, hop, now, noanswer):
        """2.0.6: a round of calls to hop got no answer: count it (for the backoff) and say what
        happened in words. Returns that text ("" if the link had connected)."""
        calls = getattr(self, "_fail_calls", None) or (self.CONNECT_TRIES + 1)
        self._fail_calls = None
        if not noanswer:
            return ""
        self.call_rounds[hop] = [x for x in self.call_rounds.get(hop, []) if now - x < 3600] + [now]
        h = self.heard.get(hop)
        if (h is not None and now - h[0] < ONEWAY_HEARD_S and h[1] >= REACH_SNR
                and getattr(self, "heard_src", {}).get(hop, "HFC") == "HFC"):
            self.oneway[hop] = now
            return ("No answer from %s after %d calls. We hear it at %+.1f dB (%s ago), but it may not hear us "
                    "(one-way path)." % (hop, calls, h[1], fmt_age(now - h[0])))
        return "No answer from %s after %d calls." % (hop, calls)

    def _wake(self, call, snr, now):
        """2.0.6: a station we stopped calling (no answer) was heard again on HF Courier: call it
        soon, after a random 15-60 s, unless it already had its rounds this hour."""
        if snr < REACH_SNR:
            return
        r = [x for x in self.call_rounds.get(call, []) if now - x < 3600]
        if len(r) >= CALL_ROUNDS_HOUR:
            return
        woke = 0
        for it in self.fwdq:
            if it.get("next") == call and it.get("backoff") and it["not_before"] > now + WAKE_S[1]:
                it["not_before"] = now + random.uniform(*WAKE_S)
                it["why"] = ""
                woke += 1
        if woke:
            self.emit("log", text="%s heard again (%+.1f dB) - calling it within a minute (%d message%s waiting)"
                      % (call, snr, woke, "" if woke == 1 else "s"))
            self._outbox_changed()

    def _on_routed(self, body, now):
        try:
            hj, inner = body[1:].split(b"\n", 1)
            hdr = json.loads(hj)
        except Exception:
            self.emit("log", text="Damaged relay message")
            return
        if hdr.get("dst") == self.mycall:
            path = hdr.get("hops", [])
            if hdr.get("id"):
                self.rx_qids[str(hdr["id"])] = self.wall()     # HAVE?: we have it
            self._deliver(inner, hdr.get("src", "?"), path)
            return
        if len(hdr.get("hops", [])) >= 6:
            return
        via = hdr.get("via", [])
        hdr["hops"] = hdr.get("hops", []) + [self.mycall]
        nxt = via[0] if via else hdr["dst"]
        hdr["via"] = via[1:]
        q = str(hdr.get("id") or "")
        if not q or q in {i["oid"] for i in self._all_items()}:
            q = self._new_oid()
        item = dict(hdr=hdr, inner=inner, tries=0, not_before=now + 3, next=nxt, oid=q, t0=self.wall(),
                    desc="relay %s>%s" % (hdr.get("src"), hdr.get("dst")))
        if self._inner_is_file(inner) and len(inner) > self.lim_bytes():
            item["why"] = "over your %g KB file limit - click Forward to send it on anyway" % self.lim("lim_size_kb")
            self.fwdbox.append(item)
            self.emit("log", text="Holding %s for %s: %s is over your file size limit" % (q, hdr["dst"], _kb(len(inner))))
            self._outbox_changed()
            return
        if not self.network_on:          # Network OFF: keep it in the Forward box; the operator decides
            item["why"] = "Network is OFF - click Forward to send it on"
            self.fwdbox.append(item)
            self.emit("log", text="Holding %s from %s for %s in the Forward box (Network is OFF)"
                      % (q, hdr.get("src"), hdr["dst"]))
            self._outbox_changed()
            return
        self.fwdq.append(item)
        self.emit("log", text="Relaying message from %s to %s (next hop %s)" % (hdr.get("src"), hdr["dst"], nxt))

    def _deliver(self, body, src, via=None):
        via = via or []
        k = body[:1]
        if k in (b"H", b"h", b"K") and not via:      # 1.9.9 link control: HAVE? / answer / next key
            t = body[1:].decode("utf-8", "replace")
            if k == b"H":
                self._on_have_q(t, src)
            elif k == b"h":
                self._on_have_a(t, src)
            else:
                self.rx_next_key = t.strip()[:40]
            return
        if body[:1] == b"M":
            try:
                hj, rest = body[1:].split(b"\n", 1)
                meta = json.loads(hj)
                files, p, had = [], 0, []
                for f in meta.get("files", []):
                    if f.get("have"):                     # 2.0.8: left out, because we have it already
                        had.append((f["name"], self.have_contents(str(f["have"])) or f["name"]))
                        continue
                    files.append((f["name"], rest[p:p + f["size"]]))
                    p += f["size"]
            except Exception:
                self.emit("log", text="Received a damaged message")
                return
            self.emit("message", src=src, via=via, subject=meta.get("subj", ""), text=meta.get("text", ""),
                      files=files, had=had)
            return
        if body[:1] == b"T":
            self.emit("chat", src=src, text=body[1:].decode("utf-8", "replace"), via=via)
        elif body[:1] == b"F":
            nl = body[1]
            name = body[2:2 + nl].decode("utf-8", "replace")
            if not via:                             # 2.0.1: remembered for HAVE? (contents only, not saved)
                self.rx_fsha = getattr(self, "rx_fsha", set())
                sha, old = self._sha8(body[2 + nl:]), self._sha8(body)     # old: what versions before 2.0.8 ask with
                was = self.have_contents(sha)
                if was is not None:                 # 2.0.2: a small file can arrive whole before "have it" did
                    self.emit("log", text="%s sent %s - we already have it%s" % (
                        src, name, "" if was in ("", name) else " (as %s)" % was))
                    self.rx_fsha.add(old)
                    return
                self.rx_fsha |= {sha, old}
            self.emit("file", src=src, name=name, data=body[2 + nl:], via=via)

    # ---------------------------------------------------------- roll call
    def learn(self, call):
        call = valid_call(call or "")
        if call and call != self.mycall and call not in self.roster:
            self.roster.insert(0, call)          # 2.0.4: newly heard stations go to the top, where you see them
            self.emit("roster", roster=list(self.roster))

    def forget(self, call):
        if call in self.roster:
            self.roster.remove(call)
            self.emit("roster", roster=list(self.roster))

    def _ch1_ok(self):
        return 1 in self.rx_channels()

    def cmd_rollcall(self, text="", roster=None, reports=None, fast=True):
        """2.0.9: fast by default (see RC_FAST_LEN). fast=False: the older kind, where everyone on the
        list gets a turn (kept to test against older versions)."""
        if self.state != "idle" or self.rc_active or self.rc_pending:
            return
        if fast:
            self.rc_roster = [c for c in (roster if roster is not None else self.roster) if c != self.mycall]
            spots = 2 * NB_CHANNELS if self._ch1_ok() and not self._link_on(1, self.now_feed) else NB_CHANNELS
            text = (text or "").replace("|", "/")[:60].strip()
            if text == RC_TEXT:
                text = ""                         # everyone knows the standard words: don't send them
            self.rc_pending = (self.rc_roster, NB_CHANNELS, False, spots)
            self.rc_start_at = self.now_feed
            self.rc_heard, self.rc_told, self.rc_clash, self._rc_idle = {}, set(), 0, 0
            self._net_reset(self.mycall)
            p = ("%s|%d||%s|F%d,G00000" % (self.mycall, NB_CHANNELS, text, spots)).encode("utf-8")
            self.ctrlq.append((T_ROLLCALL, 1 if len(p) <= 64 else CHECKIN_LEVEL, p))
            self._rc_js8_due = self.js8_ok()
            self.emit("log", text="Roll call: everyone on the air answers at once (%d spots%s)" % (
                spots, "" if spots > NB_CHANNELS else ", channel 2 only"))
            return
        if reports is None:
            reports = bool(self.cfg.get("rc_reports", True))
        roster = [c for c in (roster if roster is not None else self.roster) if c != self.mycall]
        if len(roster) > ROSTER_MAX:
            self.emit("log", text="Roster has %d stations; only the first %d fit in one roll call"
                      % (len(roster), ROSTER_MAX))
        roster = roster[:ROSTER_MAX]
        nopen = max(1, int(self.cfg.get("open_slots", 7)))
        # enough open positions for the HF Courier stations we've heard lately that aren't on the roster
        now_ = self.now_feed
        extra = [c for c, h in self.heard.items() if c not in roster and now_ - h[0] < HEARD_FRESH]
        if extra:
            nopen = max(nopen, min(ROSTER_MAX - len(roster), int(math.ceil(len(extra) * 1.5))))
        text = (text or RC_TEXT).replace("|", "/")[:60]
        p = "%s|%d|%s|%s" % (self.mycall, nopen, ",".join(roster), text)
        # flags: S = HFC? (everyone also sends the last 3 HF Courier stations it heard);
        # G = ms from the end of this frame to group 1 (filled in when sent, so the groups
        # start on JS8 periods). Receivers just follow the frame: no clock needed.
        p += "|%sG00000" % ("S," if reports else "")
        self.rc_pending = (roster, nopen, reports)
        self.rc_start_at = self.now_feed + self.period_wait(force=self.rc_timing())
        self.rc_heard = {}
        p = p.encode("utf-8")
        # roll calls go out at HF1 (most robust); big rosters use HF2 blocks to keep them short
        self.ctrlq.append((T_ROLLCALL, 1 if len(p) <= 64 else CHECKIN_LEVEL, p))
        groups = math.ceil((len(roster) + nopen) / NB_CHANNELS)
        self.emit("log", text="Roll call: %d roster + %d open positions = %d group(s) of 7%s, about %.0f s"
                  % (len(roster), nopen, groups, " + HFC? answers" if reports else "",
                     groups * NB_GROUP * (2 if reports else 1) + 8))

    def cmd_forget(self, call):
        self.forget(call)

    def cmd_move(self, call, d):
        if call in self.roster:
            i = self.roster.index(call)
            j = max(0, min(len(self.roster) - 1, i + d))
            self.roster[i], self.roster[j] = self.roster[j], self.roster[i]
            self.emit("roster", roster=list(self.roster))

    def cmd_unproto(self, dst, text):
        p = ("%s>%s|%s" % (self.mycall, (dst or "ALL").upper(), text)).encode("utf-8")[:240]
        self.ctrlq.append((T_UNPROTO, 2, p))

    # ---------------------------------------------------------- receive side
    def feed(self, x, now):
        """Received audio (real frequencies, 8 kHz)."""
        x = np.asarray(x, np.float32)
        self._setup_channels()
        if self.in_sh is not None:
            x = self.in_sh(x)                 # real plan -> engine (main channel at 1500 Hz)
        if len(x) >= 256:
            S = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
            f = np.fft.rfftfreq(len(x), 1 / FS)
            inb = S[(f > 1250) & (f < 1750)].mean()
            self.energy.append(inb)
            outb = np.concatenate([S[(f > 600) & (f < 1000)], S[(f > 2000) & (f < 2400)]]).mean()
            nf = min(inb, outb)
            self.noise_floor = nf if self.noise_floor is None else 0.98 * self.noise_floor + 0.02 * nf
            for c, off in CH_OFF.items():
                e = S[(f > CENTER + off - 250) & (f < CENTER + off + 250)].mean()
                self.ch_energy[c].append(e)
                n0 = self.ch_noise[c]
                # noise floor: follows quickly down, slowly up (signals don't lift it)
                self.ch_noise[c] = e if n0 is None else (0.9 * n0 + 0.1 * e if e < n0 else 0.998 * n0 + 0.002 * e)
                # the channel's outer 200 Hz (away from the main channel): what a narrow filter cuts
                c0 = CENTER + off
                lo, hi = (c0 - 250, c0 - 50) if off < 0 else (c0 + 50, c0 + 250)
                ee = S[(f > lo) & (f < hi)].mean()
                m0 = self.edge_noise[c]
                self.edge_noise[c] = ee if m0 is None else (0.9 * m0 + 0.1 * ee if ee < m0 else 0.998 * m0 + 0.002 * ee)
            self._passband_check(now)
        for c in CH_OFF:
            if self.channel_busy(c):
                self.ch_last_busy[c] = now
        if self.channel_busy(self._lbt_ch(now)):
            # listen before talk: after the channel clears, wait a random 1-4 s
            # before starting anything of our own, so waiting stations don't all
            # key up the moment the frequency goes quiet.
            self.next_unsolicited = max(self.next_unsolicited, now + self.turn_delay(now))
        self.now_feed = now
        if self.nb is not None:
            self._nb_feed(x, now)
            self.nbm = None
        else:
            self._nbm_feed(x, now)
        from scipy.signal import sosfilt
        chs = self.rx_channels()
        for c in chs:
            dsp = self.ch_dsp[c]
            if c not in self._fed:                 # (re)starting this channel
                dsp[1] = np.zeros_like(dsp[1])
                self.rxs[c].reset()
            y, dsp[1] = sosfilt(dsp[0], x, zi=dsp[1])
            if dsp[2] is not None:
                y = dsp[2](y)
            for fr in self.rxs[c].feed(y):
                fr.ch = c
                self._on_frame(fr, now)
        self._fed = set(chs)

    def _passband_check(self, now):
        """The radio's receive filter: band noise on a channel far below the main channel's means
        the filter cuts it off (older radios) - that channel is left out until it comes back."""
        if now - getattr(self, "_pb_t", -1e9) < 5.0:
            return
        self._pb_t = now
        n2 = self.ch_noise.get(2)
        if not n2 or self.state != "idle" or self.channel_busy(2):
            return
        for c in (1, 3, 4):
            nc = self.edge_noise.get(c)
            if not nc:
                continue
            low = 10 * np.log10(max(nc, 1e-12) / n2) < -10.0
            if low and c not in self.pb_off:
                self._pb_cnt = getattr(self, "_pb_cnt", {})
                self._pb_cnt[c] = self._pb_cnt.get(c, 0) + 1
                if self._pb_cnt[c] >= 6:                  # 30 s in a row
                    self.pb_off.add(c)
                    self.emit("log", text="Channel %s is outside your radio's receive filter (its noise "
                                          "is 10 dB lower) - not using it. A wider filter brings it back."
                              % CH_NAMES[c])
            elif not low:
                getattr(self, "_pb_cnt", {}).pop(c, None)
                if c in self.pb_off:
                    self.pb_off.discard(c)
                    self.emit("log", text="Channel %s is back inside your radio's filter" % CH_NAMES[c])

    # ---------------------------------------------------------- file fill (two senders at once)
    # ---------------------------------------------------------- saving blocks we hear (1.9.7)
    def _overhear_fill(self, f, now):
        """Every station keeps the good blocks of any Get file transfer it hears (receive only)."""
        if f.payload is None and f.type != T_FDATA:
            return
        t = f.type
        try:
            parts = f.payload.decode("utf-8", "replace").split("|") if t != T_FDATA else []
        except Exception:
            return
        if t == T_FREQ and len(parts) >= 3:
            self.ov_q[parts[2]] = dict(req=parts[0].upper(), name=os.path.basename(parts[1]), t=now)
        elif t == T_FHAVE and len(parts) >= 4:
            try:
                qid, size, sha = ((parts[2], int(parts[3]), parts[4]) if len(parts) >= 6 else
                                  (parts[1], int(parts[2], 16), parts[3]))
            except ValueError:
                return
            q = self.ov_q.get(qid)
            if q is not None and "sha" not in q:
                q.update(size=size, sha=sha, src=parts[0].upper())
        elif t == T_FILL and len(parts) >= 2:
            if parts[1] in self.ov_q:
                self.ov_sid[f.sid] = parts[1]
        elif t == T_FDATA:
            q = self.ov_q.get(self.ov_sid.get(f.sid, ""))
            if not q or "sha" not in q:
                return
            fl = self.fill
            if fl is not None and fl.get("sha") == q["sha"]:
                return                                 # our own request: handled there
            nblk = max(1, -(-q["size"] // FILL_BLOCK))
            pt = self._partial(q["name"], q["size"], q["sha"], q.get("src", "?"))
            new = 0
            for ok, c in f.chunks or []:
                if ok and len(c) >= 4:
                    i, ln = int.from_bytes(c[:3], "big"), c[3]
                    if 0 <= i < nblk and i not in pt["blocks"] and len(c) >= 4 + ln:
                        pt["blocks"][i] = bytes(c[4:4 + ln])
                        new += 1
            if new:
                pt["t_last"] = self.wall()
                self._partials_dirty = True
                self._partial_check(pt)

    def _partial(self, name, size, sha, src):
        key = "%s|%s" % (name, sha)
        pt = self.partials.get(key)
        if pt is None:
            pt = self.partials[key] = dict(key=key, name=name, size=size, sha=sha, src=src, blocks={},
                                          t_first=self.wall(), t_last=self.wall(), ours=False)
        return pt

    def _partial_check(self, pt):
        nblk = max(1, -(-pt["size"] // FILL_BLOCK))
        if len(pt["blocks"]) >= nblk:
            data = b"".join(pt["blocks"][i] for i in range(nblk))
            if self._sha8(data) == pt["sha"]:
                self.partials.pop(pt["key"], None)
                self.emit("file", name=pt["name"], data=data, src="%s (blocks heard on the air)" % pt["src"],
                          via=[], fill=True)
            else:
                pt["blocks"].clear()                       # a bad block slipped in: start over
        self._partials_changed()

    def partial_rows(self):
        out = []
        for pt in self.partials.values():
            nblk = max(1, -(-pt["size"] // FILL_BLOCK))
            have = len(pt["blocks"])
            missing = [i for i in range(nblk) if i not in pt["blocks"]]
            out.append(dict(key=pt["key"], name=pt["name"], src=pt["src"], size=pt["size"], have=have,
                            total=nblk, missing=_fmt_ranges(missing) if missing else "",
                            map="".join("#" if i in pt["blocks"] else "." for i in range(nblk)),
                            age=self.wall() - pt["t_last"], ours=pt.get("ours", False)))
        return sorted(out, key=lambda r: r["age"])

    def _partials_changed(self):
        self._partials_dirty = True
        self.emit("partials", rows=self.partial_rows())

    def cmd_get_missing(self, key, now=0.0):
        """Ask the net for the blocks we don't have (Get file; blocks we hold are kept)."""
        pt = self.partials.get(key)
        if pt is None:
            return
        self.cmd_get_file(pt["name"], now)

    def cmd_delete_partial(self, key):
        if self.partials.pop(key, None) is not None:
            self._partials_changed()

    def save_partials(self):
        p = self._state_path("partials.json")
        if not p or not self._partials_dirty:
            return
        self._partials_dirty = False
        try:
            self._atomic_write(p, [dict({k: v for k, v in pt.items() if k != "blocks"},
                                        blocks={str(i): base64.b64encode(b).decode() for i, b in pt["blocks"].items()})
                                   for pt in self.partials.values()])
        except (OSError, TypeError, ValueError) as e:
            self.emit("log", text="Could not save partial files: %s" % e)

    def load_partials(self):
        p = self._state_path("partials.json")
        if not p or not os.path.exists(p):
            return
        try:
            with open(p, encoding="utf-8") as f:
                for d in json.load(f):
                    d["blocks"] = {int(i): base64.b64decode(b) for i, b in d.get("blocks", {}).items()}
                    self.partials[d["key"]] = d
        except (OSError, ValueError, KeyError) as e:
            self.emit("log", text="Could not read saved partial files: %s" % e)
        if self.partials:
            self.emit("partials", rows=self.partial_rows())

    def _partials_housekeeping(self, now):
        keep_h = cfg_float(self.cfg, "partial_hours", 48.0)
        wall = self.wall()
        for k, pt in list(self.partials.items()):
            if keep_h > 0 and wall - pt["t_last"] > keep_h * 3600:
                del self.partials[k]
                self.emit("log", text="Partial file %s removed (kept %g h)" % (pt["name"], keep_h))
                self._partials_changed()
            elif pt.get("ours") and not pt.get("asked") and wall - pt["t_last"] > 600 \
                    and self.fill is None and self.state == "idle":
                pt["asked"] = True                      # once, 10 min after our file fill stopped
                if self.cfg.get("network"):
                    self.emit("log", text="Asking the net for the rest of %s (Network ON)" % pt["name"])
                    self.cmd_get_missing(k, now)
                else:
                    self._prompt_once("partial:" + k, "partial_waiting", name=pt["name"], key=k)
        for q in [q for q, v in self.ov_q.items() if now - v["t"] > 3600]:
            self.ov_q.pop(q, None)
        self.save_partials()

    # ---------------------------------------------------------- fldigi / FLMSG (1.9.7)
    def _fldigi_tick(self, now):
        # 1.9.12: "Listen to fldigi" is turned off: polling fldigi's XML-RPC port while other software also
        # uses it could freeze fldigi. It stays off until there's a better way (see CHANGELOG).
        if not FLDIGI_LINK_ENABLED or not self.cfg.get("fldigi_on"):
            if self.fldigi is not None:
                self.fldigi.stop = True
                self.fldigi = None
            return
        if self.fldigi is None:
            self.fldigi = FldigiLink(self.cfg.get("fldigi_host", "127.0.0.1"), int(self.cfg.get("fldigi_port", 7362)))
            self.emit("log", text="Listening to fldigi (receive only) at %s" % self.fldigi.url)
        new = self.fldigi.take()
        if new:
            self.fldigi_text(new)
        c = self.fldigi.connected
        if c != getattr(self, "_fl_conn", None):
            self._fl_conn = c
            self.emit("fldigi", connected=c)

    def fldigi_text(self, new):
        """Text fldigi copied: look for complete FLMSG forms (checksum checked)."""
        self.fl_text = (self.fl_text + new)[-200000:]
        end = self.fl_text.rfind("[WRAP:end]")
        if end < 0:
            return
        chunk, self.fl_text = self.fl_text[:end + 10], self.fl_text[end + 10:]
        for name, body, chk, ok in find_wraps(chunk):
            key = (name, chk)
            if key in self.fl_done:
                continue
            if not ok:
                cp = self.fl_copies.setdefault(key, [])
                cp.append(body)
                fixed = combine(name, chk, cp, max_tries=32) if len(cp) >= 2 else None
                if fixed is None:
                    self.emit("log", text="FLMSG form %s copied with errors (copy %d; HF Courier rebuilds it "
                                          "when it hears it again)" % (name, len(cp)))
                    self.emit("flmsg", name=name, ok=False, copies=len(cp))
                    continue
                body = fixed
                self.emit("log", text="FLMSG form %s rebuilt from %d damaged copies - checksum good" % (name, len(cp)))
            self.fl_done.add(key)
            self.fl_copies.pop(key, None)
            self.emit("file", name=name, data=body.encode("latin-1", "replace"), src="fldigi", via=[], flmsg=True)

    def _fill_chs(self):
        """Channels a Get file can use: holder k sends on FILL_CH[k], in that order."""
        return [c for c in FILL_CH if c in self.rx_channels()][:FILL_MAX_HOLDERS]

    def _fill_dir(self):
        return self.cfg.get("rx_dir") or os.path.join(os.path.expanduser("~"), "HFCourier", "received")

    def _find_file(self, name):
        """A file someone asked for (Get file): Received files, then the files you chose to share."""
        d = self._fill_dir()
        try:
            for fn in os.listdir(d):
                if fn.lower() == name.lower() and os.path.isfile(os.path.join(d, fn)):
                    return os.path.join(d, fn)
        except OSError:
            pass
        for sp in self.cfg.get("shared") or []:          # 2.0.1: "Files I share"
            if os.path.basename(sp).lower() == name.lower() and os.path.isfile(sp):
                return sp
        return None

    @staticmethod
    def _sha8(data):
        import hashlib
        return hashlib.sha1(data).hexdigest()[:8].upper()

    def cmd_get_file(self, name, now=0):
        """Ask the net for a file by name. Stations that have it in Received files offer it;
        the two best send different blocks at the same time (1500 Hz and 850 Hz)."""
        name = os.path.basename(str(name).strip()).replace("|", "_")
        if not name:
            return
        if self.state != "idle" or self.fill is not None:
            self.emit("log", text="File request: finish the current link or file fill first")
            return
        qid = "%04X" % random.randint(0, 0xFFFF)
        # 1.9.11: name the stations we hear best (they answer one at a time, in that order); a short
        # code per station keeps the request as short as before. No roster needed: it's who we hear
        # now, best first. Stations we didn't name answer afterwards, in open turns.
        base = "%s|%s|%s|" % (self.mycall, name, qid)
        cap = 48 if len(base.encode("utf-8")) <= 44 else SEG_CAP
        room = max(0, (cap - len(base.encode("utf-8"))) // 4)
        names = self._offer_list(now)[:min(room, len(self._fill_chs()) + 2, 6)]
        payload = base + "".join("%04X" % call_hash(c) for c in names)
        seq_ = list(range(len(names))) + [100 + j for j in range(OPEN_TURNS)]
        self.fill = dict(stage="ask", name=name, qid=qid, sid=(int(qid, 16) & 255) or 1, t0=now,
                         until=now, deadline=now + 240, offers=[], seq=0, names=names, turns=seq_,
                         ti=-1, ask_tx=False, next_ti=0, turn=None, turn_t0=None)
        self.ctrlq.append((T_FREQ, 1, payload.encode("utf-8")))
        self.emit("fill", what="asking", name=name)
        self.emit("log", text="Asking the net for file %s (stations that have it will offer it)" % name)

    def _offer_list(self, now):
        """Stations we hear now, best first (fresh Stations heard, good enough to carry data)."""
        rows = [(snr, c) for c, (t, snr) in self.heard.items()
                if c != self.mycall and now - t < HEARD_FRESH and snr >= REACH_SNR]
        return [c for _, c in sorted(rows, reverse=True)]

    def _offer_go(self, sv, now, jitter=0.0, again=False, aux=None):
        """Our turn to offer (holder): one short offer right after the requester's call. again: an
        extra turn after a collision (our first offer may not have been heard)."""
        if sv.get("active") or (sv.get("offered") and not again):
            return
        sv["my_aux"] = aux
        self.offer_tx = dict(due=now + OFFER_GAP_S + jitter, pl=sv["pl"], qid=sv["qid"],
                             until=now + OFFER_GAP_S + jitter + 3.0)

    def _fill_busy(self, now):
        if self.fill is not None:
            return True
        return any(now - v["last"] < 45 for v in self.serve.values() if v.get("active"))

    def _on_fill_frame(self, f, now):
        t = f.type
        self._overhear_fill(f, now)
        try:
            parts = f.payload.decode("utf-8", "replace").split("|") if t != T_FDATA else []
        except Exception:
            return
        if t == T_FREQ and len(parts) >= 3:
            req, name, qid = parts[0].upper(), parts[1], parts[2]
            self._hear(req, f.snr, now, ch=getattr(f, "ch", None))
            if req == self.mycall or not self.cfg.get("share_files", True) or self.state != "idle" \
                    or not self.allowed(req):
                return
            p = self._find_file(name)
            if not p:
                return
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                return
            if not data or len(data) > 2000000:
                return
            if not self.network_on:            # 1.9.9: Network OFF answers nothing by itself
                self.emit("log", text="%s asked for file %s - we have it, but Network is OFF (not offering)"
                          % (req, name))
                return
            if len(data) > self.lim_bytes():
                self.emit("log", text="%s asked for file %s - it's %s, over your %g KB limit (not offering)"
                          % (req, name, _kb(len(data)), self.lim("lim_size_kb")))
                return
            why = self.limit_block(now)
            if why:
                self.emit("log", text="%s asked for file %s - not offering: %s" % (req, name, why))
                return
            sha = self._sha8(data)
            codes = parts[3] if len(parts) > 3 else ""
            codes = [codes[i:i + 4].upper() for i in range(0, len(codes) - 3, 4)]
            mine = "%04X" % call_hash(self.mycall)
            idx = codes.index(mine) if mine in codes else None
            pl = "%s|%s|%X|%s" % (self.mycall, qid, len(data), sha)        # short offer (fits 24 bytes)
            try:
                sid = (int(qid, 16) & 255) or 1
            except ValueError:
                sid = 0
            sv = self.serve[qid] = dict(req=req, data=data, sha=sha, name=name, last=now, active=False, offers=0,
                                        qid=qid, sid=sid, idx=idx, bucket=call_hash(self.mycall + qid) % OPEN_TURNS,
                                        named=bool(codes), offered=False, pl=pl)
            first = idx == 0 or (not codes and sv["bucket"] == 0)
            sv["turns_heard"] = [0 if codes else 100]
            if first:
                self._offer_go(sv, now, aux=sv["turns_heard"][0])   # the request itself calls the first turn
            if first:
                when = "offering now"
            elif idx is not None:
                when = "offering at turn %d" % (idx + 1)
            else:
                when = "offering in open turn %d" % (sv["bucket"] + 1)
            self.emit("log", text="%s asked for file %s: we have it (%d bytes), %s" % (req, name, len(data), when))
        elif t == T_FHAVE and len(parts) >= 4:
            try:
                if len(parts) >= 6:                       # older form: CALL|REQ|QID|size|sha|snr
                    h, req, qid, size, sha, tsnr = parts[0], parts[1], parts[2], int(parts[3]), parts[4], float(parts[5])
                else:                                     # 1.9.11: CALL|QID|size(hex)|sha
                    h, req, qid, size, sha, tsnr = parts[0], None, parts[1], int(parts[2], 16), parts[3], None
            except ValueError:
                return
            h = h.upper()
            self._hear(h, f.snr, now, ch=getattr(f, "ch", None))
            fl = self.fill
            if fl and fl["stage"] == "ask" and qid == fl["qid"] and (req is None or req.upper() == self.mycall):
                if not any(o["call"] == h for o in fl["offers"]):
                    fl["offers"].append(dict(call=h, size=size, sha=sha, rx=f.snr, tx=f.snr if tsnr is None else tsnr))
                    self.emit("log", text="%s has %s (%d bytes), heard %+.0f dB" % (h, fl["name"], size, f.snr))
                if fl.get("turn") is not None:
                    fl["turn"]["got"] = True
            sv = self.serve.get(qid)
            if sv is not None and not sv["active"]:
                sv["offers"] += 1
                if sv["offers"] >= FILL_MAX_HOLDERS:   # one per channel is all a file fill uses: stay quiet
                    self.timed = [tm for tm in self.timed if not (tm[3] and tm[3][0] == "fhave" and tm[3][1] == qid)]
        elif t == T_FNEXT:
            # the requester calls the next turn: aux = place in its list, or 100+ = open turn
            for qid_, sv in self.serve.items():
                if sv.get("sid") != f.sid or sv.get("active"):
                    continue
                a = f.aux
                th = sv.setdefault("turns_heard", [])
                th.append(a)
                if a < 100 and sv.get("idx") == a and not sv.get("offered"):
                    self._offer_go(sv, now, aux=a)
                elif a >= 100 and (sv.get("idx") is None or a > 100):
                    j = a - 100
                    if j < OPEN_TURNS and sv["bucket"] == j and not sv.get("offered"):
                        self._offer_go(sv, now, random.uniform(0, 0.3), aux=a)
                    elif j >= OPEN_TURNS:
                        # extra turn after a collision: only the stations that offered in the turn
                        # that collided (the one just before this pair), split in two by a callsign code
                        k = j - OPEN_TURNS
                        back = 2 if k % 2 == 0 else 3          # th[-1] is this turn
                        collided = th[-back] if len(th) >= back else None
                        if (collided is not None and sv.get("my_aux") == collided and
                                (call_hash(qid_ + self.mycall) >> (4 + k // 2)) % 2 == k % 2):
                            self._offer_go(sv, now, random.uniform(0, 0.3), again=True, aux=a)
        elif t == T_FILL and len(parts) >= 2:
            req, qid = parts[0].upper(), parts[1]
            self._hear(req, f.snr, now, ch=getattr(f, "ch", None))
            if self.offer_tx is not None and self.offer_tx["qid"] == qid:
                self.offer_tx = None                      # the transfer has started
            sv = self.serve.get(qid)
            if sv is None or req != sv["req"]:
                return
            if len(parts) > 2 and parts[2] == "DONE":
                self.serve.pop(qid, None)
                self.emit("log", text="File fill for %s done (%s)" % (req, sv["name"]))
                return
            for k, entry in enumerate(parts[2:]):
                bits = entry.split(",", 2)
                if len(bits) < 3 or bits[0].upper() != self.mycall:
                    continue
                try:
                    lvl = max(1, min(NLEVELS, int(bits[1])))
                except ValueError:
                    continue
                blocks = _parse_ranges(bits[2])
                sv["active"], sv["last"] = True, now
                chunks = []
                for i in blocks:
                    piece = sv["data"][i * FILL_BLOCK:(i + 1) * FILL_BLOCK]
                    if piece:
                        chunks.append(i.to_bytes(3, "big") + bytes([len(piece)]) + piece)
                if not chunks:
                    return
                payload = b"".join(c.ljust(CHUNK, b"\0") for c in chunks[:-1]) + chunks[-1]
                ch = FILL_CH[k] if k < len(FILL_CH) else 2
                if ch not in self.tx_channels(now):
                    self.emit("log", text="File fill: asked to send on channel %s, which we can't use now"
                              % CH_NAMES[ch])
                    return
                fr = [(T_FDATA, lvl, 0, f.seq, k + 1, payload)]
                self.fill_tx = (now + 0.6, fr, ch, f.sid)
                return
        elif t == T_FDATA:
            fl = self.fill
            if not fl or fl["stage"] != "run" or f.sid != fl["sid"]:
                return
            k = f.aux - 1
            if not (0 <= k < len(fl["holders"])):
                return
            ho = fl["holders"][k]
            ho["got"] = True
            good = n = 0
            for ok, c in f.chunks or []:
                n += 1
                if ok and len(c) >= 4:
                    i, ln = int.from_bytes(c[:3], "big"), c[3]
                    if 0 <= i < len(fl["have"]) and fl["have"][i] is None and len(c) >= 4 + ln:
                        fl["have"][i] = bytes(c[4:4 + ln])
                    good += 1
            ho["snr"] = f.o2snr if f.o2snr is not None else f.snr
            rec = level_for_snr(ho["snr"]) if f.o2snr is not None else min(level_for_snr(f.snr), HDR_SNR_CAP)
            if n and good == n:
                ho["lvl"] = max(1, min(rec, ho["lvl"] + 1, self.max_level()))
            elif good < 0.6 * max(1, n):
                ho["lvl"] = max(1, min(rec, ho["lvl"] - 1))
            ho["misses"] = 0
            done = sum(1 for b in fl["have"] if b is not None)
            self.emit("fill", what="progress", name=fl["name"], got=done, total=len(fl["have"]))

    def _fill_tick(self, now, rx_busy):
        """Requester side: choose holders, hand out blocks, collect, finish. Returns frames or None."""
        fl = self.fill
        if fl is None:
            return None
        if fl["stage"] == "ask":
            offers = fl["offers"]
            if fl.get("ask_tx") or fl.get("ti", -1) < 0:
                if now > fl["deadline"]:
                    self.fill = None
                    self.emit("fill", what="failed", name=fl["name"], why="the request could not be sent")
                return None
            tt = fl["turn"]
            age = now - fl["turn_t0"]
            # the first 0.6 s of a turn can't hold an offer yet (the holder keys 0.4 s in): readings
            # then are left over from before our own call
            busy = (self.channel_busy(2) or self.rxs[2].busy_strong) and age >= 0.6
            if busy:
                tt["busy"], tt["quiet"] = True, None
            elif tt["quiet"] is None:
                tt["quiet"] = now
            done = ((tt["got"] and not busy and now - tt["quiet"] >= 0.4) or
                    (not tt["busy"] and age >= OFFER_SILENT_S) or
                    (tt["busy"] and not busy and now - tt["quiet"] >= 1.2) or age > 25)
            if not done:
                return None
            a = fl["turns"][fl["ti"]]
            if tt["busy"] and not tt["got"] and a >= 100 and fl.get("retried", 0) < 2:
                # an open turn collided: two extra turns right away; the stations that collided split
                # between them by a second callsign code (a second collision splits once more)
                r = fl.get("retried", 0)
                fl["retried"] = r + 1
                fl["turns"][fl["ti"] + 1:fl["ti"] + 1] = [100 + OPEN_TURNS + 2 * r, 100 + OPEN_TURNS + 2 * r + 1]
            nxt = fl["ti"] + 1
            # open turns are only worth their airtime while we have fewer than 2 stations: a third or
            # fourth sender saves less than the empty turns cost
            if nxt < len(fl["turns"]) and fl["turns"][nxt] >= 100 and len(offers) >= 2:
                nxt = len(fl["turns"])
            if len(offers) < len(self._fill_chs()) and nxt < len(fl["turns"]):
                fl["ask_tx"], fl["next_ti"] = True, nxt
                return [(T_FNEXT, 1, 0, 0, fl["turns"][nxt], b"")]
            if not offers:
                self.fill = None
                self.emit("fill", what="failed", name=fl["name"], why="no station offered it")
                return None
            groups = {}
            for o in offers:
                groups.setdefault((o["size"], o["sha"]), []).append(o)
            best = max(groups.values(), key=lambda g: (len(g), max(min(o["rx"], o["tx"]) for o in g)))
            best.sort(key=lambda o: -min(o["rx"], o["tx"]))
            hs = best[:len(self._fill_chs())]
            size = hs[0]["size"]
            fl.update(stage="run", size=size, sha=hs[0]["sha"], have=[None] * max(1, -(-size // FILL_BLOCK)),
                      holders=[dict(call=o["call"], lvl=max(1, min(level_for_snr(min(o["rx"], o["tx"])),
                                                                     HDR_SNR_CAP, self.max_level())),
                                    misses=0, got=True, snr=min(o["rx"], o["tx"])) for o in hs],
                      wait_until=0.0, sent=False, t_run=now)
            fl["chs"] = self._fill_chs()[:len(hs)]
            pt = self.partials.get("%s|%s" % (fl["name"], fl["sha"]))
            if pt:                                       # blocks we already hold: ask only for the rest
                for i, b in pt["blocks"].items():
                    if 0 <= i < len(fl["have"]):
                        fl["have"][i] = b
                self.emit("log", text="Already holding %d of %d blocks of %s - asking only for the rest"
                          % (len(pt["blocks"]), len(fl["have"]), fl["name"]))
            self.emit("fill", what="start", name=fl["name"], holders=[o["call"] for o in hs], size=size)
            self.emit("log", text="File %s (%d bytes) from %s" % (
                fl["name"], size, ", ".join("%s (channel %s)" % (o["call"], CH_NAMES[FILL_CH[i]])
                                             for i, o in enumerate(hs))))
        if fl.get("tx_wait"):
            return None
        if fl["sent"]:
            busy = rx_busy or any(self.rxs[c].busy for c in fl.get("chs", []) if c in self._fed)
            allgot = all(h["got"] for h in fl["holders"])
            if not allgot and (now < fl["wait_until"] or busy):
                return None
            for h in fl["holders"]:
                if not h["got"]:
                    h["misses"] += 1
                    h["lvl"] = max(1, h["lvl"] - 1)
            fl["holders"] = [h for h in fl["holders"] if h["misses"] < FILL_MAX_MISSES]
            fl["sent"] = False
            if now < fl.get("next_at", 0):
                return None
        missing = [i for i, b in enumerate(fl["have"]) if b is None]
        pl = "%s|%s" % (self.mycall, fl["qid"])
        if not missing or not fl["holders"]:
            data = b"".join(b for b in fl["have"] if b is not None)
            ok = not missing and self._sha8(data) == fl["sha"]
            self.fill = None
            if ok:
                self.partials.pop("%s|%s" % (fl["name"], fl["sha"]), None)
            elif missing and any(b is not None for b in fl["have"]):
                pt = self._partial(fl["name"], fl["size"], fl["sha"], ",".join(h["call"] for h in fl.get("holders", [])) or "net")
                pt["ours"], pt["asked"], pt["t_last"] = True, False, self.wall()
                for i, b in enumerate(fl["have"]):
                    if b is not None:
                        pt["blocks"][i] = b
                self._partials_changed()
            if ok:
                self.emit("file", name=fl["name"], data=data, src=" + ".join(h["call"] for h in fl.get("holders", [])) or "net",
                          via=[], fill=True)
                self.emit("fill", what="done", name=fl["name"], secs=now - fl["t_run"], size=len(data))
            else:
                self.emit("fill", what="failed", name=fl["name"],
                          why="file check failed" if not missing else "the sending stations stopped answering")
            return [(T_FILL, 1, 0, 0, 0, (pl + "|DONE").encode())]
        # hand out blocks: each holder gets as many as its level carries, the faster one first
        entries, k = [], 0
        hs = sorted(range(len(fl["holders"])), key=lambda j: -fl["holders"][j]["lvl"])
        take = {j: [] for j in hs}
        cap = {j: max(1, LEVELS[fl["holders"][j]["lvl"]]["maxp"] // CHUNK) for j in hs}
        for i in missing:
            free = [j for j in hs if len(take[j]) < cap[j]]
            if not free:
                break
            j = free[k % len(free)]
            k += 1
            take[j].append(i)
        air = 0.0
        for j, h in enumerate(fl["holders"]):
            if not take.get(j):
                entries.append("%s,%d," % (h["call"], h["lvl"]))   # keeps each holder on its channel
                continue
            entries.append("%s,%d,%s" % (h["call"], h["lvl"], _fmt_ranges(take[j])))
            h["got"] = False
            last = take[j][-1]
            nb = CHUNK * (len(take[j]) - 1) + 4 + min(FILL_BLOCK, fl["size"] - last * FILL_BLOCK)
            air = max(air, frame_airtime(h["lvl"], nb, T_FDATA))
        fl["seq"] = (fl["seq"] + 1) & 255
        fl["air"] = air
        fl["sent"] = True
        fl["tx_wait"] = True
        payload = (pl + "|" + "|".join(entries)).encode()
        lv = max(1, min(3, min(h["lvl"] for h in fl["holders"])))     # every holder must hear it
        return [(T_FILL, lv, 0, fl["seq"], 0, payload)]

    # ---------------------------------------------------------- network notes, pickup, missing link
    def notes_text(self, now):
        """What we tell the net, riding along with our Call Outs (never sent on its own, except
        an offer to carry): traffic we hold (TW), deliveries (D2D), offers to carry (CC)."""
        tw = sorted({i["hdr"].get("dst") for i in self.failed + self.fwdbox if i["hdr"].get("dst")})[:6]
        d2d = sorted(self.d2d_out, key=lambda k: -self.d2d_out[k])[:6]
        cc = [d for d, t in self.cc_out.items() if now - t < CC_HOLD_S][:3]
        parts = []
        if tw:
            parts.append("TW:" + ",".join(tw))
        if d2d:
            parts.append("D2D:" + ",".join(k.replace(">", "-") for k in d2d))
        if cc:
            parts.append("CC:" + ",".join(cc))
        return " ".join(parts)

    def _send_notes(self, now, text=None):
        text = self.notes_text(now) if text is None else text
        if not text:
            return
        if self.js8_ok():
            self.js8_send(self.js8_net("HC20 %s" % text), now)
        else:
            self.ctrlq.append((T_NOTE, 1, ("%s|%s" % (self.mycall, text)).encode()[:98]))

    def _on_notes(self, frm, notes, snr, now):
        frm = valid_call(frm)
        if not frm or frm == self.mycall:
            return
        changed = False
        # D2D: a message we hold was delivered by someone else -> archive our copy
        for q, d in notes["d2d"]:
            for it in self._all_items():
                if it["oid"] == q and it["hdr"].get("dst") == d:
                    self._archive(it, "D2D %s (heard from %s)" % (d, frm))
                    for its in self.waiting.values():
                        if it in its:
                            its.remove(it)
                    if self.auto_batch and it in self.auto_batch:
                        it["done"] = True
                    self.emit("log", text="%s reports %s delivered to %s: archived" % (frm, q, d))
                    changed = True
        # TW: someone holds traffic
        for d in notes["tw"]:
            if d == self.mycall:
                self.pickups[frm] = now
                self.emit("log", text="%s is holding traffic for us" % frm)
                if self.network_on:
                    self.cmd_pickup(frm, now)
                elif now - self._pickup_asked.get(frm, -1e9) >= PICKUP_GAP_S:
                    self._ask_op("pickup:" + frm, "%s is holding traffic for you. Ask %s to send it now?"
                                 % (frm, frm), lambda n, h=frm: self.cmd_pickup(h, n), title="Get your traffic?")
                changed = True
            else:
                self.holders.setdefault(d, {})[frm] = now
                self._maybe_offer(frm, d, snr, now)
        # CC: someone can carry for d -> hand over what we hold for d
        for d in notes["cc"]:
            self._cancel_offer(d)
            own = [i for i in self.failed if i["hdr"].get("dst") == d and not i.get("resume")]
            fb = [i for i in self.fwdbox if i["hdr"].get("dst") == d and not i.get("resume")]
            if self.network_on:
                self._handover(own + fb, frm, d, now)
                changed = changed or bool(own or fb)
            elif own or fb:
                # 1.9.9 Network OFF: nothing goes out by itself - ask
                for it in own + fb:
                    it["why"] = "%s can carry it - click Forward" % frm
                    it["carrier"] = frm
                self._ask_op("cc:" + d, "%s can carry traffic for %s. Send the %d message(s) you hold for "
                                        "%s to %s now?" % (frm, d, len(own + fb), d, frm),
                             lambda n, its=own + fb, c=frm, dd=d: self._handover(
                                 [i for i in its if i in self.failed or i in self.fwdbox], c, dd, n))
                changed = True
        if changed:
            self._outbox_changed()

    def _handover(self, items, carrier, d, now):
        """Send held traffic for d to carrier (or straight to d if carrier is d)."""
        for it in items:
            for lst in (self.failed, self.fwdbox):
                if it in lst:
                    lst.remove(it)
            it["tries"], it["not_before"] = 0, now + random.uniform(0.5, 3.5)
            self._enqueue_fwd(it, [carrier] if carrier != d else [])
            self.emit("log", text="%s can carry for %s: handing over %s" % (carrier, d, it["oid"]))
        if items:
            self._outbox_changed()

    def _maybe_offer(self, holder, d, snr, now):
        """We hear that holder has traffic for d. If our Network is ON and we have a measured
        path to d (the missing link), offer once - the best-placed station first."""
        if not self.network_on or snr < REACH_SNR or now - self.cc_out.get(d, -1e9) < CC_HOLD_S:
            return
        mp = self.my_path(d, now)
        if not mp:
            return
        t_mine = path_time([snr] + mp[1])
        delay = 0.5 + min(3.0, t_mine / 60.0) + random.uniform(0, 0.4)
        self.cc_out[d] = now
        self.timed.append([now + delay, (T_NOTE, 1, ("%s|CC:%s" % (self.mycall, d)).encode()), None,
                           ("cc", d)])
        self.emit("log", text="%s holds traffic for %s and we can reach it: offering to carry" % (holder, d))

    def _cancel_offer(self, d):
        n = len(self.timed)
        self.timed = [tm for tm in self.timed if not (tm[3] and tm[3][0] == "cc" and tm[3][1] == d)]
        if len(self.timed) != n:
            self.emit("log", text="Another station offered to carry for %s first; staying quiet" % d)

    def cmd_pickup(self, holder, now=None):
        """Ask holder to send us the traffic it holds for us (one short request)."""
        now = self.now_feed if now is None else now
        holder = valid_call(holder)
        if not holder or now - self._pickup_asked.get(holder, -1e9) < PICKUP_GAP_S:
            return
        self._pickup_asked[holder] = now
        if self.js8_ok():
            self.js8_send("%s HC51" % holder, now)
        else:
            self.ctrlq.append((T_PICKUP, 1, ("%s|%s" % (self.mycall, holder)).encode()))
        self.emit("log", text="Asked %s for the traffic it holds for us" % holder)

    def _on_pickup(self, req, now):
        """req asks for the traffic we hold for it: our own messages always; relayed ones if
        Network is ON (otherwise they wait in the Forward box, marked)."""
        req = valid_call(req)
        if not self.allowed(req):
            self.emit("log", text="%s asked for its traffic, but isn't on your white list" % req)
            return
        self._deliver_held(req, now, why="%s asked for its traffic" % req)

    def _deliver_held(self, dst, now, why):
        """Traffic we hold for dst goes to it directly, now (it just asked, or we just heard its Call
        Out). Network ON: right away (within 4 s). Network OFF: the operator is asked first - nothing
        goes out by itself."""
        own = [i for i in self.failed if i["hdr"].get("dst") == dst]
        fb = [i for i in self.fwdbox if i["hdr"].get("dst") == dst]
        if not own and not fb:
            return

        def go(n, items=own + fb):
            items = [i for i in items if i in self.failed or i in self.fwdbox]
            for it in items:
                for lst in (self.failed, self.fwdbox):
                    if it in lst:
                        lst.remove(it)
                it["tries"], it["not_before"] = 0, n + random.uniform(0.3, 3.0)
                it.pop("carrier", None)
                self._enqueue_fwd(it, [])
            if items:
                self.emit("log", text="%s: sending %d held message(s) to it now" % (why, len(items)))
                self._outbox_changed()
        if self.network_on:
            go(now)
            return
        for it in fb:
            it["why"] = "%s - click Forward" % why
        self._ask_op("held:" + dst, "%s. Send the %d message(s) you hold for %s now?%s" % (
            why, len(own) + len(fb), dst, "" if not fb else " (%d of them relayed for others)" % len(fb)),
            go, title="Send now?")
        self._outbox_changed()

    # ---------------------------------------------------------- 1.9.9: Call Out delivery
    def _heard_callout(self, call, snr, now):
        """We heard call's Call Out: traffic we hold for it goes now (within 4 s), straight to it."""
        call = valid_call(call or "")
        if not call or call == self.mycall:
            return
        held = [i for i in self.failed + self.fwdbox if i["hdr"].get("dst") == call]
        if snr < REACH_SNR:
            if held:
                self.emit("log", text="%s Call Out at %+.0f dB - too weak for data; still holding its traffic"
                          % (call, snr))
            return
        # our own queued messages for it: don't wait out a retry pause
        for it in self.fwdq:
            if (it["hdr"].get("dst") == call or it.get("next") == call) and it["not_before"] > now + 4:
                it["not_before"] = now + random.uniform(0.3, 3.0)
        items = self.waiting.pop(call, [])
        if items:                              # we were searching for it: it's right here
            self.find_pending.pop(call, None)
            for it in items:
                it["not_before"] = now + random.uniform(0.3, 3.0)
                self._enqueue_fwd(it, [])
            self._outbox_changed()
        if held:
            self._deliver_held(call, now, why="%s is on the air (Call Out)" % call)

    # ---------------------------------------------------------- 1.9.9: questions for the operator
    def _ask_op(self, key, text, action, title="Send now?", auto_s=None, expires=None, on_no=None):
        """A non-blocking Yes / No pop-up. Network OFF: nothing goes out unless the operator says
        Yes. auto_s: Network ON only - Yes by itself after that many seconds. expires: the question
        closes by itself at that time (e.g. our check-in moment has passed)."""
        now = self.now_feed
        if key in self.asks:
            return
        self.asks[key] = dict(text=text, action=action, on_no=on_no, t=now,
                              auto_at=(now + auto_s) if auto_s else None, expires=expires)
        self.emit("ask_send", key=key, title=title, text=text, auto_s=auto_s,
                  expires_s=(expires - now) if expires else None)

    def cmd_answer(self, key, yes, now=None):
        now = self.now_feed if now is None else now
        a = self.asks.pop(key, None)
        if a is None:
            return
        self.emit("ask_done", key=key)
        try:
            if yes:
                a["action"](now)
            elif a.get("on_no"):
                a["on_no"](now)
        except Exception as e:
            self.emit("log", text="Could not do that: %s" % e)

    def _asks_tick(self, now):
        for k, a in list(self.asks.items()):
            if a.get("auto_at") is not None and now >= a["auto_at"]:
                self.emit("log", text="No answer in %.0f s - going ahead (Network is ON)" % (now - a["t"]))
                self.cmd_answer(k, True, now)
            elif a.get("expires") is not None and now >= a["expires"]:
                self.asks.pop(k, None)
                self.emit("ask_done", key=k)

    def _checkin_yes(self, now):
        o, self.checkin_offer = self.checkin_offer, None
        if not o or now > o["at"] - 0.3:
            self.emit("log", text="Too late to check in to that roll call")
            return
        self.checkin_at, self.checkin_chan, self.checkin_afc = o["at"], o["chan"], o["afc"]
        self.checkin_ncs = o["ncs"]
        self.emit("log", text="Checking in to %s's roll call in %.0f s" % (o["ncs"], o["at"] - now))

    # ---------------------------------------------------------- 1.9.9: limits
    def lim(self, k):
        return cfg_float(self.cfg, k, LIM_DEFAULTS[k])

    def _measured_snr(self, hop, now):
        """SNR of the hop for the minimum-SNR limit: the weaker of the fresh measurements we have
        (how we hear it, how it hears us), with no allowance taken off. None = never measured."""
        ms = [m[0] for m in (self.links.get((hop, self.mycall)), self.links.get((self.mycall, hop)))
              if m is not None and now - m[1] <= HEARD_FRESH]
        return min(ms) if ms else None

    def lim_bytes(self):
        kb = self.lim("lim_size_kb")
        return int(kb * 1024) if kb > 0 else 10 ** 9

    @staticmethod
    def _inner_is_file(inner):
        if inner[:1] == b"F":
            return True
        if inner[:1] == b"M":
            try:
                return bool(json.loads(inner[1:].split(b"\n", 1)[0]).get("files"))
            except Exception:
                return len(inner) > FILE_MIN_BYTES
        return len(inner) > FILE_MIN_BYTES

    def _item_is_file(self, it):
        return self._inner_is_file(it.get("inner", b""))

    def duty(self, now, at=None):
        """Percent of the 10 minutes before 'at' (default now) spent transmitting."""
        at = now if at is None else at
        lo = at - DUTY_WINDOW_S
        on = sum(max(0.0, min(e, at) - max(s, lo)) for s, e in self.tx_log if e > lo)
        if self._tx_start is not None:
            on += max(0.0, min(now, at) - max(self._tx_start, lo))
        return 100.0 * on / DUTY_WINDOW_S

    def duty_wait(self, now):
        lim = self.lim("lim_duty")
        if lim <= 0 or self.duty(now) < lim:
            return 0.0
        a, b = now, now + DUTY_WINDOW_S          # no more key-ups: the share only goes down
        for _ in range(24):
            m = (a + b) / 2
            if self.duty(now, m) < lim:
                b = m
            else:
                a = m
        return b - now

    def limit_wait_s(self, now):
        cool = self.lim("lim_cool_min") * 60
        w = max(0.0, cool - (now - self.last_file_tx)) if cool > 0 else 0.0
        return max(w, self.duty_wait(now))

    def limit_block(self, now):
        """Why new file sending must wait right now ('' = it may go)."""
        if self.lim_override:
            return ""
        cool = self.lim("lim_cool_min") * 60
        if cool > 0 and now - self.last_file_tx < cool:
            return "cooling down between file transfers (%s left)" % _mmss(cool - (now - self.last_file_tx))
        dl = self.lim("lim_duty")
        if dl > 0 and self.duty(now) >= dl:
            return "TX duty limit: %.0f%% of the last 10 min on the air (limit %.0f%%, %s left)" % (
                self.duty(now), dl, _mmss(self.duty_wait(now)))
        return ""

    def cmd_limit_override(self, now=None):
        """'Send now anyway': the next file delivery skips the cooldown and duty limit (once)."""
        now = self.now_feed if now is None else now
        self.lim_override = True
        for it in self.fwdq:
            if self._item_is_file(it):
                it["not_before"] = min(it["not_before"], now)
        for it in [i for i in self.failed + self.fwdbox if i.get("resume") and not i.get("resume_declined")]:
            self.asks.pop("resume:" + it["oid"], None)
            self._resume_go(it, now)
        self.emit("log", text="Sending now (cooldown / duty limit skipped once by the operator)")
        self._outbox_changed()

    def _file_waiting(self, now):
        n = sum(1 for i in self.fwdq if self._item_is_file(i))
        n += sum(1 for i in self.failed + self.fwdbox if i.get("resume") and not i.get("resume_declined"))
        return n

    def _limits_tick(self, now):
        """Tell the window how long file traffic waits (countdown on the Forward button); ask about
        cut-off files once the cooldown is over."""
        n = self._file_waiting(now)
        why = self.limit_block(now) if n else ""
        secs = self.limit_wait_s(now) if why else 0.0
        st = (n if why else 0, why.split(" (")[0])
        if st != self._limit_state or (why and now - getattr(self, "_lim_emit", -1e9) > 30):
            self._limit_state = st
            self._lim_emit = now
            first = next((i["desc"] for i in self.fwdq if self._item_is_file(i)), "")
            self.emit("limit_wait", n=st[0], secs=secs, why=why, what=first)
            self._outbox_changed()
        self._resume_tick(now)

    # ---------------------------------------------------------- 1.9.9: HAVE? before files go out
    def have_contents(self, sha):
        """2.0.8: do we already have a file with exactly these contents, whatever its name? Returns its name
        ("" = received this session), or None. Looks in the Received files folder, so it still knows after a
        restart, and a file you deleted there can be sent to you again."""
        d = str(self.cfg.get("rx_dir") or "")
        cache = self._rx_sha = getattr(self, "_rx_sha", {})
        try:
            if d and os.path.isdir(d):
                seen = set()
                for e in os.scandir(d):
                    if not e.is_file():
                        continue
                    st = e.stat()
                    if st.st_size > HAVE_SCAN_MAX:
                        continue
                    k = (e.name, st.st_size, st.st_mtime)
                    seen.add(k)
                    if k not in cache:
                        with open(e.path, "rb") as f:
                            cache[k] = self._sha8(f.read())
                for k in [k for k in cache if k not in seen]:
                    del cache[k]
                for k, v in cache.items():
                    if v == sha:
                        return k[0]
        except OSError:
            pass
        return "" if sha in getattr(self, "rx_fsha", set()) else None

    @staticmethod
    def _file_parts(inner):
        """[(name, contents)] of the files in a message body (M or F), [] if none."""
        try:
            if inner[:1] == b"F":
                nl = inner[1]
                return [(inner[2:2 + nl].decode("utf-8", "replace"), inner[2 + nl:])]
            if inner[:1] == b"M":
                hj, rest = inner[1:].split(b"\n", 1)
                out, p = [], 0
                for f in json.loads(hj).get("files", []):
                    out.append((f["name"], rest[p:p + f["size"]]))
                    p += f["size"]
                return out
        except Exception:
            pass
        return []

    def _have_tok(self, it):
        """One item of the HAVE? question: QID:sha8, and to its destination also the sha8 of each file's
        contents (QID:sha8:c1+c2), so files it already has under another name can stay behind."""
        t = "%s:%s" % (it["oid"], self._sha8(self._routed_body(it)))
        if it["hdr"].get("dst") == self.peer:
            fs = self._file_parts(it.get("inner", b""))[:8]
            if fs:
                t += ":" + "+".join(self._sha8(d) for _, d in fs)
        return t

    def _without_files(self, it, have):
        """The routed body of a message with the files the destination already has left out. have = their
        positions. The message, its text and its other files still go."""
        inner = it["inner"]
        hj, rest = inner[1:].split(b"\n", 1)
        meta, keep, p = json.loads(hj), [], 0
        for i, f in enumerate(meta.get("files", [])):
            d = rest[p:p + f["size"]]
            p += f["size"]
            if i in have:
                f["have"], f["size"] = self._sha8(d), 0
            else:
                keep.append(d)
        slim = b"M" + json.dumps(meta, separators=(",", ":")).encode() + b"\n" + b"".join(keep)
        return self._routed_body(dict(it, inner=slim))

    def _have_status(self, oid, sha):
        if oid.startswith("F-"):                    # 2.0.1: a file sent over a live link (by its contents)
            return "HV" if self.have_contents(sha) is not None else "NE"
        if any(a.get("oid") == oid and str(a.get("status", "")).startswith("D2D") for a in self.archive):
            return "DL"
        if oid in self.rx_qids or any(i["oid"] == oid for i in self._all_items()):
            return "HV"
        pt = self.rx_partial.get("%s|%s" % (oid, sha))
        if pt:
            r = _ranges_of(pt["cov"])
            if r:
                return "P" + r
        return "NE"

    def _on_have_q(self, text, src):
        toks = text.split()[1:]
        out = []
        self.rx_expect = deque()
        for t in toks[:20]:
            oid, _, sha = t.partition(":")
            sha, _, cont = sha.partition(":")
            st = self._have_status(oid, sha)
            if st == "NE" and cont:                       # 2.0.8: some of its files are here already
                have = [i for i, c in enumerate(cont.split("+")) if self.have_contents(c) is not None]
                if have:
                    st = "F" + "+".join(str(i) for i in have)
            out.append("%s %s" % (oid, st))
            if st[0] == "F":
                self.rx_expect.append("")                 # comes without those files: nothing to resume
            elif (st == "NE" or st.startswith("P")) and not oid.startswith("F-"):
                self.rx_expect.append("%s|%s" % (oid, sha))   # they come next, in this order
        if out:
            self._queue_msg(b"h" + " ".join(out).encode())
            self.emit("log", text="%s asked HAVE?: answered %s" % (src, " ".join(out)[:120]))

    def _queue_item(self, it, have=None):
        """Queue a file after the HAVE? answer: the other station knows the order (no extra frame)."""
        if it.get("_direct") is not None:
            self._queue_msg(it["_direct"])
            return
        if have:
            it["_have"] = have
        self._queue_msg(self._routed_body(it), it)

    def _queue_slim(self, it, have, src):
        """2.0.8: send a message without the files its destination already has."""
        fs = self._file_parts(it["inner"])
        have = {i for i in have if i < len(fs)}
        if not have:
            self._queue_item(it)
            return
        names = ", ".join(fs[i][0] for i in sorted(have))
        self.emit("log", text="%s already has %s - not sending %s again" % (src, names, "it" if len(have) == 1 else "them"))
        if it["inner"][:1] == b"F":                       # a file on its own: nothing else to deliver
            body = b"M" + json.dumps(dict(subj="", text="", files=[dict(name=fs[0][0], size=0, have=self._sha8(fs[0][1]))]),
                                     separators=(",", ":")).encode() + b"\n"
            self._queue_msg(self._routed_body(dict(it, inner=body)), it)
            return
        self._queue_msg(self._without_files(it, have), it)

    def _on_havea(self, sha):
        """2.0.2: the peer already has a file we're sending it directly: stop sending it."""
        hit = [h for h in self.have_direct if h[0] == sha]
        if not hit:
            return
        _, msg, desc, size, _sent = hit[0]
        self.have_direct = [h for h in self.have_direct if h[0] != sha]
        if self.cur is not None and self.cur["data"] is msg:
            self.cur = None
            self.unacked = False
            self.outstanding = {}
        self.msgq = deque(m for m in self.msgq if m[0] is not msg)
        saved = size * 8.0 / est_bps(self.link_snr if self.link_snr is not None else 0)
        self.emit("have_skip", items=[dict(oid="F-" + sha, desc=desc, size=size, why="%s already has it" % self.peer)],
                  saved_s=saved, peer=self.peer)
        self.emit("log", text="Stopped sending %s: %s already has it" % (desc, self.peer))
        self.emit("status", **self.status())

    def _on_have_a(self, text, src):
        hw, self.have_wait = self.have_wait, None
        if hw is None:
            return
        toks = text.split()
        ans = {toks[i]: toks[i + 1] for i in range(0, len(toks) - 1, 2)}
        skipped, saved = [], 0.0
        for it in hw["items"]:
            a = ans.get(it["oid"], "NE")
            if a in ("HV", "DL"):
                it["done"] = True
                what = "already has it" if a == "HV" else "says it was already delivered"
                if it.get("_direct") is None:
                    self._archive(it, "not sent: %s %s" % (src, what))
                secs = len(it.get("inner", b"")) * 8.0 / est_bps(self.link_snr if self.link_snr is not None else 0)
                saved += secs
                skipped.append(dict(oid=it["oid"], desc=it["desc"], size=len(it.get("inner", b"")),
                                    why="%s %s" % (src, what)))
            elif re.fullmatch(r"F\d+(\+\d+)*", a) and it.get("_direct") is None:
                self._queue_slim(it, {int(x) for x in a[1:].split("+")}, src)
            elif a.startswith("P"):
                have = _parse_byte_ranges(a[1:])
                self.emit("log", text="%s already has part of %s - sending only the rest" % (src, it["oid"]))
                self._queue_item(it, have)
            else:
                self._queue_item(it)
        if skipped:
            self.emit("have_skip", items=skipped, saved_s=saved, peer=src)
            self.emit("log", text="Not sent (already there): %s - saved about %.0f min"
                      % (", ".join(s["oid"] for s in skipped), saved / 60))
            self._outbox_changed()

    def _have_tick(self, now):
        hw = self.have_wait
        if hw is not None and now > hw["until"] and self.state == "connected":
            self.have_wait = None
            self.emit("log", text="No answer to HAVE? (older HF Courier?) - sending everything")
            for it in hw["items"]:
                self._queue_item(it)

    # ---------------------------------------------------------- 1.9.9: resume cut-off files
    def _keep_rx_partials(self):
        """An incoming message cut off part way: keep what arrived, so the sender can resume."""
        for mid, m in list(getattr(self, "rx_msgs", {}).items()):
            k = m.get("key")
            if k and m["cov"].count(1):
                self.rx_partial[k] = dict(buf=bytes(m["buf"]), cov=bytes(m["cov"]), total=m["total"],
                                          t=self.wall())
                self.emit("log", text="Kept %d bytes of a cut-off message (%s) to resume later"
                          % (m["cov"].count(1), k.split("|")[0]))

    def _hold_resume(self, item, now):
        pct = int(round(100 * item.get("sent_frac", 0)))
        item.pop("cut", None)
        item["resume"] = True
        item["resume_declined"] = False
        item["why"] = "cut off at %d%% - resumes after the cooldown" % pct
        lst = self.failed if item["hdr"].get("src") in (None, self.mycall) else self.fwdbox
        if item not in lst:
            lst.append(item)
        self.emit("log", text="%s cut off at %d%%: it resumes from there (after the cooldown)" % (item["oid"], pct))

    def _resume_go(self, it, now):
        if it not in self.failed and it not in self.fwdbox:
            return
        for lst in (self.failed, self.fwdbox):
            if it in lst:
                lst.remove(it)
        for k in ("resume", "resume_declined", "why", "carrier"):
            it.pop(k, None)
        it["tries"], it["not_before"] = 0, now
        if not it.get("next"):
            it["next"] = it["hdr"]["dst"]
        self.fwdq.append(it)
        self.emit("log", text="Resuming %s to %s" % (it["oid"], it["next"]))
        self._outbox_changed()

    def _resume_tick(self, now):
        if self.limit_block(now):
            return
        for it in list(self.failed + self.fwdbox):
            if not it.get("resume") or it.get("resume_declined") or ("resume:" + it["oid"]) in self.asks:
                continue
            pct = int(round(100 * it.get("sent_frac", 0)))
            to = it.get("next") or it["hdr"].get("dst")

            def no(n, i=it):
                i["resume_declined"] = True
                i["why"] = "cut off at %d%% - Retry (Outbox) or Forward to resume" % int(round(100 * i.get("sent_frac", 0)))
                self._outbox_changed()
            self._ask_op("resume:" + it["oid"], "Resume sending %s to %s? %d%% already sent.%s" % (
                it["oid"], to, pct, " (It continues by itself in %.0f s if you don't answer.)" % RESUME_AUTO_S
                if self.network_on else ""), lambda n, i=it: self._resume_go(i, n), title="Resume?",
                auto_s=RESUME_AUTO_S if self.network_on else None, on_no=no)

    def _cut_off(self, now, why=None):
        """The current file has been on the air longer than the max time per file: stop, keep what
        got through, disconnect. It resumes later (after the cooldown) from where it stopped."""
        c = self.cur
        it = c.get("item")
        frac = c["done"].count(1) / max(1, len(c["data"]))
        lim = self.lim("lim_time_min")
        if it is not None:
            it["cut"] = True
            it["sent_frac"] = frac
            if why:
                self.emit("log", text="%s: %s - pausing at %d%%; it resumes later from where it stopped"
                          % (it["oid"], why, round(frac * 100)))
            else:
                self.emit("log", text="%s: %.0f min limit per file reached at %d%% - stopping; it resumes later"
                          % (it["oid"], lim, round(frac * 100)))
        else:
            self.emit("log", text="File stopped at %d%%: over the %.0f min limit per file (Settings > Limits)"
                      % (round(frac * 100), lim))
        self.last_file_tx = now
        self.cur = None
        self.unacked = False
        self.outstanding = {}
        self.msgq = deque(m for m in self.msgq if m[1] is None or not self._item_is_file(m[1]))
        self.want_disc = True

    def cmd_forward(self, oids, now=None):
        """Operator clicked Forward (Forward box): send these on now."""
        now = self.now_feed if now is None else now
        for it in [i for i in self.fwdbox if i["oid"] in oids or oids == "all"]:
            self.fwdbox.remove(it)
            it["tries"], it["not_before"] = 0, now
            d = it["hdr"]["dst"]
            route = [it["carrier"]] if it.get("carrier") else self._route_to(d, now)
            if route is None:
                self.waiting.setdefault(d, []).append(it)
                if d not in self.find_pending:
                    self.cmd_find(d, now)
            else:
                self._enqueue_fwd(it, route)
            self.emit("log", text="Forwarding %s to %s" % (it["oid"], d))
        self._outbox_changed()

    def cmd_archive(self, oids, now=None):
        for it in [i for i in self.fwdbox + self.failed if i["oid"] in oids]:
            self._archive(it, "archived by operator")
        self._outbox_changed()

    # ---------------------------------------------------------- white list
    def allowed(self, call):
        """Who may use our station (connect, send through us, Get file, pickup). Roll calls,
        HFC?, Call Outs and Find answers stay open to everyone. 2.0.4: a checkbox (wl_on), off by default;
        importing a roster never turns it on."""
        if not self.cfg.get("wl_on", False) or emergency_active(self.cfg):
            return True
        group = self.cfg.get("group") or []
        call = valid_call(call or "")
        base = lambda c: c.split("/")[0] if "/" in c and len(c.split("/")[0]) >= 3 else c
        ok = {base(valid_call(d.get("call", "")) or "") for d in group}
        ok |= {base(valid_call(x) or "") for x in str(self.cfg.get("wl_extra", "")).replace(",", " ").split()}
        return bool(call) and base(call) in ok

    def _parse_calls(self, p):
        try:
            s = p.decode("utf-8", "replace")
            a, b = s.split(">", 1)
            return a.strip().upper(), b.strip().upper()
        except Exception:
            return None, None

    def _want_payload(self, h):
        """Data frames of other stations' connections are not ours: don't decode them."""
        if h.type == T_DATA:
            return self.state in ("connected", "disconnecting", "connecting") and h.sid == self.sid
        if h.type == T_FDATA:
            return self.fill is not None and h.sid == self.fill.get("sid")
        return True

    def _note_link(self, f, ch, now):
        """A frame of someone else's link or file transfer."""
        a = b = None
        if f.type in (T_CONREQ, T_CONACK, T_DISC, T_DISCACK) and f.payload is not None:
            a, b = self._parse_calls(f.payload)
            b = valid_call((b or "").split("|")[0])
            if b == self.mycall or a == self.mycall:
                return                                # it's for us
            if a and b:
                self.link_who[ch] = (a, b, now)
        self.ch_link_seen[ch] = now
        if f.type == T_DISC:                          # ending: only its answer is still to come
            self.ch_link_seen[ch] = now - LINK_HOLD_S + 6.0
        elif f.type == T_DISCACK:
            self.ch_link_seen[ch] = -1e9
            self.link_who.pop(ch, None)

    def _on_frame(self, f, now):
        if f.type in SESSION_TYPES or f.type in (T_FILL, T_FDATA):
            ch = getattr(f, "ch", 2)
            if self.state == "idle" or f.sid != self.sid or ch != self.sess_ch:
                self._note_link(f, ch, now)           # someone else's link is on this channel
        mine = self.state != "idle" and f.sid == self.sid and f.type in SESSION_TYPES
        who = dict(peer=self.peer if mine else None, ch=getattr(f, "ch", 2))
        if getattr(f, "skipped", False):
            self.emit("heard", type=TNAMES[f.type], lvl=f.lvl, snr=f.snr, foff=f.foff, ok=True, sid=f.sid, **who)
            return
        ok = f.payload is not None
        self.emit("heard", type=TNAMES[f.type], lvl=f.lvl, snr=f.snr, foff=f.foff, ok=ok, sid=f.sid, **who)
        t = f.type
        if t == T_NOTE and ok:
            frm, _, txt = f.payload.decode("utf-8", "replace").partition("|")
            self._hear(frm, f.snr, now, ch=getattr(f, "ch", None))
            self._on_notes(frm, parse_notes(txt.split()), f.snr, now)
            return
        if t == T_PICKUP and ok:
            req, _, holder = f.payload.decode("utf-8", "replace").partition("|")
            self._hear(req, f.snr, now, ch=getattr(f, "ch", None))
            if valid_call(holder) == self.mycall:
                self._on_pickup(req, now)
            return
        if t in (T_FREQ, T_FHAVE, T_FILL, T_FDATA, T_FNEXT):
            if ok or (t == T_FDATA and f.chunks):
                self._on_fill_frame(f, now)
            return
        if t == T_FIND and ok:
            self._on_find(f, now)
            return
        if t == T_FOUND and ok:
            self._on_found(f, now)
            return
        if ok and t in (T_ROLLCALL, T_ID, T_UNPROTO, T_CONREQ, T_CONACK, T_DISC, T_DISCACK, T_ROLLACK):
            try:
                self._hear(re_call(f.payload), f.snr, now, ch=getattr(f, "ch", None))
            except Exception:
                pass
        if t == T_ID and ok:
            call = f.payload.decode("utf-8", "replace").partition("|")[0]
            self.emit("station", call=call, snr=f.snr, text="ID")
            if (self._unconf is not None and valid_call(call) == self.peer and self.state == "connected"
                    and now - self._unconf["t"] > 3.0):
                self._half_open("%s sent its ID instead of using our link" % self.peer, now)
            return
        if t == T_ROLLCALL and ok:
            self._on_rollcall(f, now)
            return
        if t == T_CHECKIN and ok:
            s = f.payload.decode("utf-8", "replace")
            call, _, text = s.partition("|")
            call = valid_call(call)
            if not call:
                return
            logged = self.rc_active
            if logged:
                self.rc_heard[call] = (text, f.snr)
                self.learn(call)
            self.emit("checkin", call=call, text=text, snr=f.snr, logged=logged)
            return
        if t == T_ROLLACK and ok:
            self._on_rollack(f, now)
            return
        if t == T_UNPROTO and ok:
            s = f.payload.decode("utf-8", "replace")
            hdr, _, text = s.partition("|")
            src, _, dst = hdr.partition(">")
            self.learn(src)
            w = new_cmds(text.upper().split())
            if w and w[0] == "HC40" and dst.upper() == self.mycall and len(w) > 1:
                self.emit("meet_request", call=src, freq=w[1], via="HF Courier")
                return
            if w and w[0] == "HC41" and dst.upper() == self.mycall:
                self.emit("meet_ok", call=src)
                self.emit("log", text="%s: OK, going to the HF Courier frequency" % src)
                return
            self.emit("unproto", src=src, dst=dst, text=text, snr=f.snr,
                      tome=dst.upper() in (self.mycall, "ALL"))
            return
        if t == T_CONREQ and ok:
            src, dst = self._parse_calls(f.payload)
            if dst != self.mycall:
                self.emit("log", text="%s is calling %s" % (src, dst))
                return
            if not self.allowed(src):
                if now - self._wl_logged.get(src, -1e9) > 60:
                    self._wl_logged[src] = now
                    self.emit("log", text="Ignored a connect from %s: not on your white list "
                                          "(Settings > Network > White list)" % src)
                return
            self.call_rounds.pop(src, None)       # 2.0.6: it can hear us well enough to call
            if src == self.peer and self.state != "idle" and f.sid != self.sid:
                if self.state == "connecting":
                    # 2.0.6: we're calling each other at the same moment. One gives way: the station
                    # whose callsign sorts later answers the other's call; its own traffic goes right after.
                    if self.mycall > src:
                        batch, self.auto_batch = self.auto_batch, None
                        for it in batch or []:
                            it["not_before"] = now + 5.0
                            self.fwdq.append(it)
                        self.emit("log", text="%s is calling us while we call it - answering its call "
                                              "(our traffic for %s goes right after)" % (src, src))
                        self._reset_session()
                        self.state = "idle"
                    else:
                        if now - getattr(self, "_both_said", -1e9) > 60:
                            self._both_said = now
                            self.emit("log", text="%s is calling us while we call it - we keep calling, "
                                                  "it answers ours" % src)
                        return
                else:
                    # it started a new call, so it lost (or never had) our old link: start over
                    self.emit("log", text="%s is calling again with a new link%s - starting over" % (
                        src, ": it never heard our answer" if self._unconf is not None else ""))
                    if self._unconf is not None:
                        self.oneway[src] = now
                    self._link_down("%s started a new link" % src)
            if self.state != "idle" and src != self.peer:
                # 2.0.1: tell a station that can't hear our link that we're busy (once a minute),
                # at our next turn (on our link's channel: a calling station listens to all channels)
                told = getattr(self, "_busy_told", {})
                self._busy_told = told
                if now - told.get(src, -1e9) > 60:
                    told[src] = now
                    self.pending_ctrl.append((T_BUSY, ("%s>%s|%s" % (self.mycall, src, self.peer or "")).encode()))
                    self.emit("log", text="%s is calling us during the link with %s - telling it we're busy" % (src, self.peer))
                return
            if self.state == "idle" or (self.state == "connected" and self.peer == src and self.sid == f.sid):
                rp = byte_snr(getattr(f, "aux", 0))   # 2.0.6: how the caller hears us (if it says)
                if self.state == "idle":
                    self._reset_session()
                    self.peer, self.sid = src, f.sid
                    self.sess_ch = getattr(f, "ch", 2)
                    self.tx_level = max(1, min(level_for_snr(rp if rp is not None else f.snr), HDR_SNR_CAP,
                                               self.max_level()))
                    self.learn(src)
                    self.last_id = now
                    self._set_state("connected")
                    self.emit("connected", peer=src)
                    self._unconf = dict(t=now, repeats=0)
                elif self._unconf is not None:
                    self._unconf["repeats"] += 1
                    self._unconf["t"] = now
                    self.emit("log", text="%s called again: it didn't hear our answer (we hear it at %+.1f dB)"
                              % (src, f.snr))
                if rp is not None:
                    self.peer_report = (rp, now)
                    self.links[(self.mycall, src)] = (rp, now)
                self._peer_last = now
                self.link_snr = f.snr
                self.pending_ctrl = [(T_CONACK, ("%s>%s%s" % (self.mycall, src, VER_TAG)).encode())]
                self.reply_at = now + self.REPLY_DELAY
            return
        if t == T_BUSY and ok:
            hdr, _, other = f.payload.decode("utf-8", "replace").partition("|")
            src, _, dst = hdr.partition(">")
            src, dst, other = valid_call(src), valid_call(dst), valid_call(other)
            if src and dst == self.mycall and self.state == "connecting" and self.peer == src:
                for it in self.auto_batch or []:
                    it["answered"] = True
                    it["busy"] = True
                self.emit("log", text="%s is busy%s - your traffic waits and goes later" % (
                    src, (" (in a link with %s)" % other) if other else ""))
                self.emit("busy_peer", call=src, other=other or "")
                self._link_down("%s is busy" % src)
            elif src:
                self.emit("log", text="%s is busy%s" % (src, (" with %s" % other) if other else ""))
            return
        # everything below belongs to a session
        if self.state not in ("connected", "connecting", "disconnecting") or f.sid != self.sid:
            return
        if t in SESSION_TYPES and getattr(f, "ch", 2) != self.sess_ch:
            return                          # our session is on another channel
        self.last_activity = now
        self.link_snr = f.snr
        self._peer_last = now
        self._hear(self.peer, f.snr, now, ch=getattr(f, "ch", None))
        rp = None
        if t == T_ACK:
            rp = bits6_snr((getattr(f, "bitmap", 0) >> ACK_REP_SHIFT) & 63)
        elif t in REPORT_TYPES:
            rp = byte_snr(getattr(f, "aux", 0))
        if rp is not None:
            self.peer_report = (rp, now)
            self.links[(self.mycall, self.peer)] = (rp, now)
        if t in (T_DATA, T_ACK, T_NAK, T_POLL, T_DISC, T_HAVE, T_HAVEA) and self._unconf is not None:
            self._unconf = None          # 2.0.6: the caller heard our answer: the link is real
        if t in (T_CONACK, T_ACK, T_DATA) and ok:
            # the peer decoded what we sent: the link works both ways right now
            if self.peer_report is None:     # an older version (no report): assume the same both ways
                self.links[(self.mycall, self.peer)] = (f.snr, now)
            self.oneway.pop(self.peer, None)
            self.dead.pop(tuple(sorted((self.mycall, self.peer))), None)
        self.await_until = None   # the peer took its turn
        if t in (T_CONACK, T_DISC) and ok:
            self._note_version(self.peer, ver_of_payload(f.payload))
        if t == T_CONACK and ok and self.state == "connecting":
            them = self.peer_report[0] if self.peer_report else f.snr      # 2.0.6: how it hears us
            self.tx_level = max(1, min(level_for_snr(them), HDR_SNR_CAP, self.max_level()))
            self._auto_answered = True
            self._set_state("connected")
            self.last_id = now
            self.retries = 0
            self.emit("connected", peer=self.peer)
            if self.auto_batch:
                self._auto_connected()
        elif t == T_DATA:
            bitmap = 0
            for j, (cok, c) in enumerate(f.chunks or []):
                if cok and self._rx_chunk(c):
                    bitmap |= 1 << j
            n = max(1, len(f.chunks or []))
            good = bin(bitmap).count("1")
            if LEVELS.get(f.lvl, {}).get("kind") == "o2" and f.o2snr is not None:
                rec = level_for_snr(f.o2snr)
            else:
                rec = min(level_for_snr(f.snr), HDR_SNR_CAP)
            if good < n:            # some chunks were lost: don't ask for more speed
                rec = min(rec, f.lvl if good >= 0.6 * n else max(1, f.lvl - 1))
            if bitmap:
                self.need_ack = (f.seq, rec, bitmap)
                self.need_nak = False
                for m in self.rx_msgs.values():          # 2.0.6: progress in the log
                    got = m["cov"].count(1) if m.get("cov") is not None else 0
                    if got:
                        tot = m.get("total")
                        self.emit("log", text="Receiving from %s: %s%s bytes so far, HF%d, %+.1f dB%s%s%s" % (
                            self.peer, "{:,}".format(got), (" of %s" % "{:,}".format(tot)) if tot else "",
                            f.lvl, f.snr,
                            (", it hears us at %+.1f dB" % self.peer_report[0]) if self.peer_report else "",
                            (", %d of %d pieces lost" % (n - good, n)) if good < n else "",
                            ", rebuilt from damaged copies" if getattr(f, "combined", False) else ""))
            else:
                self.need_nak = True
                self.need_ack = None
        elif t == T_ACK:
            self._polled = False
            if f.seq in self.outstanding and self.cur is not None:
                blocks = self.outstanding[f.seq]
                good = 0
                for j, (off, ln) in enumerate(blocks):
                    if f.bitmap >> j & 1:
                        self.cur["done"][off:off + ln] = b"\x01" * ln
                        good += 1
                self.outstanding = {}
                self.unacked = False
                self.retries = 0
                self._naks = 0
                if good and self.cur.get("file"):
                    self.last_file_tx = now        # 2.0.6: the cooldown counts only file data that got through
                rec = f.lvl if f.lvl in LEVELS else 1
                frac = good / max(1, len(blocks))
                if frac >= 1.0:
                    self.tx_level = min(rec, self.tx_level + 2)
                elif frac >= 0.6:
                    self.tx_level = min(rec, self.tx_level)
                else:
                    self.tx_level = min(rec, self.tx_level - 1)
                self.tx_level = max(1, min(self.tx_level, self.max_level()))
                sent = self.cur["done"].count(1)
                self.emit("tx_progress", sent=sent, total=len(self.cur["data"]))
                total = len(self.cur["data"])
                if total > 2 * CHUNK and sent < total:      # 2.0.6: progress in the log
                    c = self.cur
                    got = sent - c.get("sent0", 0)
                    el = now - c.get("t0", now)
                    left = (total - sent) * el / got if got > 0 and el > 0 else None
                    self.emit("log", text="Sending %s: %s of %s bytes (%d%%), HF%d%s%s%s" % (
                        c["item"]["desc"] if c.get("item") else "a message to %s" % self.peer,
                        "{:,}".format(sent), "{:,}".format(total), 100 * sent // total, self.tx_level,
                        (", it hears us at %+.1f dB" % self.peer_report[0]) if self.peer_report else "",
                        (", %d of %d pieces lost" % (len(blocks) - good, len(blocks))) if good < len(blocks) else "",
                        (", about %s left" % _mmss(left)) if left else ""))
                tw, ks = self.two_way(), self.lim("lim_snr")
                if (self.cur.get("file") and self.cur.get("item") is not None and sent < total and tw is not None
                        and tw < ks and not self.lim_override and not self.want_disc):
                    self._low_turns += 1
                    if self._low_turns >= LOW_SNR_TURNS:
                        self._cut_off(now, why="signal dropped to %+.1f dB (files need %+.1f dB to keep going)" % (tw, ks))
                        self.reply_at = now + self.REPLY_DELAY
                        self.emit("status", **self.status())
                        return
                else:
                    self._low_turns = 0
                if sent >= len(self.cur["data"]):
                    d = self._describe(self.cur["data"])
                    if d is not None:
                        self.emit("sent", msg=d)
                    if self.cur.get("item") is not None:
                        it = self.cur["item"]
                        it["done"] = True
                        self.emit("relay_sent", desc=it["desc"], hop=self.peer)
                        self._delivered_item(it, self.peer)
                        self._outbox_changed()
                    self.cur = None
        elif t == T_NAK:
            self.tx_level = max(1, self.tx_level - 1)
            if self.unacked and self.cur is not None:
                # 2.0.9: it answered, so the link is alive: this doesn't count toward giving up. The other
                # station keeps the damaged copy and adds the next one to it.
                self._naks += 1
                self.retries = 0
                self.emit("log", text="%s heard us, but the data was damaged%s - sending it again" % (
                    self.peer, (" (it hears us at %+.1f dB)" % self.peer_report[0]) if self.peer_report else ""))
                if self._naks >= NAK_MAX and not self.want_disc:
                    why = "the data was damaged %d times in a row" % self._naks
                    if self.cur.get("file") and self.cur.get("item") is not None:
                        self._cut_off(now, why=why)
                    else:
                        self.emit("log", text="%s - ending the link" % why.capitalize())
                        self.cur, self.unacked, self.outstanding = None, False, {}
                        self.msgq.clear()
                        self.want_disc = True
                    self.reply_at = now + self.REPLY_DELAY
                    self.emit("status", **self.status())
                    return
        elif t == T_HAVE and ok:
            sha = f.payload[:8].decode("ascii", "replace")
            if self.have_contents(sha) is not None:
                self._havea = [sha, 2]
                self.emit("log", text="%s is sending a file we already have - telling it to stop" % self.peer)
        elif t == T_HAVEA and ok:
            self._on_havea(f.payload[:8].decode("ascii", "replace"))
        elif t == T_POLL:
            la = getattr(self, "_last_ack", None)
            if la is not None and la[0] == f.seq:
                self.need_ack = la                     # our ACK got lost: say it again
            else:
                self.need_nak = True                   # we never got that frame: send it again
            self.emit("log", text="%s asked if we're still here - answering" % self.peer)
        elif t == T_DISC:
            if ok and b"|SB:" in f.payload:
                try:
                    secs = int(f.payload.split(b"|SB:", 1)[1].split(b"|")[0][:6].decode("ascii", "replace"))
                    self.emit("standby", call=self.peer, secs=max(0, min(3600, secs)))
                    self.emit("log", text="%s has more for us after its cooldown: stand by %s" % (self.peer, _mmss(secs)))
                except ValueError:
                    pass
            if ok and b"|BIG:" in f.payload and self.cur is not None and self.cur.get("item") is not None:
                kb = f.payload.split(b"|BIG:", 1)[1].split(b"|")[0][:8].decode("ascii", "replace")
                self.cur["item"]["refused"] = "%s refused it: over its %s KB file size limit" % (self.peer, kb)
                self.emit("log", text="%s refused %s: over its %s KB limit" % (self.peer, self.cur["item"]["oid"], kb))
            self.pending_ctrl = [(T_DISCACK, ("%s>%s" % (self.mycall, self.peer)).encode())]
            self.want_disc = False
            self.state = "closing"     # send DISCACK, then idle
        elif t == T_DISCACK and self.state == "disconnecting":
            self._link_down("Disconnected")
            return
        # 2.0.8: HAVE too. It comes just ahead of the file's first pieces, and answering it right away keyed
        # us up on top of them: wait for the end of the transmission, like for any frame that has more behind it
        if t in (T_DATA, T_ACK, T_NAK, T_CONACK, T_DISC, T_POLL) or (t == T_HAVE and self._havea):
            self.reply_at = now + (self.FOLLOW_WAIT if f.flags & F_FOLLOW else self.REPLY_DELAY)
        self.emit("status", **self.status())

    def _on_rollack(self, f, now):
        """The NCS's list of who it logged. 'R' = one more group follows (gap 'G' ms after this
        frame) for stations it hasn't logged yet: ours if we weren't logged, or if we missed
        the roll call itself."""
        parts = f.payload.decode("utf-8", "replace").split("|")
        ncs = parts[0].upper()
        calls = [c for c in (parts[1] if len(parts) > 1 else "").split(",") if c]
        rnd, gap, ngr, spots = 0, ROLLCALL_GAP, 1, 0
        for c in calls:                             # 2.0.9: the net's list of who is on, for everyone who hears it
            self._net_add(c, now, via=ncs)
        if calls and ncs != self.mycall:
            self.emit("net_list", ncs=ncs, calls=calls)
        for fl in (parts[2].split(",") if len(parts) > 2 else []):
            if fl.startswith("R") and fl[1:].isdigit():
                rnd = int(fl[1:])
            elif fl.startswith("N") and fl[1:].isdigit():
                ngr = max(1, min(4, int(fl[1:])))
            elif fl.startswith("F") and fl[1:].isdigit():
                spots = max(NB_CHANNELS, min(2 * NB_CHANNELS, int(fl[1:])))
            elif fl.startswith("G") and fl[1:].isdigit():
                gap = int(fl[1:]) / 1000.0
        self._list_due = -1e9
        mine = bool(self.checkin_ncs and ncs == self.checkin_ncs)
        logged = self.mycall in calls
        if logged:
            self.logged_by[ncs] = now
        elif spots and rnd and not mine:            # the operator just said yes: use this group
            q = next((q for q in self.nb_txq if q.get("ncs") == ncs), None)
            if q is not None:
                self.nb_txq.remove(q)
                mine, self.checkin_ncs, self.checkin_tries = True, ncs, 0
        if ncs == self.mycall:
            return
        late = (not mine and not logged and rnd and self.cfg.get("auto_checkin", True) and self.network_on
                and getattr(self, "late_rc", {}).get(ncs, -1e9) < now - 300
                and now - self.logged_by.get(ncs, -1e9) > RC_LATE_S)      # 2.0.9: later lists carry only new names
        if not mine and not late:
            self.emit("log", text="%s logged check-ins: %s" % (ncs, ", ".join(calls) or "none"))
            if spots and rnd and self.nb is None and self.state == "idle":     # 2.0.9: keep off its next group
                self._nb_start(now + gap, ngr, ncs, glen=RC_FAST_LEN, chans=self._rc_chans(spots))
            return
        if logged:
            self.emit("rollack", ncs=ncs, logged=True, calls=calls)
            self.checkin_ncs = None
            if spots and rnd and self.nb is None and self.state == "idle":
                self._nb_start(now + gap, ngr, ncs, glen=RC_FAST_LEN, chans=self._rc_chans(spots))
            return
        if rnd and self.state == "idle" and self.cfg.get("auto_checkin", True) and (
                late or self.checkin_tries < (RC_FAST_ROUNDS if spots else RC_EXTRA_ROUNDS)):
            if late:
                self.late_rc = getattr(self, "late_rc", {})
                self.late_rc[ncs] = now
                self.checkin_tries = RC_EXTRA_ROUNDS - 1      # one try for a roll call we missed
            else:
                self.checkin_tries += 1
            t0 = now + gap
            if spots:                               # 2.0.9: a different spot
                n = spots * ngr
                self.checkin_spot = self._rc_spot(n, self.checkin_tries, self.checkin_spot)
                g, ch, k = self._rc_place(self.checkin_spot, spots)
                self.checkin_at = t0 + g * NB_GROUP + 0.2
                self.report_at = None
                self.checkin_ch, self.checkin_chan, self.checkin_afc, self.checkin_ncs = ch, k, float(f.foff), ncs
                self.rc_mygroup = set()
                self._nb_start(t0, ngr, ncs, glen=RC_FAST_LEN, chans=self._rc_chans(spots))
                self.emit("log", text="%s; checking in again in another spot" % (
                    "%s is taking late check-ins" % ncs if late else "%s didn't get our check-in" % ncs))
                return
            g, k = divmod(random.randrange(ngr * NB_CHANNELS), NB_CHANNELS)
            self.checkin_ch = 2
            self.checkin_at = t0 + g * NB_GROUP + 0.2
            self.report_at = None
            self.checkin_chan = k
            self.checkin_afc = float(f.foff)
            self.checkin_ncs = ncs
            self.rc_mygroup = set()
            if self.nb is None:
                self.rc_seen = set()
                self._nb_start(t0, ngr, ncs)
            self.emit("log", text="%s %s; checking in again: group %d channel %d (%.0f Hz) in %.0f s" % (
                ncs, "is taking late check-ins" if late else "did not log us (maybe stepped on)",
                g + 1, k + 1, CENTER + (k - 3) * NB_CH_SPACING, self.checkin_at - now))
            return
        self.emit("rollack", ncs=ncs, logged=False, calls=calls)
        self.checkin_ncs = None

    def _on_fast_rollcall(self, f, now, ncs, text, spots, gap):
        """2.0.9: everyone answers at once, each in its own spot."""
        self.learn(ncs)
        self.emit("rollcall", ncs=ncs, text=text, roster=[], snr=f.snr)
        t0 = now + gap
        self.rc_calls = {ncs}
        self.hidden_rc = None
        self._hear(ncs, f.snr, now, ch=getattr(f, "ch", None))
        if self.state != "idle" or ncs == self.mycall:
            return
        self.rc_seen = set()
        self._nb_start(t0, 1, ncs, glen=RC_FAST_LEN, chans=self._rc_chans(spots))
        if not self.cfg.get("auto_checkin", True):
            return
        self.checkin_spot = self._rc_spot(spots)
        g, ch, k = self._rc_place(self.checkin_spot, spots)
        self.checkin_tries = 0
        self.report_at = None
        self.rc_mygroup = set()
        if not self.network_on:
            self._ask_checkin(ncs, now, float(f.foff))
            return
        self.checkin_at = t0 + 0.2
        self.checkin_ch, self.checkin_chan, self.checkin_afc, self.checkin_ncs = ch, k, float(f.foff), ncs
        self.emit("log", text="Roll call from %s: checking in, spot %d (%.0f Hz)" % (
            ncs, self.checkin_spot + 1, CENTER + CH_OFF[ch] + (k - 3) * NB_CH_SPACING))

    def _ask_checkin(self, ncs, now, afc=0.0):
        """Network OFF: nothing goes out by itself. If the operator says yes, the check-in goes out after
        the roll call; net control still logs it."""
        self.checkin_at = self.report_at = self.checkin_ncs = None
        self._ask_op("checkin", "Roll call from %s. Check in now? (Network is OFF, so HF Courier only "
                                "checks in when you say so.)" % ncs,
                     lambda t_: self._late_checkin(ncs, t_, afc), title="Check in?", expires=now + 60)
        self.emit("log", text="Roll call from %s: Network is OFF - waiting for you to click Check in" % ncs)

    def _late_checkin(self, ncs, now, afc=0.0, why=""):
        """2.0.9: a check-in outside the roll call's groups, on our own modem, when the channel is clear."""
        st = str(self.cfg.get("checkin_text", ""))
        k = random.randrange(NB_CHANNELS)
        self.nb_txq.append(dict(at=now + random.uniform(0.3, 3.0), audio=nb_build(self.mycall, st, k, afc),
                                label="CHECKIN", ncs=ncs, text="Checked in with %s%s" % (ncs, why)))

    def _on_rollcall(self, f, now):
        try:
            parts = f.payload.decode("utf-8", "replace").split("|", 4)
            ncs, nopen, lst, text = parts[:4]
            nopen = max(1, int(nopen))
        except ValueError:
            return
        flags = parts[4].split(",") if len(parts) > 4 else []
        reports = "S" in flags
        gap = ROLLCALL_GAP
        for fl in flags:
            if fl.startswith("G") and fl[1:].isdigit():
                gap = int(fl[1:]) / 1000.0
        ncs = ncs.upper()
        spots = next((int(fl[1:]) for fl in flags if fl.startswith("F") and fl[1:].isdigit()), 0)
        self._net_reset(ncs)
        if spots:
            self._on_fast_rollcall(f, now, ncs, text or RC_TEXT, max(NB_CHANNELS, min(2 * NB_CHANNELS, spots)), gap)
            return
        roster = [c for c in lst.split(",") if c]
        self.learn(ncs)
        for c in roster:
            self.learn(c)
        self.emit("rollcall", ncs=ncs, text=text, roster=roster, snr=f.snr)
        groups = math.ceil((len(roster) + nopen) / NB_CHANNELS)
        t0 = now + gap
        self.rc_calls = set(roster) | {ncs}
        self.hidden_rc = None
        self._hear(ncs, f.snr, now, ch=getattr(f, "ch", None))
        if self.state == "idle":
            # listen to everyone's check-ins and SNR reports (cheap: ~10 ms per group)
            self.rc_seen = set()
            self.rc_mentions = {}
            self._nb_start(t0, groups * (2 if reports else 1), ncs)
        if not self.cfg.get("auto_checkin", True) or self.state != "idle" or ncs == self.mycall:
            return
        if self.mycall in roster:
            p = roster.index(self.mycall)
            how = "roster position %d" % (p + 1)
        else:
            free = list(range(len(roster), groups * NB_CHANNELS))
            p = random.choice(free)
            how = "a free position (not on %s's roster yet)" % ncs
        g, k = divmod(p, NB_CHANNELS)
        # stations checking in at the same time as us: we can't hear them during this roll call,
        # but that doesn't mean the caller can't (don't rank them as 'far' in our report)
        self.rc_mygroup = set(roster[g * NB_CHANNELS:(g + 1) * NB_CHANNELS])
        at = t0 + g * NB_GROUP + 0.2
        self.checkin_ch = 2
        self.checkin_chan = k
        self.checkin_afc = float(f.foff)     # pre-correct so we land on the NCS's grid
        self.checkin_tries = 0
        if not self.network_on:
            # 1.9.9 Network OFF: nothing goes out without the operator. Ask; the question closes
            # when our check-in moment has passed. No HFC? answer (heard list) in this mode.
            self.checkin_at = self.report_at = None
            self.checkin_ncs = None
            self.checkin_offer = dict(at=at, ncs=ncs, chan=k, afc=float(f.foff))
            self._ask_op("checkin", "Roll call from %s. Check in now? (Network is OFF, so HF Courier only "
                                    "checks in when you say so.)" % ncs,
                         self._checkin_yes, title="Check in?", expires=at - 0.3)
            self.emit("log", text="Roll call from %s: Network is OFF - waiting for you to click Check in "
                                  "(%.0f s left)" % (ncs, at - now))
            return
        self.checkin_at = at
        self.report_at = (t0 + (groups + g) * NB_GROUP + 0.2) if reports else None
        self.checkin_ncs = ncs
        self.emit("log", text="Roll call from %s: checking in as %s, group %d channel %d (%.0f Hz), in %.0f s"
                  % (ncs, how, g + 1, k + 1, CENTER + (k - 3) * NB_CH_SPACING, self.checkin_at - now))

    def _rc_chans(self, spots):
        return [2, 1] if spots > NB_CHANNELS and self._ch1_ok() else [2]

    def _rc_spot(self, spots, tries=0, prev=None):
        """2.0.9: our spot in a fast roll call: by our place in the group roster (the same list at every
        station), else from our callsign. After landing on someone: a different one at random."""
        if tries >= 1 and (prev is None or spots <= 2 * NB_CHANNELS or tries >= 2):
            return random.choice([k for k in range(spots) if k != prev] or [0])
        calls = [valid_call(d.get("call", "")) for d in (self.cfg.get("group") or [])]
        i = calls.index(self.mycall) if self.mycall in calls else zlib.crc32(self.mycall.encode())
        return i % spots

    def _rc_place(self, spot, spots):
        """spot -> (group, channel, narrow position). Spots 0-6 are on channel 2, 7-13 on channel 1."""
        g, k = divmod(spot, spots)
        ch = 2
        if k >= NB_CHANNELS:
            k -= NB_CHANNELS
            ch = 1 if self._ch1_ok() else 2
        return g, ch, k

    def _rc_fast_tick(self, now):
        """2.0.9 net control: one group of answers is over (or nobody started). Send who was logged, open
        another group only while it's needed, else finish. Returns the frame to send, if any."""
        nb = self.nb
        if nb is not None:
            if (nb.get("is_ncs") and nb["groups"] == 1 and not nb.get("chk") and now >= nb["t0"] + RC_QUIET_S):
                nb["chk"] = True
                if self._nb_quiet(nb):
                    self.nb = None
                    return self._rc_finish(now)
            return None
        if now < self.rc_until:
            return None
        calls = list(self.rc_heard)
        new = [c for c in calls if c not in self.rc_told]
        everyone = bool(self.rc_roster) and set(self.rc_roster) <= set(calls)
        # clashes with nobody new logged twice in a row: it's interference, not stations
        self._rc_idle = 0 if new else getattr(self, "_rc_idle", 0) + 1
        more = (self.rc_round < RC_FAST_ROUNDS and
                ((self.rc_clash > 0 and self._rc_idle < 2) or (self.rc_round == 0 and calls and not everyone)))
        if not more:
            return self._rc_finish(now)
        self.rack_groups = 1 if self.rc_clash <= 2 or self._rc_idle else 2 if self.rc_clash <= 5 else 4
        self.emit("log", text="Logged %d so far%s; one more chance for anyone missed" % (
            len(calls), (" (%d spot%s had stations on top of each other)" % (
                self.rc_clash, "" if self.rc_clash == 1 else "s")) if self.rc_clash else ""))
        self.rc_active = False
        self._rack_more = True
        return [self._rc_list(calls, new, "|R%d,N%d,F%d,G00000" % (self.rc_round + 1, self.rack_groups, self.rc_fast))]

    def _rc_list(self, calls, new, flags):
        """The list of who was logged: everyone while it's short, else only the new ones."""
        send = calls if len(calls) <= 5 else new
        self.rc_told |= set(send)
        p = ("%s|%s%s" % (self.mycall, ",".join(send), flags)).encode("utf-8")
        return (T_ROLLACK, 1 if len(p) <= 64 else CHECKIN_LEVEL, 0, 0, 0, p)

    def _rc_finish(self, now):
        self.rc_active = False
        self.rc_done_t = now
        calls = list(self.rc_heard)
        if not calls:
            self.emit("log", text="Roll call: nobody checked in%s" % (
                " on our own modem" if self._rc_js8_due else " - ending it early"))
        new = [c for c in calls if c not in self.rc_told]
        self.emit("rollcall_done", heard=dict(self.rc_heard), missing=[c for c in self.rc_roster if c not in self.rc_heard],
                  js8=bool(self._rc_js8_due))
        return [self._rc_list(calls, new, "")] if new else None

    def _nb_quiet(self, nb):
        """Has nobody started to answer? Compares each spot's band noise with the gaps between and beside
        the channels. Anything stronger than noise (a voice too) means: keep listening."""
        a = int((nb["t0"] + 1.0 - nb["buf_t0"]) * FS)
        x = nb["buf"][max(0, a):]
        if len(x) < 2 * FS:
            return False
        S = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        f = np.fft.rfftfreq(len(x), 1 / FS)
        pw = lambda lo, hi: float(S[(f >= lo) & (f < hi)].mean())
        ref = float(np.median([pw(CENTER - 335, CENTER - 295), pw(CENTER - 295, CENTER - 255),
                               pw(CENTER + 260, CENTER + 300), pw(CENTER + 300, CENTER + 340)]))
        for ch in nb["chans"]:
            for k in range(NB_CHANNELS):
                b = nb_channel_base(k) + CH_OFF[ch]
                if pw(b - 4, b + NB_TONES * NB_SPACING) > 1.4 * ref + 1e-9:
                    return False
        return True

    def _nb_start(self, t0, groups, ncs, is_ncs=False, glen=NB_GROUP + 0.8, chans=(2,)):
        self.nb = dict(t0=t0, groups=groups, next=0, ncs=ncs, is_ncs=is_ncs, glen=glen, chans=list(chans),
                       buf_t0=t0 - 1.5, buf=np.zeros(0, np.float32))

    def _nb_feed(self, x, now):
        nb = self.nb
        start = now - len(x) / FS
        idx = int(round((start - nb["buf_t0"]) * FS))
        if idx < 0:
            x = x[-idx:] if -idx < len(x) else x[:0]
            idx = 0
        gap = idx - len(nb["buf"])
        if gap > 0:     # we were transmitting; keep the timeline
            nb["buf"] = np.concatenate([nb["buf"], np.zeros(gap, np.float32)])
        nb["buf"] = np.concatenate([nb["buf"], x])
        g = nb["next"]
        g_end = nb["t0"] + g * NB_GROUP + nb["glen"]
        if now >= g_end:
            a = int(max(0.0, nb["t0"] + g * NB_GROUP - 1.2 - nb["buf_t0"]) * FS)
            b = int((g_end - nb["buf_t0"]) * FS)
            for ch in nb["chans"]:
                info = {}
                for r in nb_decode(nb["buf"][a:b], center=CENTER + CH_OFF[ch], info=info):
                    self._nb_result(r)
                if nb["is_ncs"]:
                    self.rc_clash += info.get("clash", 0)
            nb["next"] += 1
            if not nb["is_ncs"] and nb["next"] >= nb["groups"] and nb["glen"] == RC_FAST_LEN:
                self._list_due = now + RC_QUIET_S     # net control's list comes now: keep off it
            # drop audio we no longer need
            keep_from = nb["t0"] + nb["next"] * NB_GROUP - 1.5
            cut = int((keep_from - nb["buf_t0"]) * FS)
            if cut > 0:
                nb["buf"] = nb["buf"][cut:]
                nb["buf_t0"] += cut / FS
            if nb["next"] >= nb["groups"]:
                self.nb = None
                if not nb["is_ncs"]:
                    self.emit("log", text="Roll call check-in window from %s is over" % nb["ncs"])

    def js8_ok(self):
        """May we send through JS8Call? (2.0.9: HF Courier listens to it whenever it runs; the setting only
        decides about sending.)"""
        j = getattr(self, "js8", None)
        return bool(j is not None and j.connected and self.cfg.get("js8_enabled", True))

    def js8_net(self, text):
        """Net-wide commands (HFC?, Call Out, Find) go to @HFC, the group every HF Courier station answers.
        Always addressed: JS8Call only puts our callsign in front of an addressed message."""
        return "%s %s" % (HFC_GROUP, text)

    # ---------------------------------------------------------- JS8Call relay of short texts
    JS8_RELAY_MAX = 200

    def js8_relay_choices(self, prev, now):
        """Stations for a relay dropdown: [(call, snr, seconds ago)], best first. First relay =
        HF Courier stations we heard; later relays = stations the previous relay reported hearing."""
        out = {}
        for (a, b), (snr, t) in self.links.items():
            if now - t > 24 * 3600:
                continue
            if prev is None and b == self.mycall and a != self.mycall:
                c = a
            elif prev is not None and b == prev and a not in (self.mycall, prev):
                c = a
            elif prev is not None and a == prev and b not in (self.mycall, prev):
                c = b
            else:
                continue
            if c not in out or t > out[c][1]:
                out[c] = (snr, t)
        return sorted(((c, v[0], now - v[1]) for c, v in out.items()), key=lambda r: (-r[1], r[2]))

    def js8_suggest_chain(self, dst, now):
        """HF Courier's best guess at a JS8 relay chain to dst (0-3 relays), or None."""
        mp = self.my_path(dst, now)
        if mp is not None:
            return mp[0][:3]
        p = self.suggest_path(dst, now)
        return list(p[0][1:-1])[:3] if p else None

    def cmd_js8_relay(self, relays, dst, text, now=0.0):
        """Send a short text through JS8Call's own relay: R1>R2>DEST>text. JS8Call adds our call."""
        dst = valid_call(dst)
        relays = [valid_call(r) for r in relays if valid_call(r)]
        text = " ".join(str(text).split())[:self.JS8_RELAY_MAX]
        if not dst or not text:
            return
        if not self.js8_ok():
            self.emit("log", text="JS8Call isn't connected - can't relay through it")
            return
        msg = (">".join(relays + [dst]) + ">" + text) if relays else "%s %s" % (dst, text)
        if not self.js8_send(msg, now):
            return
        self.js8_relays[dst] = dict(t=now, path=relays, text=text)
        self.emit("log", text="Sent through JS8Call: %s (waiting for %s's ACK)" % (
            " > ".join([self.mycall] + relays + [dst]), dst))

    def _js8_ack(self, frm, toks, now):
        for d in list(self.js8_relays):
            r = self.js8_relays[d]
            if now - r["t"] > 6 * 3600:
                del self.js8_relays[d]
            elif "ACK" in toks and (frm == d or any(t.strip(">").split(">")[0] == d or d in t.split(">")
                                                    for t in toks)):
                del self.js8_relays[d]
                self.emit("log", text="DELIVERED through JS8Call: %s acknowledged \"%s\"" % (d, r["text"][:40]))
                self.emit("chat", frm=d, text="(ACK) %s" % r["text"][:60])

    # 1.9.12: JS8Call transmits wherever the dial is, so the same rules check HF Courier uses for
    # its own signals runs before anything goes to JS8Call. JS8 signals can sit anywhere in the
    # passband, so the whole 300-2700 Hz span is checked.
    JS8_SPAN = (300.0, 2700.0)

    def js8_send(self, text, now=None):
        j = getattr(self, "js8", None)
        if j is None or not j.connected:
            return False
        if self.policy:
            try:
                pol, why = self.policy(now if now is not None else self.now_hint, span=self.JS8_SPAN)
            except TypeError:                      # an older policy without the span argument
                pol, why = self.policy(now if now is not None else self.now_hint)
            if pol == "block":
                self.emit("log", text="Can't transmit through JS8Call: " + why)
                self._js8_refused = (text, now if now is not None else self.now_hint)
                self._prompt_once("block:" + why, "tx_blocked", why=why, js8=True)
                return False
        self._js8_refused = None
        j.send(text)
        self.emit("tx_frame", type="JS8", lvl=0, plen=len(text))
        self.emit("log", text="JS8Call TX: %s" % text)
        return True

    def cmd_js8_resend(self, now):
        """The operator just answered Send anyway: send the JS8Call command that was refused
        (only if it was refused in the last 2 minutes)."""
        r = getattr(self, "_js8_refused", None)
        self._js8_refused = None
        if r and now - r[1] <= 120:
            self.js8_send(r[0], now)

    def _js8_tick(self, now):
        j = self.js8
        if j is None:
            return
        sp = getattr(j, "spots", None)
        while sp:
            s = sp.popleft()
            self._js8_heard_note(s.get("frm"), s.get("snr"), s.get("offset"), now)
        while j.inbox:
            try:
                self._js8_msg(j.inbox.popleft(), now)
            except Exception as e:
                self.emit("log", text="JS8 message not understood (%s)" % e)
        for item in [o for o in self.js8_out if o[0] <= now]:
            self.js8_out.remove(item)
            if self.js8_ok():
                self.js8_send(item[1], now)
        if (self.js8_hidden is not None and now - self.js8_last_hfl > 45 and now - self.last_callout > 300
                and self.cfg.get("callout_after_missed", True) and self.network_on):
            self.js8_hidden = None
            self.cmd_callout(now, why="heard HFC? answers without hearing the HFC? itself")

    def _js8_heard_note(self, call, snr, offset, now):
        """1.9.14: every station JS8Call decodes, for the JS8 relay window and waterfall tags only.
        These never go into Stations heard or paths ("HF Courier is all HF Courier cares about")."""
        call = valid_call(call or "")
        if not call or call == self.mycall:
            return
        try:
            snr = float(snr or 0)
        except (TypeError, ValueError):
            snr = 0.0
        try:
            hz = float(offset) if offset is not None else None
        except (TypeError, ValueError):
            hz = None
        self.js8_heard = getattr(self, "js8_heard", {})
        self.js8_heard[call] = (snr, now, hz)
        if hz is not None:
            self.marks = getattr(self, "marks", {})
            self.marks["JS8:" + call] = ("JS8", snr, now, hz, call)

    def js8_heard_rows(self, now, hfl_only=False, max_age=24 * 3600):
        """[(call, snr, seconds ago)] of JS8Call stations heard, strongest first. hfl_only = only
        stations heard sending HF Courier commands through JS8Call."""
        src = getattr(self, "js8_hfl", {}) if hfl_only else dict(getattr(self, "js8_heard", {}))
        if not hfl_only:
            for c, v in getattr(self, "js8_hfl", {}).items():
                if c not in src or src[c][1] < v[1]:
                    src[c] = (v[0], v[1], None)
        rows = [(c, v[0], now - v[1]) for c, v in src.items() if now - v[1] <= max_age and c != self.mycall]
        return sorted(rows, key=lambda r: (-r[1], r[2]))

    def courier_only(self, call, now):
        """Heard on HF Courier's own signal but never through JS8Call."""
        call = valid_call(call or "")
        return bool(call) and call in getattr(self, "hfl_heard", {}) \
            and call not in getattr(self, "js8_heard", {}) and call not in getattr(self, "js8_hfl", {})

    def estimate_send(self, dst, nbytes, now):
        """1.9.14: rough time to deliver nbytes to dst with the operator's limits: path, air time,
        sessions and cooldowns. None if HF Courier has no measured path."""
        dst = valid_call(dst or "")
        if not dst:
            return None
        mp = self.my_path(dst, now)
        if mp is not None:
            calls, snrs = list(mp[0]) + [dst], list(mp[1])
        else:
            sp = self.suggest_path(dst, now)
            if not sp:
                return None
            calls, snrs = list(sp[0][1:]), list(sp[1])
        if not snrs:
            return None
        sess = max(60.0, self.lim("lim_time_min") * 60.0)
        cool = max(0.0, self.lim("lim_cool_min") * 60.0)
        total, air, sessions, cools = 0.0, 0.0, 0, 0
        for i, s in enumerate(snrs):
            th = nbytes * 8.0 / est_bps(s) + HOP_OVERHEAD_S
            n = max(1, int(math.ceil(th / sess)))
            air += th
            total += th + (n - 1) * cool
            cools += n - 1
            if i == 0:
                sessions = n
        return dict(calls=calls, snrs=snrs, total=total, air=air, sessions=sessions, cooldowns=cools,
                    hops=len(snrs))

    def _js8_search_ok(self, frm, now):
        """2.0.6: answer a station's JS8 search once (JS8Call can hand us the same one twice). If it
        searches again within 10 min it didn't hear us: answer once more, then stay quiet to it."""
        times = [x for x in self._js8_ans.get(frm, []) if now - x < JS8_ONEWAY_WIN]
        if times and now - times[-1] < JS8_DUP_S:
            return False
        if now < self._js8_quiet.get(frm, -1e9):
            return False
        if len(times) >= JS8_ONEWAY_N:
            self._js8_quiet[frm] = now + JS8_ONEWAY_QUIET
            self.oneway[frm] = now
            self.emit("log", text="%s keeps searching for us but doesn't hear our answers (one-way path). "
                                  "Not answering its searches again until %s." % (frm, self._clock(JS8_ONEWAY_QUIET)))
            return False
        if times:
            self.emit("log", text="%s searched for us again: it didn't hear our last answer - answering once more" % frm)
        times.append(now)
        self._js8_ans[frm] = times
        return True

    def _js8_msg(self, m, now):
        """A directed message JS8Call decoded. Only HF Courier commands count: stations that don't
        send them aren't HF Courier stations and never go into Stations heard."""
        text = str(m.get("text", "")).replace("\u2662", " ").strip()
        frm = valid_call(m.get("frm") or text.split(":", 1)[0])
        body = text.split(":", 1)[1] if ":" in text[:16] else text
        key = (frm, " ".join(body.upper().split()))
        self.js8_seen = {k: t for k, t in getattr(self, "js8_seen", {}).items() if now - t < 90}
        if key in self.js8_seen:          # same message as RX.DIRECTED and as band activity
            return
        self.js8_seen[key] = now
        self._js8_heard_note(frm, m.get("snr"), m.get("offset"), now)
        toks = new_cmds(body.upper().split())
        if self.js8_relays and frm:
            self._js8_ack(frm, toks, now)
        idx = next((i for i, t in enumerate(toks) if t in HFL_CMDS), None)
        if not frm or idx is None or frm == self.mycall:
            return
        cmd, args = toks[idx], toks[idx + 1:]
        to = toks[0] if idx > 0 else ""
        try:
            snr = float(m.get("snr") or 0)
        except (TypeError, ValueError):
            snr = 0.0
        jb = band_of(m.get("dial"))
        keep = self.band
        if jb and jb != self.band:
            self.set_band(jb, quiet=True)             # it was heard on JS8Call's band
        try:
            self._js8_cmd(frm, to, cmd, args, snr, now)
        finally:
            if keep and self.band != keep:
                self.set_band(keep, quiet=True)

    def _js8_cmd(self, frm, to, cmd, args, snr, now):
        if str(to).upper() == "@ALLCALL" and cmd in ("HFC?", "HC20", "HC30"):
            return                          # never answered. 2.0.9: any other group is fine (older versions
                                            # still call their own group); only HF Courier uses these words
        self._hear(frm, snr, now, src="JS8")
        self.js8_hfl = getattr(self, "js8_hfl", {})
        self.js8_hfl[frm] = (snr, now)
        self.learn(frm)
        P = JS8_PERIOD
        if cmd == "HFC?":
            self.js8_queries[frm] = now
            self.js8_last_hfl = now
            self.emit("log", text="%s asked HFC? (JS8, %+.0f dB)" % (frm, snr))
            if now - self.logged_by.get(frm, -1e9) < RC_LATE_S:
                self.emit("log", text="%s already logged us in this roll call - no second answer" % frm)
                return
            if not self.js8_ok():
                # 2.0.9: we hear JS8 but don't send through it: answer on our own modem, either way
                if not self.network_on:
                    self._ask_checkin(frm, now)
                elif self.cfg.get("auto_hfl", True):
                    self._late_checkin(frm, now + random.uniform(0, 20), why=" on our own modem (JS8 sending is off)")
                return
            if not self.network_on:
                # 2.0.4: same as HF Courier's own roll call - ask, and check in (marked NET:OFF, no heard
                # list) only if the operator says Yes. Before, a Network OFF station just stayed silent.
                txt = "%s HFC NET:OFF" % frm
                self._ask_op("js8ci:" + frm, "%s asked HFC? through JS8Call. Check in? (Network is OFF, so "
                                             "HF Courier only checks in when you say so.)" % frm,
                             lambda t_, txt=txt: self.js8_out.append((t_ + random.uniform(0, 2), txt, None)),
                             title="Check in?", expires=now + 90)
                self.emit("log", text="%s asked HFC?: Network is OFF - waiting for you to click Check in" % frm)
            elif self.cfg.get("auto_hfl", True):
                txt = "%s HFC %s" % (frm, js8_entries(self.last_heard(now, exclude=(frm,))))
                self.js8_out.append((now + random.randint(0, 3) * P + random.uniform(0, 2), txt.strip(), None))
        elif cmd == "HC51":
            if valid_call(to) == self.mycall:
                self._on_pickup(frm, now)
        elif cmd in ("HFC", "HC20"):
            off = any(a.upper() == "NET:OFF" for a in args)
            if off:                                   # 2.0.4: checked in with Network OFF
                self.net_off = getattr(self, "net_off", {})
                self.net_off[frm] = now
            else:
                getattr(self, "net_off", {}).pop(frm, None)
            notes = parse_notes([a for a in args if ":" in a])
            args = [a for a in args if ":" not in a]
            if notes["tw"] or notes["d2d"] or notes["cc"]:
                self._on_notes(frm, notes, snr, now)
            ents = parse_js8_entries(args)
            for c, s_, age in ents:
                if c != frm:
                    self._link(c, frm, s_, now - age)
            self.emit("report", call=frm, text=", ".join("%s %+d (%s)" % (c, x, fmt_age(a)) for c, x, a in ents))
            self.emit("log", text="%s %s %s%s" % (frm, "Call Out:" if cmd == "HC20" else "hears",
                                                  ", ".join("%s %+d (%s)" % (c, x, fmt_age(a)) for c, x, a in ents)
                                                  or "(nobody yet)", "  [Network OFF]" if off else ""))
            if cmd == "HC20":
                self.co_calls = getattr(self, "co_calls", {})
                if now - self.co_calls.get(frm, -1e9) < 120:
                    return                             # 2.0.9: the JS8 copy of a Call Out we just heard
                self.co_calls[frm] = now
                self.emit("callout", call=frm, snr=snr)
                self._heard_callout(frm, snr, now)
            else:
                self.js8_last_hfl = now
                q = valid_call(to)
                if q == self.mycall and now - self.rc_done_t < RC_LATE_S:
                    self._late_logged(frm, "", snr, how="JS8")
                if q and q != self.mycall and now - self.js8_queries.get(q, -1e9) > 180:
                    self.js8_hidden = now          # answers to an HFC? we never heard
        elif cmd == "HC30" and args:
            target = valid_call(args[0])
            if not target:
                return
            if target == self.mycall:
                if (self.state == "connected" and self.peer == frm
                        and (self._unconf is not None or now - self._peer_last > 30)):
                    self._half_open("%s is looking for us through JS8Call, so it isn't linked" % frm, now)
                if self._js8_search_ok(frm, now):
                    self.js8_out.append((now + random.uniform(0, 1), "%s HC31 %s" % (frm, self.mycall), None))
                    self.emit("log", text="%s is looking for us (JS8); answering" % frm)
            elif self.network_on:
                mp = self.my_path(target, now)
                if mp:
                    rel, snrs = mp
                    hops = " ".join("%s %+03d" % (c, round(x)) for c, x in zip(rel + [target], snrs))
                    t_mine = path_time([snr] + snrs)
                    self.js8_out.append((now + (1 + min(3, int(t_mine / 60))) * P + random.uniform(0, 2),
                                         "%s HC31 %s %s" % (frm, target, hops), ("found", target, frm, t_mine)))
                    self.emit("log", text="%s is looking for %s (JS8); we have a path, answering" % (frm, target))
        elif cmd == "HC31" and args:
            target = valid_call(args[0])
            pairs = args[1:]
            hops = []
            for i in range(0, len(pairs) - 1, 2):
                c = valid_call(pairs[i])
                try:
                    hops.append((c, float(pairs[i + 1])))
                except ValueError:
                    pass
            prev = frm
            for c, x in hops:                     # every overheard answer teaches us links
                if c:
                    self._link(prev, c, x, now)
                    prev = c
            if to != self.mycall:
                # someone offered a path to the same caller: if it's as good as ours, stay quiet
                for o in list(self.js8_out):
                    if o[2] and o[2][0] == "found" and o[2][1] == target and o[2][2] == to:
                        if path_time([snr] + [x for _, x in hops]) <= o[2][3] * 1.05:
                            self.js8_out.remove(o)
                return
            fp = self.find_pending.get(target)
            if fp is None:
                return
            first = self._edge(self.mycall, frm, now)
            first = snr if first is None else first
            if not hops:                          # the target itself answered
                relays, snrs = [], [first]
            else:
                relays = [frm] + [c for c, _ in hops[:-1]]
                snrs = [first] + [x for _, x in hops]
            fp["answers"].append((relays, snrs))
            if fp["decide"] is None:
                fp["decide"] = now + JS8_DECIDE_S + 2 * P
        elif cmd == "HC40" and to == self.mycall and args:
            self.emit("meet_request", call=frm, freq=args[0], via="JS8")
        elif cmd == "HC41" and to == self.mycall:
            self.emit("meet_ok", call=frm)
            self.emit("log", text="%s: OK, going to the HF Courier frequency" % frm)

    def cmd_set_band(self, band):
        self.set_band(band)

    def cmd_meet(self, call, freq, now=None):
        """HC40: ask a station to meet us on an HF Courier frequency for a file transfer."""
        call = valid_call(call)
        if not call:
            return
        if self.js8_ok():
            self.js8_send("%s HC40 %s" % (call, freq), now)
        else:
            self.cmd_unproto(call, "HC40 %s" % freq)
        self.emit("log", text="Asked %s to meet on %s" % (call, freq))

    def _qsy_watch_tick(self, now):
        w = getattr(self, "_qsy_watch", None)
        j = getattr(self, "js8", None)
        if not w:
            return
        if w.get("own"):
            if now - w["t0"] > 30:
                self._qsy_watch = None
                self.emit("qsy_sent", confirmed=False)
            return
        if j is not None and getattr(j, "ptt", False):
            w["on"] = True
        elif w.get("on"):
            self._qsy_watch = None
            self.emit("qsy_sent", confirmed=True)
            return
        if now - w["t0"] > 30:
            self._qsy_watch = None
            self.emit("qsy_sent", confirmed=False)

    def cmd_meet_ok(self, call, now=None):
        call = valid_call(call)
        if not call:
            return
        now = time.monotonic() if now is None else now
        if self.js8_ok():
            self._qsy_watch = dict(t0=now, on=False)          # 1.9.15: tune only after JS8Call sent it
            self.js8_send("%s HC41" % call, now)
        else:
            self._qsy_watch = dict(t0=now, on=False, own=True)  # our own signal: tune after it went out
            self.cmd_unproto(call, "HC41")

    def cmd_hfl(self, now=None):
        """HFC?: who's on? 2.0.9: the same roll call everywhere: our own modem first, then JS8 if it's running."""
        self.cmd_rollcall()

    def _rc_js8_tick(self, now):
        """2.0.9: the JS8 part of our roll call, once our own part is completely over."""
        if self._rc_js8_due and now - max(self.rc_done_t, self.rc_start_at) > 300:
            self._rc_js8_due = False
        if self._rc_js8_due and not self._busy_why(now) and not (self.rc_active or self.rc_pending or self.nb is not None or self.tx_busy
                                     or self.ctrlq or getattr(self, "_rack_more", False)
                                     or getattr(self, "_rc_sending", None)):
            self._rc_js8_due = False
            if self.state == "idle" and self.js8_ok():
                self.js8_queries[self.mycall] = now
                if self.js8_send(self.js8_net("HFC?"), now):
                    self.rc_done_t = now
                    self.rc_js8_until = now + JS8_PERIOD + RC_JS8_S
                    self.emit("log", text="Now asking through JS8Call too: weaker stations answer over the next minute")
        if self.rc_js8_until is not None and now >= self.rc_js8_until:
            self.rc_js8_until = None
            self.emit("rollcall_done", heard=dict(self.rc_heard), js8=False, final=True,
                      missing=[c for c in getattr(self, "rc_roster", []) if c not in self.rc_heard])

    def rc_timing(self):
        """1.9.9: roll calls (and their check-in groups) always run on JS8 periods."""
        return True

    def period_wait(self, force=False):
        """Seconds until the next JS8 transmit period (15 s on the PC clock): always for roll calls,
        otherwise only if the operator wants announcements on JS8 timing. Receiving never depends on it."""
        if not force and not self.cfg.get("js8_timing", False):
            return 0.0
        w = (-self.wall()) % JS8_PERIOD
        return 0.0 if w < 0.2 or w > JS8_PERIOD - 0.05 else w

    def last_heard(self, now, n=NB_REPORT_N, exclude=()):
        """The last n HF Courier stations heard on this band: [(call, snr, seconds ago)]."""
        rows = sorted(((c, h[1], now - h[0]) for c, h in self.heard.items()
                       if c not in exclude and c != self.mycall and now - h[0] < 24 * 3600),
                      key=lambda e: e[2])
        return rows[:n]

    def cmd_callout(self, now=None, why=""):
        """Call Out: tell everyone listening that we're here and who we hear (last 3 HF Courier
        stations, SNR and time). One short transmission; everyone who decodes it learns the links."""
        now = self.now_feed if now is None else now
        ents = self.last_heard(now)
        self.last_callout = now
        notes = self.notes_text(now)
        # 2.0.9: our own modem first, so stations without JS8Call hear it; then the same through JS8Call
        js8 = self.js8_net(("HC20 %s %s" % (js8_entries(ents), notes)).strip()) if self.js8_ok() else None
        if notes:                       # the notes ride along with this Call Out (one short frame)
            self._send_notes(now, notes)
        a, b = random.sample(range(NB_CHANNELS), 2)
        sig = 0.7 * nb_build(self.mycall, "CO", a) + 0.7 * nb_build(
            self.mycall, "", b, coded=nb_pack_report(self.mycall, ents))
        self.nb_txq.append(dict(at=now + self.period_wait(), audio=sig.astype(np.float32), label="CALLOUT", js8=js8,
                                text="Call Out: %s" % (", ".join("%s %+d" % (c, round(x)) for c, x, _ in ents)
                                                       or "no stations heard yet")))
        self.emit("log", text="Call Out queued for the next %s period%s" % (
            "JS8" if self.cfg.get("js8_timing", False) else "transmit", (" (%s)" % why) if why else ""))

    def _nbm_feed(self, x, now):
        """Always-on narrow listener: decodes the last 17 s every 4 s, so Call Outs and roll calls
        we missed the start of are heard any time. No clock timing needed to decode."""
        m = self.nbm
        start = now - len(x) / FS
        if m is None or abs(start - m["end"]) > 0.3:
            m = self.nbm = dict(buf=np.zeros(0, np.float32), end=start, last=now)
        m["buf"] = np.concatenate([m["buf"], x])[-int(17 * FS):]
        m["end"] = now
        if now - m["last"] < 4.0 or len(m["buf"]) < NB_LEN:
            return
        m["last"] = now
        res = nb_decode(m["buf"])
        if self._ch1_ok():
            res += nb_decode(m["buf"], center=CENTER + CH_OFF[1])     # 2.0.9: answers come on channel 1 too
        res.sort(key=lambda r: bool(r.get("report")))       # check-ins first: they name the caller
        for r in res:
            self._nb_result(r, via_monitor=True)

    def _resolve_hash(self, h):
        """Callsign for a 16-bit report hash, from every call we know (None if unknown/ambiguous)."""
        cands = set(self.heard) | set(self.roster) | getattr(self, "rc_calls", set())
        for a, b in self.links:
            cands.add(a)
            cands.add(b)
        cands.add(self.mycall)
        hit = [c for c in cands if call_hash(c) == h]
        return hit[0] if len(hit) == 1 else None

    def _report_entries(self, now):
        """HFC? answer: the last 3 HF Courier stations we heard, with SNR and time."""
        return self.last_heard(now, exclude=(getattr(self, "checkin_ncs", None),))

    def _late_logged(self, call, status, snr, how=""):
        """A station answered our roll call after its groups were over (through JS8, or its operator said yes)."""
        if call in self.rc_heard:
            return
        self.rc_heard[call] = (status, snr)
        self.emit("rollcall_late", call=call, how=how, heard=list(self.rc_heard))

    # ---- 2.0.9: who is on the network now. Starts fresh with every roll call; for the operator to see, and
    # nothing else goes by it (a direct path still needs our own reading).
    def _net_reset(self, ncs):
        self.net_now = {}
        self._nn_dirty = True
        if ncs != self.mycall:
            self._net_add(ncs, self.now_feed)

    def _net_add(self, call, now, snr=None, via=None):
        call = valid_call(call or "")
        if not call or call == self.mycall:
            return
        o = self.net_now.get(call)
        if via and o and not o["via"]:
            o["t"] = now                                    # we hear it ourselves: that says more
        else:
            self.net_now[call] = dict(t=now, snr=snr if snr is not None or not o else o["snr"], via=via)
        self._nn_dirty = True

    def net_now_rows(self, now):
        """[(call, snr or None, via or None, seconds ago)]: heard directly first, best signal first."""
        for c in [c for c, d in self.net_now.items() if now - d["t"] > HEARD_FRESH]:
            del self.net_now[c]
        return sorted(((c, d["snr"], d["via"], now - d["t"]) for c, d in self.net_now.items()),
                      key=lambda r: (r[2] is not None, -(r[1] if r[1] is not None else -99), r[0]))

    def _nb_real(self, r):
        """2.0.9: is this narrow signal real? Now and then plain noise passes the error check (about once in
        two months of listening) and showed up as a station like K43MEK6M97. Real check-ins don't decode
        below about -19 dB, and they carry a callsign."""
        if r.get("snr") is not None and r["snr"] < NB_MIN_SNR:
            return False
        c = r.get("call")
        return (c is None or looks_like_call(c) or c in self.roster or c in self.heard
                or any(c == valid_call(d.get("call", "")) for d in (self.cfg.get("group") or [])))

    def _hidden_checkin(self, call, now):
        """2.0.9: check-ins of a roll call whose start we missed. One unknown station alone isn't enough to
        make us send a Call Out by ourselves: it takes a station we know, or two different ones."""
        self._hid = {c: t for c, t in getattr(self, "_hid", {}).items() if now - t < 60}
        self._hid[call] = now
        known = call in self.heard or any(call == valid_call(d.get("call", "")) for d in (self.cfg.get("group") or []))
        if known or len(self._hid) >= 2:
            self.hidden_rc = now

    def _nb_result(self, r, via_monitor=False):
        now = self.now_feed
        if not self._nb_real(r):
            return
        key = ("R", r["rep"], tuple(e[0] for e in r["entries"])) if r.get("report") else ("C", r["call"], r["status"])
        for k in [k for k, t in self.nb_seen.items() if now - t > 40]:
            del self.nb_seen[k]
        if key in self.nb_seen:
            return
        self.nb_seen[key] = now
        in_rc = self.nb is not None or self.rc_active
        if r.get("report"):
            rep = self._resolve_hash(r["rep"])
            if rep is None or rep == self.mycall:
                return
            self._hear(rep, r["snr"], now)
            got = []
            for e in r["entries"]:
                h, snr = e[0], e[1]
                age = e[2] if len(e) > 2 else 0.0
                c = self._resolve_hash(h)
                if c and c != rep:
                    self._link(c, rep, float(snr), now - age)       # rep heard c at snr, age s ago
                    self.rc_mentions = getattr(self, "rc_mentions", {})
                    self.rc_mentions[c] = self.rc_mentions.get(c, 0) + 1
                    got.append("%s %+d (%s)" % (c, snr, fmt_age(age)))
            if got:
                self.emit("report", call=rep, text=", ".join(got))
                self.emit("log", text="%s hears %s" % (rep, ", ".join(got)))
            if via_monitor and not in_rc and rep not in getattr(self, "co_calls", {}):
                self.hidden_rc = now          # answers to a roll call whose start we didn't hear
            return
        call = r["call"]
        if call == self.mycall:
            return
        if r["status"].strip() == "CO":       # someone's Call Out
            self.co_calls = getattr(self, "co_calls", {})
            self.co_calls[call] = now
            self._hear(call, r["snr"], now)
            self.learn(call)
            self.emit("callout", call=call, snr=r["snr"])
            self.emit("log", text="Call Out from %s (%+.0f dB)" % (call, r["snr"]))
            self._heard_callout(call, r["snr"], now)
            return
        self.rc_seen.add(call)
        logged = bool(self.nb and self.nb["is_ncs"] and self.rc_active)
        if logged:
            self.rc_heard[call] = (r["status"], r["snr"])
        elif now - self.rc_done_t < RC_LATE_S:              # 2.0.9: just after our roll call: it still counts
            logged = True
            self._late_logged(call, r["status"], r["snr"])
        elif via_monitor and not in_rc:
            self._hidden_checkin(call, now)
        self._hear(call, r["snr"], self.now_feed)
        self.learn(call)
        self.emit("checkin", call=call, text=r["status"], snr=r["snr"], logged=logged, freq=r["freq"])

    def _describe(self, msg):
        try:
            body = zlib.decompress(msg[1:]) if msg[0] == 1 else msg[1:]
        except Exception:
            return "?"
        if body[:1] in (b"H", b"h", b"K"):
            return None                          # link control (HAVE? etc.)
        if body[:1] == b"R":
            try:
                return "message for " + json.loads(body[1:].split(b"\n", 1)[0])["dst"]
            except Exception:
                return "message"
        if body[:1] == b"M":
            try:
                m = json.loads(body[1:].split(b"\n", 1)[0])
                return "message: %s%s" % (m.get("subj") or m.get("text", "")[:40],
                                          (" + %d attachment(s)" % len(m["files"])) if m.get("files") else "")
            except Exception:
                return "message"
        if body[:1] == b"T":
            return "text: " + body[1:].decode("utf-8", "replace")[:60]
        return "file: " + body[2:2 + body[1]].decode("utf-8", "replace")

    def _rx_chunk(self, c):
        """One chunk: [msg id][offset 23 bits + LAST bit][length][data]. Returns True if valid."""
        if len(c) < 5:
            return False
        mid = c[0]
        ow = int.from_bytes(c[1:4], "big")
        off, last, n = ow & 0x7FFFFF, (ow >> 23) & 1, c[4]
        data = c[5:5 + n]
        if len(data) != n:
            return False
        if mid in self.delivered:
            return True
        m = self.rx_msgs.get(mid)
        if m is None:
            m = self.rx_msgs[mid] = dict(buf=bytearray(), cov=bytearray(), total=None)
            key, self.rx_next_key = self.rx_next_key, None
            ex = getattr(self, "rx_expect", None)
            if not key and ex:
                key = ex.popleft()               # the next file we said we need (HAVE? answer)
            if key:                              # 1.9.9: a file we may hold part of already
                m["key"] = key
                pt = self.rx_partial.get(key)
                if pt:
                    m["buf"], m["cov"], m["total"] = bytearray(pt["buf"]), bytearray(pt["cov"]), pt["total"]
                    self.emit("log", text="Resuming %s: %d bytes were already here" % (key.split("|")[0],
                                                                                     m["cov"].count(1)))
        end = off + n
        if end > self.lim_bytes() + 1024 and not m.get("refused"):
            m["refused"] = True                  # 1.9.9: bigger than our file size limit
            self.emit("log", text="Refusing a message over your %g KB limit from %s - disconnecting"
                      % (self.lim("lim_size_kb"), self.peer))
            self.want_disc = True
            self.refuse_note = "BIG:%g" % self.lim("lim_size_kb")
            m.pop("key", None)
        if m.get("refused"):
            return True
        if len(m["buf"]) < end:
            m["buf"].extend(b"\0" * (end - len(m["buf"])))
            m["cov"].extend(b"\0" * (end - len(m["cov"])))
        m["buf"][off:end] = data
        m["cov"][off:end] = b"\x01" * n
        if last:
            m["total"] = end
        self.emit("rx_progress", got=m["cov"].count(1))
        if m["total"] is not None and m["cov"][:m["total"]].find(0) == -1 and len(m["cov"]) >= m["total"]:
            raw = bytes(m["buf"][:m["total"]])
            del self.rx_msgs[mid]
            self.delivered.append(mid)
            if m.get("key"):
                self.rx_partial.pop(m["key"], None)
            try:
                body = zlib.decompress(raw[1:]) if raw[0] == 1 else raw[1:]
            except Exception:
                self.emit("log", text="Received a damaged message (decompress failed)")
                return True
            if body[:1] == b"R":
                self._on_routed(body, self.now_feed)
            else:
                self._deliver(body, self.peer)
        return True

    # ---------------------------------------------------------- transmit side
    def _link_down(self, why):
        peer = self.peer
        c = self.cur
        if c is not None and c.get("item") is not None and c.get("file"):
            c["item"]["sent_frac"] = c["done"].count(1) / max(1, len(c["data"]))
        self._last_answered = self._auto_answered
        self.ch_link_seen[self.sess_ch] = -1e9        # that link was ours
        self._reset_session()
        self.msgq.clear()
        self.state = "idle"
        if self.auto_batch is not None:
            self._auto_link_down(self.now_hint)
        if self.link_items:
            self._link_items_down(peer, self.now_hint)
        self.emit("disconnected", peer=peer, why=why)
        self.emit("status", **self.status())

    def _data_frame(self):
        """Next DATA frame: chunks of not-yet-acknowledged bytes of the current message."""
        if self.cur is None:
            if not self.msgq:
                return None
            msg, item = self.msgq.popleft()
            isfile = self._item_is_file(item) if item is not None else len(msg) > FILE_MIN_BYTES
            self.cur = dict(id=self._next_msg_id(), data=msg, done=bytearray(len(msg)), item=item,
                            t0=self.now_hint, file=isfile)
            have = item.pop("_have", None) if item is not None else None
            for a, b in have or []:                # resume: the other station already has these bytes
                a, b = max(0, a), min(len(msg), b)
                if a < b:
                    self.cur["done"][a:b] = b"\x01" * (b - a)
            if self.cur["done"].find(0) == -1:     # nothing left?! send it all rather than nothing
                self.cur["done"] = bytearray(len(msg))
            self.cur["sent0"] = self.cur["done"].count(1)
        if not self.unacked:
            self.outstanding = {}
        self.unacked = True
        lvl = max(1, min(self.tx_level, self.max_level()))
        L = LEVELS[lvl]
        data, done = self.cur["data"], self.cur["done"]
        nmax, per = max(1, L["maxp"] // CHUNK), CHUNK - 5     # H3: several chunks per transmission
        chunks, blocks = [], []
        pos = done.find(0)
        while pos != -1 and pos < len(data) and len(chunks) < nmax:
            nxt = done.find(1, pos)
            end = min(len(data) if nxt == -1 else nxt, pos + per)
            last = end >= len(data)
            ow = pos | (0x800000 if last else 0)
            chunks.append(bytes([self.cur["id"]]) + ow.to_bytes(3, "big") + bytes([end - pos]) + data[pos:end])
            blocks.append((pos, end - pos))
            pos = done.find(0, end)
        if not chunks:
            return None
        payload = b"".join(c.ljust(CHUNK, b"\0") for c in chunks[:-1]) + chunks[-1]
        self.seq = (self.seq + 1) & 255
        self.outstanding[self.seq] = blocks
        flags = F_MORE if (pos != -1 and pos < len(data)) or self.msgq else 0
        return (T_DATA, lvl, flags, self.seq, 0, payload)

    def _session_turn(self, now, after_peer):
        """Build the list of frames for our turn in a connected session."""
        fr = []
        for t, p in self.pending_ctrl:
            fr.append((t, 1, 0, 0, 0, p))
        self.pending_ctrl = []
        if self._havea and self._havea[1] > 0:          # 2.0.2: "have it, stop" - said twice in case it's lost
            fr.append((T_HAVEA, 1, 0, 0, 0, self._havea[0].encode()))
            self._havea[1] -= 1
        if self.state == "closing":
            return fr
        if self.need_ack is not None:
            seq, rec, bitmap = self.need_ack
            bm = (bitmap & ((1 << ACK_REP_SHIFT) - 1)) | (snr_bits6(self._my_report(now)) << ACK_REP_SHIFT)
            fr.append((T_ACK, min(rec, self.max_level()), 0, seq, bm, b""))
            self._last_ack = self.need_ack            # 2.0.1: repeated if the peer asks "are you there?"
            self.need_ack = None
        if self.want_disc and not self.unacked:
            note = getattr(self, "refuse_note", None)
            self.refuse_note = None
            if not note:                               # 2.0.1: "stand by - more after my cooldown"
                more = [i for i in self.fwdq if i.get("next") == self.peer and self._item_is_file(i)]
                if more and self.limit_wait_s(now) > 0:
                    note = "SB:%d" % round(self.limit_wait_s(now))
            fr.append((T_DISC, 1, 0, 0, 0, ("%s>%s%s%s" % (self.mycall, self.peer, ("|" + note) if note else "", VER_TAG)).encode()))
            self.state = "disconnecting"
            self.retries = 0
            self.await_kind = "disc"
            return fr
        if after_peer and self.unacked:
            self.tx_level = max(1, self.tx_level - 1)   # peer's turn had no ACK for us
        lim = self.lim("lim_time_min") * 60
        if (self.cur is not None and self.cur.get("file") and lim > 0 and not self.want_disc
                and now - self.cur.get("t0", now) > lim):
            self._cut_off(now)                      # 1.9.9: max time per file
            fr.append((T_DISC, 1, 0, 0, 0, ("%s>%s" % (self.mycall, self.peer)).encode()))
            self.state = "disconnecting"
            self.retries = 0
            self.await_kind = "disc"
            return fr
        d = self._data_frame() if self.state == "connected" else None
        if d:
            hv = [h for h in self.have_direct if not h[4] and self.cur is not None and self.cur["data"] is h[1]]
            for h in hv:                        # 2.0.2: "have it?" rides in this turn, at the data's speed
                fr.append((T_HAVE, d[1], 0, 0, 0, h[0].encode()))
                h[4] = True
            fr.append(d)
            self.await_kind = "data"
        elif self.need_nak:
            fr.append((T_NAK, 1, 0, 0, 0, b""))
        self.need_nak = False
        return fr

    now_hint = 0.0

    def _housekeeping(self, now):
        """Once a minute: save the network tables, expire held traffic, forget old D2D notes."""
        if now - getattr(self, "_hk_last", -1e9) < 60:
            return
        self._hk_last = now
        self.save_net(now)
        wall = self.wall()
        hold_h = cfg_float(self.cfg, "hold_hours", 24.0)
        changed = False
        for lst in (self.failed, self.fwdbox):
            for it in list(lst):
                if hold_h > 0 and wall - it.get("t0", wall) > hold_h * 3600:
                    self._archive(it, "expired after %g h" % hold_h)
                    self.emit("log", text="Held traffic expired: %s" % it["desc"])
                    changed = True
        for k in [k for k, w in self.d2d_out.items() if wall - w > 6 * 3600]:
            del self.d2d_out[k]
        keep_h = cfg_float(self.cfg, "partial_hours", 48.0) or 48.0
        for k in [k for k, v in self.rx_partial.items() if wall - v["t"] > keep_h * 3600]:
            del self.rx_partial[k]
        for k in [k for k, w in self.rx_qids.items() if wall - w > 7 * 86400]:
            del self.rx_qids[k]
        hold = keep_h * 3600
        for it in [i for i in self.failed + self.fwdbox if i.get("resume") and wall - i.get("t0", wall) > hold]:
            it["resume_declined"] = True          # too old to resume: it waits like other held traffic
        if changed:
            self._outbox_changed()

    def poll_tx(self, now):
        """Audio to transmit now (real frequencies), or None."""
        a = self._poll_tx_outer(now)
        if a is not None and self._tx_start is None:
            self._tx_start = now                 # for the TX duty limit
        return a

    def _poll_tx_outer(self, now):
        self._fldigi_tick(now)
        self._asks_tick(now)
        self._have_tick(now)
        if now - getattr(self, "_lt_t", -1e9) >= 1.0:
            self._lt_t = now
            self._limits_tick(now)
        if now - getattr(self, "_pt_hk", -1e9) > 60:
            self._pt_hk = now
            self._partials_housekeeping(now)
        if not self.tx_busy and not self._may_transmit(now):
            self.now_hint = now
            self._js8_tick(now)
            self._qsy_watch_tick(now)
            self._housekeeping(now)
            return None
        if self._session_only:
            # main channel not available but other channels allowed: only our own deliveries
            # may start, on a channel we may use - nothing else goes on the main channel
            saved = (self.ctrlq, self.timed, self.id_pending, self.checkin_at)
            self.ctrlq, self.timed, self.id_pending, self.checkin_at = deque(), [], False, None
            try:
                a = self._poll_tx_int(now)
            finally:
                self.ctrlq = deque(list(saved[0]) + list(self.ctrlq))
                self.timed = saved[1] + self.timed
                self.id_pending = saved[2] or self.id_pending
                self.checkin_at = saved[3]
        else:
            a = self._poll_tx_int(now)
        if a is None:
            return None
        off = self._tx_off
        self._tx_off = 0.0
        shift = (self.main_hz() - CENTER) + off
        if abs(shift) > 0.5:
            a = shift_audio(a, shift)
        c = self.main_hz() + off
        self.tx_span = (c - BW / 2, c + BW / 2)
        return a

    def _may_transmit(self, now):
        """Channel rules: is the channel we'd use one we listen to?"""
        allowed = self.tx_channels(now)
        if not allowed:
            return False
        if self.fill_tx is not None and self.state == "idle":
            return self.fill_tx[2] in allowed
        if self.state == "connecting" and self.sess_ch not in allowed:
            self._pick_session_channel(now)
        self._session_only = False
        if self.state == "idle" and 2 not in allowed:
            if self.fwdq or self.state == "connecting":
                self._session_only = True
                self._why_quiet("")
                return True
        need = self.sess_ch if self.state != "idle" else 2
        if need not in allowed:
            self._why_quiet("Channel %s isn't being listened to - waiting" % CH_NAMES[need])
            return False
        self._why_quiet("")
        return True

    def _why_quiet(self, why):
        if why != getattr(self, "_quiet_why", ""):
            self._quiet_why = why
            if why:
                self.emit("log", text=why)

    def _poll_tx_int(self, now):
        self.now_hint = now
        self._js8_tick(now)
        self._qsy_watch_tick(now)
        self._housekeeping(now)
        if self.tx_busy:
            return None
        self._link_watch(now)
        if (self._nn_dirty and now - getattr(self, "_nn_t", -1e9) >= 1.0) or now - getattr(self, "_nn_t", -1e9) > 60:
            self._nn_dirty, self._nn_t = False, now
            self.emit("netnow", rows=self.net_now_rows(now))
        pol, why = self.policy(now) if self.policy else ("ok", "")
        if why != self._last_why:
            self._last_why = why
            if why:
                self.emit("log", text=("NOT TRANSMITTING: " if pol == "block" else "") + why)
            self.emit("txpolicy", policy=pol, why=why)
        if pol == "block":
            if self.has_own_traffic() or self.reply_at is not None or self.await_until is not None:
                self._prompt_once("block:" + why, "tx_blocked", why=why)
            return None
        self._prompted = {k for k in self._prompted if not k.startswith("block:")}
        frames, expect = [], False
        rx_busy = self.rx.busy
        # file fill: our blocks for someone's request (holder), or our own request (requester)
        if self.state == "idle" and self.fill_tx is not None and now >= self.fill_tx[0]:
            due, fr, ch, sid = self.fill_tx
            self.fill_tx = None
            self._frame_sid = sid
            self.last_file_tx = now               # sending file blocks counts for the cooldown
            a = self._render(fr)
            self._tx_off = CH_OFF.get(ch, 0.0)
            return a
        if self.state == "idle" and self.fill is not None and self.fill["stage"] != "ask":
            fr = self._fill_tick(now, rx_busy)
            if fr:
                self._frame_sid = (self.fill or {}).get("sid", 0)
                return self._render(fr)
            return None
        # our turn to offer a file (Get file): right after the requester called it
        ot = self.offer_tx
        if self.state == "idle" and ot is not None and now >= ot["due"]:
            if now > ot["until"]:
                self.offer_tx = None
            elif not self.channel_busy(2) and not self.rxs[2].busy_strong:
                self.offer_tx = None
                sv = self.serve.get(ot["qid"])
                if sv is not None:
                    sv["offered"] = True
                return self._render([(T_FHAVE, 1, 0, 0, 0, ot["pl"].encode())])
        if self.state == "idle" and self.fill is not None and now >= self.fill["until"]:
            fr = self._fill_tick(now, rx_busy)
            if fr:
                self._frame_sid = (self.fill or {}).get("sid", 0)
                return self._render(fr)
        # station identification at the end of a link (97.119(a)), if the operator wants it
        if self.id_pending and not self.cfg.get("id_at_end", True):
            self.id_pending = False
        if self.id_pending and self.state == "idle" and not rx_busy and not self.channel_busy():
            self.id_pending = False
            self.last_id = now
            return self._render([(T_ID, 2, 0, 0, 0, ("%s|ID" % self.mycall).encode())])
        # our check-in position (roll call): narrow signal on our channel
        if self.checkin_at is not None and now >= self.checkin_at:
            self.checkin_at = None
            if self.state != "idle":
                return None
            st = str(self.cfg.get("checkin_text", ""))
            audio = nb_build(self.mycall, st, self.checkin_chan, self.checkin_afc)
            self._expect = False
            self._tx_off = CH_OFF.get(self.checkin_ch, 0.0)       # 2.0.9: channel 1 or 2
            self.tx_busy = True
            self.last_id = now
            self.emit("tx_frame", type="CHECKIN", lvl=0, plen=0)
            self.emit("ptt", on=True)
            return np.concatenate([audio, np.zeros(int(0.04 * FS), np.float32)])
        # our SNR report slot (roll call with sound-off)
        if self.report_at is not None and now >= self.report_at:
            self.report_at = None
            if self.state != "idle":
                return None
            ents = self._report_entries(now)
            audio = nb_build(self.mycall, "", self.checkin_chan, self.checkin_afc,
                             coded=nb_pack_report(self.mycall, ents))
            self.tx_busy = True
            self.last_id = now
            self.emit("tx_frame", type="REPORT", lvl=0, plen=0)
            self.emit("log", text="Sent HFC? answer: %s" % (", ".join("%s %+d (%s)" % (c, round(x), fmt_age(ag))
                                                                      for c, x, ag in ents)
                                                            or "no other stations heard"))
            self.emit("ptt", on=True)
            return np.concatenate([audio, np.zeros(int(0.04 * FS), np.float32)])
        # we are NCS: all slots are over, send the list of who was logged
        # 2.0.8: every check-in position has passed, nobody checked in and the channel stayed quiet:
        # stop here. No waiting for heard lists nobody will send, no second round, nothing transmitted.
        # Anything heard at all (two check-ins on top of each other) and it runs in full, as before.
        if self.rc_active and self.rc_fast:
            fr = self._rc_fast_tick(now)
            if fr:
                return self._render(fr)
        me = getattr(self, "rc_main_end", None)
        if (self.rc_active and me is not None and now >= me and self.rc_round == 0 and not self.rc_heard
                and not self.rc_seen and self.ch_last_busy[2] < self.rc_t0):
            self.rc_main_end = None
            self.rc_active = False
            self.nb = None
            self.emit("log", text="Roll call: nobody checked in - ending it early")
            self.emit("rollcall_done", heard={}, missing=list(self.rc_roster))
            return None
        if self.rc_active and self.nb is None and now >= self.rc_until:
            self.rc_active = False
            calls = list(self.rc_heard.keys())
            new = len(calls) - getattr(self, "rc_count_before", 0)
            # second chance: stations stepped on (two picked the same channel) or that missed the
            # roll call check in again in one more group, right after this list of who was logged
            missing = [c for c in self.rc_roster if c not in self.rc_heard]
            newcomers = [c for c in calls if c not in self.rc_roster]
            # round 0: another group only if someone's missing or new stations used the open
            # positions (they pick at random, so two may have collided); later: only while it helps
            more = self.rc_round < RC_EXTRA_ROUNDS and (
                (missing or newcomers) if self.rc_round == 0 else (new > 0 and (missing or newcomers)))
            if more:
                self.emit("log", text="Logged %d so far; one more group for stations not logged yet (%d of %d)"
                          % (len(calls), self.rc_round + 1, RC_EXTRA_ROUNDS))
            else:
                self.emit("rollcall_done", heard=dict(self.rc_heard),
                          missing=[c for c in self.rc_roster if c not in self.rc_heard])
            # a crowd of newcomers gets two groups (14 channels) to spread out in
            self.rack_groups = 2 if len(newcomers) >= 5 else 1
            flags = ("|R%d,N%d,G00000" % (self.rc_round + 1, self.rack_groups)) if more else ""
            p = ("%s|%s%s" % (self.mycall, ",".join(calls), flags)).encode("utf-8")
            self._rack_more = more
            return self._render([(T_ROLLACK, 1 if len(p) <= 64 else CHECKIN_LEVEL, 0, 0, 0, p)])
        if (self.rc_active or self.checkin_at is not None or self.report_at is not None or self.nb is not None
                or (self.state == "idle" and self._fill_busy(now) and not (self.fill and self.fill["stage"] == "ask"
                                                                           and self.ctrlq))):
            if self.has_own_traffic():
                self._prompt_once("rc", "rc_hold")
            return None    # stay off the air during a roll call
        self._prompted.discard("rc")
        # heard answers to a roll call we missed the start of: when it's over, Call Out so we're heard
        if (self.hidden_rc is not None and now - self.hidden_rc > 2 * NB_GROUP and self.state == "idle"
                and self.cfg.get("callout_after_missed", True) and self.network_on):
            self.hidden_rc = None
            if now - self.last_callout > 300:
                self.cmd_callout(now, why="heard a roll call we missed the start of")
        busy_block = self._busy_wait(now)
        due = [q for q in self.nb_txq if q["at"] <= now]
        if due and self.state == "idle" and not busy_block:
            self.force_tx = False
            q = due[0]
            self.nb_txq.remove(q)
            if q.get("js8"):
                self._after_tx.append(q["js8"])
            self.tx_busy = True
            self.last_id = now
            self.emit("tx_frame", type=q["label"], lvl=0, plen=0)
            self.emit("log", text=q["text"])
            self.emit("ptt", on=True)
            return np.concatenate([q["audio"], np.zeros(int(0.04 * FS), np.float32)])
        elif due and now - due[0]["at"] > 1.0:          # channel busy: try the next period
            due[0]["at"] = now + ((self.period_wait() or JS8_PERIOD) if self.cfg.get("js8_timing", False)
                                  else random.uniform(1.0, 3.0))
        self._rc_js8_tick(now)
        self._net_tick(now)
        # automatic delivery link: everything sent -> disconnect
        if (self.auto_batch is not None and self.state == "connected" and not self.msgq and self.cur is None
                and not self.unacked and not self.want_disc and self.have_wait is None):
            self.want_disc = True
        # 1) our reply turn after the peer finished
        if self.reply_at is not None and now >= self.reply_at:
            # 2.0.4: wait only for something a real frame could be (busy_real): a never-finishing
            # "maybe a frame" (noise, a false header, a frame cut up by network delays) used to hold
            # the answer until the caller had given up
            # While two stations are connecting (our CONACK), no waiting at all: just answer.
            connecting = any(c[0] == T_CONACK for c in self.pending_ctrl)
            if not connecting and self._frame_coming(self.sess_ch):
                if getattr(self, "_hold_t0", None) is None:
                    self._hold_t0 = now
                elif now - self._hold_t0 > FRAME_MAX_S and not getattr(self, "_hold_said", False):
                    self._hold_said = True        # 2.0.4: a held answer explains itself in the log
                    r = self.rx
                    self.emit("log", text="Our answer to %s is waiting: the receiver thinks a frame is arriving "
                                          "(%d possible, the longest needs %.0f s more)" % (
                                              self.peer, len(r.cands),
                                              max([(c.get("need", 0) - r.end) / FS for c in r.cands] or [0])))
                self.reply_at = now + 0.3
            else:
                self.reply_at = None
                self._hold_t0, self._hold_said = None, False
                frames = self._session_turn(now, after_peer=True)
        # 2) peer never answered
        elif self.await_until is not None and now >= self.await_until:
            # 2.0.4: wait only for something that could be a real frame arriving (an answer coming in);
            # a stuck "maybe a frame" that no real frame could be no longer holds a retry
            if self._frame_coming(self.sess_ch):
                self.await_until = now + 1.0
            else:
                self.await_until = None
                if self.state == "disconnecting" and now - self._peer_last > PEER_SILENT_DISC_S:
                    # 2.0.6: nothing heard from it for a while - it has probably gone: one DISC is enough
                    self._link_down("Link ended (nothing heard from %s for %.0f s, so no more DISCs)"
                                    % (self.peer, now - self._peer_last))
                    self.id_pending = True
                    return None
                self.retries += 1
                lim = self.CONNECT_TRIES if self.state == "connecting" else self.MAX_RETRIES
                if self.retries > lim:
                    self._fail_calls = self.retries
                    self._link_down("Link failed (no response from %s %s)" % (
                        self.peer, ("to %d calls" % self.retries) if self.state == "connecting"
                        else ("after %d tries" % self.retries)))
                    self.id_pending = True          # identify at the end of the communication
                    return None
                self.tx_level = max(1, self.tx_level - 1)
                # 2.0.9: goes by how the other station hears us (our data is what may be lost), not how we hear it
                them = self.peer_report[0] if self.peer_report else self.link_snr
                if (self.state == "connected" and self.unacked and self.outstanding and self.retries == 1
                        and not self._polled and (them is None or them >= POLL_MIN_SNR)):
                    # 2.0.1: first silence after DATA on a decent link: a short "are you there?" before
                    # resending it all. If only the answer was lost, the peer just repeats it. On a weak
                    # link the frame itself is the likely loss, so it's resent straight away (no extra turn).
                    self._polled = True
                    self.emit("log", text="No answer from %s - asking if it's still there" % self.peer)
                    seq = next(iter(self.outstanding))
                    self._expect_poll = True
                    return self._render([(T_POLL, 1, 0, seq, 0, b"")])
                self.emit("log", text="No response, retry %d" % self.retries)
                if self.state == "connecting":
                    frames = [self._conreq()]
                elif self.state == "disconnecting":
                    frames = [(T_DISC, 1, 0, 0, 0, ("%s>%s" % (self.mycall, self.peer)).encode())]
                else:
                    frames = self._session_turn(now, after_peer=False)
        # 3) we start something ourselves when the channel is clear
        elif (self.reply_at is None and (now >= self.next_unsolicited or self.force_tx)
              and self.await_until is None and not busy_block):
            r = False
            if self.state == "connecting" and self.retries == 0 and self.await_kind is None:
                frames = [self._conreq()]
                self.await_kind = "conreq"
            elif self.state == "connected" and not self.unacked and (self.msgq or self.cur or self.want_disc
                                                                     or self.pending_ctrl):
                frames = self._session_turn(now, after_peer=False)
            elif (self.state in ("idle",) and self.ctrlq and not r
                  and not (self.ctrlq[0][0] == T_ROLLCALL and now < self.rc_start_at)):
                t, lvl, p = self.ctrlq.popleft()
                frames = [(t, lvl, 0, 0, 0, p)]
                if t == T_FREQ and self.fill is not None and self.fill["stage"] == "ask":
                    # turn 1 starts when the request has gone out
                    self.fill["ask_tx"], self.fill["next_ti"] = True, 0
            elif self.state == "idle" and any(tm[0] <= now for tm in self.timed):
                due = [tm for tm in self.timed if tm[0] <= now]
                for tm in due:
                    self.timed.remove(tm)
                due = [tm for tm in due if now - tm[0] < 60]     # 2.0.9: held too long to be of use
                for tm in due:
                    fr = tm[1]
                    frames.append((fr[0], fr[1], 0, 0, 0, fr[2]))
            elif self.state == "idle" and self.fwdq and not r and self._start_fwd(now):
                frames = [self._conreq()]
                self.await_kind = "conreq"
            elif self.state == "connected":
                idle_min = float(self.cfg.get("idle_disc_min", 15) or 0)
                if idle_min and now - self.last_activity > idle_min * 60 and self.last_activity:
                    self.want_disc = True
                    frames = self._session_turn(now, after_peer=False)
            if frames:
                self.next_unsolicited = now + random.uniform(0.5, 1.5)
        if not frames:
            return None
        self.force_tx = False
        return self._render(frames)

    def _link_watch(self, now):
        """2.0.6: say what a link is waiting for, and end one the other station has left."""
        if self.state != "connected" or self.reply_at is not None:
            return
        u = self._unconf
        if u is not None and u["repeats"] >= 1 and now - u["t"] > UNCONF_S:
            self._half_open("%s called again after our answer, then went quiet" % self.peer, now)
            return
        rx_part = any(m.get("cov") and m["cov"].count(1) for m in self.rx_msgs.values())
        if not (self.unacked or self.cur is not None or self.have_wait is not None or rx_part) or self.want_disc:
            return
        heard = now - self._peer_last
        quiet = now - max(self._peer_last, self._our_tx_end)
        if heard > QUIET_LINK_S and not self.unacked and self.await_until is None:
            self.emit("log", text="Nothing heard from %s for %d min - ending the link" % (self.peer, heard // 60))
            self.want_disc = True
            self.next_unsolicited = now
            return
        if quiet > 30 and now - self._wait_said > 30:
            self._wait_said = now
            self.emit("log", text="Waiting for %s: nothing heard for %.0f s" % (self.peer, heard))

    def _busy_wait(self, now):
        """Listen before talk, for anything of our own we'd start now. 2.0.9: if the operator just pressed a
        button, ask right away (Transmit anyway / Keep waiting); otherwise after 60 s, as before. The log says
        what we're waiting for. 'Transmit anyway' (force_tx) skips the wait once."""
        why = None if self.force_tx else self._busy_why(now)
        if why is None:
            if "busy" in self._prompted:
                self.emit("busy_clear")
            self.busy_since = self._busy_said = None
            self._prompted.discard("busy")
            return False
        if self.has_own_traffic() and (self.state != "idle" or self.ctrlq or self.nb_txq or self._fwd_ready(now)):
            if self.busy_since is None:
                self.busy_since = now
            waited = now - self.busy_since
            if self._busy_said != why and waited >= (3.0 if self._in_link() else 1.0):
                self._busy_said = why
                self.emit("log", text="Waiting: %s" % why)
            pressed = now - self._op_press < 10.0 and waited >= 0.5
            if (pressed or waited > 60) and not self._in_link():
                self._prompt_once("busy", "busy_wait", secs=int(waited), why=why)
        return True

    def _fwd_ready(self, now):
        return any(i["not_before"] <= now and not i.get("lim_why") for i in self.fwdq)

    def _render(self, frames, now=None):
        now = self.now_hint if now is None else now
        expect = any(f[0] in (T_DATA, T_CONREQ, T_DISC, T_POLL) for f in frames)
        self._expect = expect
        if frames and frames[0][0] == T_ROLLCALL and self.rc_pending:
            self._rc_sending = self.rc_pending
            self.rc_pending = None
            # fill in G: from the end of this frame to the next JS8 period (at least ROLLCALL_GAP)
            t, lvl, fl, sq, ax, p = frames[0]
            L = len(build_frame(t, lvl, fl, 0, sq, ax, p)) / FS + 0.04 + float(self.cfg.get("txdelay", 0.15))
            end_wall = self.wall() + L
            if (self.rc_timing() and len(self._rc_sending) < 4) or self.cfg.get("js8_timing", False):
                t0_wall = math.ceil((end_wall + ROLLCALL_GAP) / JS8_PERIOD) * JS8_PERIOD
            else:
                t0_wall = end_wall + ROLLCALL_GAP
            self.rc_gap = t0_wall - end_wall
            frames[0] = (t, lvl, fl, sq, ax, p.replace(b"G00000", b"G%05d" % int(self.rc_gap * 1000)))
        if frames and frames[0][0] == T_ROLLACK and b"G00000" in frames[0][5]:
            t, lvl, fl, sq, ax, p = frames[0]
            L = len(build_frame(t, lvl, fl, 0, sq, ax, p)) / FS + 0.04 + float(self.cfg.get("txdelay", 0.15))
            end_wall = self.wall() + L
            t0_wall = (math.ceil((end_wall + ROLLCALL_GAP) / JS8_PERIOD) * JS8_PERIOD
                       if ((self.rc_timing() and not self.rc_fast) or self.cfg.get("js8_timing", False))
                       else end_wall + ROLLCALL_GAP)
            self.rack_gap = t0_wall - end_wall
            frames[0] = (t, lvl, fl, sq, ax, p.replace(b"G00000", b"G%05d" % int(self.rack_gap * 1000)))
        # station ID (FCC 97.119) while connected - interval chosen by the operator (0 = off)
        idm = float(self.cfg.get("id_interval_min", 10) or 0)
        if is_canada(self.cfg) and (idm <= 0 or idm > 30):
            idm = 30.0                 # RBR-4 s.9: call sign at least every 30 min during an exchange
        if idm > 0 and self.state in ("connected", "disconnecting") and now - self.last_id > idm * 60 - 30:
            frames.append((T_ID, 2, 0, 0, 0, ("%s|ID" % self.mycall).encode()))
        if any(f[0] in (T_CONREQ, T_CONACK, T_DISC, T_DISCACK, T_ROLLCALL, T_CHECKIN, T_ROLLACK, T_ID, T_UNPROTO,
                        T_FIND, T_FOUND)
               for f in frames):
            self.last_id = now
        self._tx_off = 0.0
        if self.state != "idle" and any(fr[0] in SESSION_TYPES for fr in frames):
            if self.state == "connecting" and any(fr[0] == T_CONREQ for fr in frames):
                self._pick_session_channel(now)
            self._tx_off = CH_OFF.get(self.sess_ch, 0.0)
        audio = []
        gap = np.zeros(int(0.04 * FS), np.float32)
        rep = self._my_report(now)
        for i, (t, lvl, flags, seq, aux, p) in enumerate(frames):
            if i < len(frames) - 1:
                flags |= F_FOLLOW
            if t in REPORT_TYPES and not aux:
                aux = snr_byte(rep if t != T_CONREQ else self._heard_report(now))
            sid = self.sid if t not in (T_ROLLCALL, T_CHECKIN, T_ROLLACK, T_UNPROTO, T_FIND, T_FOUND,
                                        T_FREQ, T_FHAVE) else 0
            if t in (T_FILL, T_FDATA, T_FNEXT):
                sid = self._frame_sid
            audio.append(build_frame(t, lvl, flags, sid, seq, aux, p))
            audio.append(gap)
            self.emit("tx_frame", type=TNAMES[t], lvl=lvl, plen=len(p), seq=seq,
                      peer=self.peer if sid and sid == self.sid else None)
        self.tx_busy = True
        self.emit("ptt", on=True)
        return np.concatenate(audio)

    def cmd_note_version(self, call, ver):
        if call and call != "N0CALL" and re.match(r"\d+\.\d+", ver or ""):
            self._note_version(call, ver)

    def _note_version(self, call, ver):
        """2.0.8: one log line per station (until its version changes) when it runs another version than
        ours. ver None = it didn't say, so it's older than 2.0.8."""
        call = valid_call(call or "")
        if not call or call == self.mycall:
            return
        said = self.ver_said = getattr(self, "ver_said", {})
        if said.get(call) == (ver or "old"):
            return
        said[call] = ver or "old"
        if ver is None:
            self.emit("log", text="%s runs an older HF Courier (before 2.0.8); we run %s. Use the same version on "
                                  "both if something doesn't work." % (call, ver_num(VERSION)))
        elif ver_num(ver) != ver_num(VERSION):
            self.emit("log", text="%s runs HF Courier %s; we run %s. Use the same version on both if something "
                                  "doesn't work." % (call, ver_num(ver), ver_num(VERSION)))

    def _conreq(self):
        return (T_CONREQ, 1, 0, 0, 0, ("%s>%s" % (self.mycall, self.peer)).encode())

    def _my_report(self, now):
        """2.0.6: how we hear the other station now (for the signal report in our frames)."""
        if self.peer and self.link_snr is not None and now - self._peer_last < 600:
            return self.link_snr
        return None

    def _heard_report(self, now):
        """For a call: how we last heard the station we're calling (Stations heard, last 10 min)."""
        h = self.heard.get(self.peer) if self.peer else None
        return h[1] if h and now - h[0] < 600 and getattr(self, "heard_src", {}).get(self.peer, "HFC") == "HFC" else None

    def two_way(self):
        """2.0.6: the weaker direction of this link: how we hear it and how it says it hears us."""
        a = self.link_snr
        b = self.peer_report[0] if self.peer_report else None
        vals = [v for v in (a, b) if v is not None]
        return min(vals) if vals else None

    def tx_done(self, now):
        self._our_tx_end = now
        w = getattr(self, "_qsy_watch", None)
        if w and w.get("own"):
            self._qsy_watch = None
            self.emit("qsy_sent", confirmed=True)
        self.tx_busy = False
        self.tx_span = None
        fl0 = self.fill
        if fl0 is not None and fl0.get("stage") == "ask" and fl0.get("ask_tx"):
            fl0["ask_tx"] = False               # our request / "next" has gone out: that turn starts now
            fl0["ti"] = fl0.get("next_ti", 0)
            fl0["turn_t0"] = now
            fl0["turn"] = dict(busy=False, got=False, quiet=None)
        if self._tx_start is not None:
            self.tx_log.append((self._tx_start, now))
            self._tx_start = None
        fl = self.fill
        if fl is not None and fl.get("tx_wait"):
            fl["tx_wait"] = False
            fl["wait_until"] = now + 0.6 + fl.get("air", 10.0) + 6.0
        for r in self.rxs.values():
            r.reset()
        self.last_activity = now if self.state != "idle" else self.last_activity
        self.emit("ptt", on=False)
        if self.state == "closing":
            self._link_down("Disconnected by %s" % self.peer)
            return
        if getattr(self, "_expect", False):
            self.await_until = now + float(self.cfg.get("resp_timeout", 5.0))
        self._expect = False
        if getattr(self, "_rack_more", False):
            self._rack_more = False
            self.rc_round += 1
            self.rc_count_before = len(self.rc_heard)
            self.rc_active = True
            t0 = now + getattr(self, "rack_gap", ROLLCALL_GAP)
            ng = getattr(self, "rack_groups", 1)
            if self.rc_fast:
                self.rc_clash = 0
                self._nb_start(t0, ng, self.mycall, is_ncs=True, glen=RC_FAST_LEN, chans=self._rc_chans(self.rc_fast))
                self.rc_until = t0 + (ng - 1) * NB_GROUP + RC_FAST_LEN + 0.1
            else:
                self._nb_start(t0, ng, self.mycall, is_ncs=True)
                self.rc_until = t0 + ng * NB_GROUP + 1.0
        rc = getattr(self, "_rc_sending", None)
        if rc and len(rc) == 4:                      # 2.0.9: fast roll call: one group, everyone at once
            self._rc_sending = None
            self.rc_roster, _, _, self.rc_fast = rc
            self.rc_active = True
            self.rc_seen = set()
            self.rc_t0 = now + self.rc_gap
            self.rc_main_end = None
            self.rc_round = 0
            self._nb_start(self.rc_t0, 1, self.mycall, is_ncs=True, glen=RC_FAST_LEN, chans=self._rc_chans(self.rc_fast))
            self.rc_until = self.rc_t0 + RC_FAST_LEN + 0.1
        elif rc:
            self.rc_fast = 0
            self._rc_sending = None
            roster, nopen, reports = rc
            self.rc_roster = roster
            self.rc_active = True
            groups = math.ceil((len(roster) + nopen) / NB_CHANNELS) * (2 if reports else 1)
            t0 = now + self.rc_gap
            self.rc_seen = set()
            self._nb_start(t0, groups, self.mycall, is_ncs=True)
            self.rc_until = t0 + groups * NB_GROUP + 1.0
            self.rc_t0 = t0
            self.rc_main_end = t0 + (groups // 2 if reports else groups) * NB_GROUP + 1.0
            self.rc_round = 0
            self.rc_count_before = 0
        while self._after_tx and not self.rc_active:     # 2.0.9: the JS8 copy of what we just sent
            text = self._after_tx.pop(0)
            if self.js8_ok():
                self.js8_send(text, now)


# ------------------------------------------------------------------ JS8Call
HFL_CMDS = ("HFC?", "HFC", "HC20", "HC30", "HC31", "HC40", "HC41")
# 2.0.0: HFLink is now HF Courier. Stations still running an HFLink copy send the old words;
# they're understood (never sent) for now, so nobody is cut off while the group updates.
OLD_CMDS = {"HFL?": "HFC?", "HFL": "HFC", "HL20": "HC20", "HL30": "HC30", "HL31": "HC31",
            "HL40": "HC40", "HL41": "HC41", "HL51": "HC51"}


def new_cmds(words):
    """Old HFLink command words turned into today's HF Courier ones."""
    return [OLD_CMDS.get(w, w) for w in words]


YESNO_KEYS = ("show_tips", "upd_auto", "wf_marks", "test_log", "wl_on", "auto_checkin", "low_power", "rc_reports", "id_at_end", "js8_enabled", "auto_hfl", "js8_timing",
              "ask_callout_qsy", "callout_after_missed", "share_files", "auto_pickup",
              "js8_channels", "slow_pc", "fldigi_on", "flmsg_copy", "arbiter_on")


# A window opened from the Virtual Net is simulation only: it can never reach a radio.
# The simulator sets SIM_LOCK (and sim_lock in that window's settings); every path to a
# sound card, flrig, a serial port or JS8Call checks it.
SIM_LOCK = False
SIM_LOCKED_KEYS = ("audio_mode", "in_dev", "out_dev", "rate", "ptt", "flrig_host", "flrig_port", "port",
                   "txdelay", "freq_unknown", "js8_enabled", "js8_port", "net_snr", "net_peers",
                   "net_port")


def sim_locked(cfg=None):
    return bool(SIM_LOCK or (cfg or {}).get("sim_lock"))


QID_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"     # no 0/O, 1/I


# ---------------------------------------------------------------- FLMSG (1.9.7)
# Written from FLMSG's published wrap format (no FLMSG code). A wrapped form is
# [WRAP:beg][WRAP:lf][WRAP:fn NAME]TEXT[WRAP:chksum XXXX][WRAP:end]; XXXX = CRC-16 (MODBUS form)
# of "[WRAP:fn NAME]" + TEXT. Checked against FLMSG's published examples (test_flmsg.py).
import difflib
import re
import itertools
FLMSG_EXT = (".k2s", ".213", ".m2s", ".b2s", ".203", ".205", ".206", ".309", ".214", ".216",
             ".csv2s", ".p2s", ".rg", ".arl", ".hics", ".mars", ".wx", ".iaru", ".f2s", ".c2s", ".t2s",
             ".r2s", ".s2s", ".d2s", ".e2s", ".wrap")


def is_flmsg(name, data=b""):
    n = str(name).lower()
    return n.endswith(FLMSG_EXT) or bytes(data[:7]) == b"<flmsg>"


def wrap_crc(data):
    c = 0xFFFF
    for b in data.encode("latin-1", "replace") if isinstance(data, str) else data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return "%04X" % c


def make_wrap(name, text, crlf=False):
    fn = "[WRAP:fn %s]" % name
    return "[WRAP:beg][WRAP:%s]%s%s[WRAP:chksum %s][WRAP:end]" % (
        "crlf" if crlf else "lf", fn, text, wrap_crc(fn + text))


WRAP_RE = re.compile(r"\[WRAP:beg\](?:\[WRAP:(lf|crlf)\])?\[WRAP:fn ([^\]]*)\](.*?)\[WRAP:chksum ([0-9A-Fa-f]{4})\]\[WRAP:end\]",
                     re.S)


def find_wraps(text):
    """All wrapped forms in received text: [(name, body, checksum_sent, ok)]."""
    out = []
    for m in WRAP_RE.finditer(text):
        name, body, chk = m.group(2), m.group(3), m.group(4).upper()
        out.append((name, body, chk, wrap_crc("[WRAP:fn %s]" % name + body) == chk))
    return out


def _vote(copies):
    """Character vote across copies aligned to the longest one (handles dropped/extra characters)."""
    base = max(copies, key=len)
    cols = [dict() for _ in range(len(base) + 1)]           # votes per base position ('' = deletion)
    for c in copies:
        sm = difflib.SequenceMatcher(None, base, c, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                for k in range(i2 - i1):
                    cols[i1 + k][base[i1 + k]] = cols[i1 + k].get(base[i1 + k], 0) + 1
            elif op == "replace" and i2 - i1 == j2 - j1:
                for k in range(i2 - i1):
                    cols[i1 + k][c[j1 + k]] = cols[i1 + k].get(c[j1 + k], 0) + 1
            elif op in ("delete", "replace"):
                for k in range(i1, i2):
                    cols[k][""] = cols[k].get("", 0) + 1
    out, alts = [], []
    for k in range(len(base)):
        v = sorted(cols[k].items(), key=lambda kv: -kv[1])
        out.append(v[0][0] if v else base[k])
        alts.append([x for x, _ in v])
    return out, alts


def combine(name, chk, bodies, max_tries=4096):
    """Rebuild a form whose checksum is known from several damaged copies. Returns body or None."""
    fn = "[WRAP:fn %s]" % name
    for b in bodies:
        if wrap_crc(fn + b) == chk:
            return b
    if len(bodies) < 2:
        return None
    best, alts = _vote(bodies)
    if wrap_crc(fn + "".join(best)) == chk:
        return "".join(best)
    # positions where copies disagree: try the other choices until the checksum matches
    unsure = [k for k, a in enumerate(alts) if len(a) > 1][:12]
    tries = 0
    for r in range(1, len(unsure) + 1):
        for pos in itertools.combinations(unsure, r):
            for pick in itertools.product(*[alts[k][1:] for k in pos]):
                tries += 1
                if tries > max_tries:
                    return None
                t = list(best)
                for k, ch in zip(pos, pick):
                    t[k] = ch
                if wrap_crc(fn + "".join(t)) == chk:
                    return "".join(t)
    return None


FLDIGI_LINK_ENABLED = False     # 1.9.12: off - it could freeze fldigi (the port is shared)


class FldigiLink:
    """fldigi, receive only: reads what fldigi has copied through its XML-RPC port (7362) and
    never changes fldigi's settings. Reading is
    done in a background thread; the engine picks up new text with take()."""

    def __init__(self, host="127.0.0.1", port=7362):
        import threading
        self.url = "http://%s:%d/RPC2" % (host, int(port))
        self.connected = False
        self.q = deque()
        self.stop = False
        self.pos = None
        threading.Thread(target=self._run, daemon=True).start()

    def _text(self, v):
        if hasattr(v, "data"):
            v = v.data
        if isinstance(v, bytes):
            return v.decode("utf-8", "replace")
        return str(v)

    def _run(self):
        import xmlrpc.client
        srv = None
        while not self.stop:
            try:
                if srv is None:
                    srv = xmlrpc.client.ServerProxy(self.url, allow_none=True)
                n = int(srv.text.get_rx_length())
                if self.pos is None or n < self.pos:      # first contact, or fldigi's RX pane cleared
                    self.pos = n
                if n > self.pos:
                    self.q.append(self._text(srv.text.get_rx(self.pos, n - self.pos)))
                    self.pos = n
                self.connected = True
            except Exception:
                self.connected = False
                srv = None
                time.sleep(5.0)
            time.sleep(0.5)

    def take(self):
        out = []
        while self.q:
            out.append(self.q.popleft())
        return "".join(out)


class JS8Link:
    """Talks to JS8Call's API (TCP, one JSON object per line; JS8Call: Settings > Reporting >
    'Enable TCP Server API' and 'Accept TCP Requests'). HF Courier sends its published HFC/HC
    commands as ordinary JS8 messages and reads every directed message JS8Call decodes.
    JS8Call does its own transmitting and timing; HF Courier never needs the clock to decode."""

    def __init__(self, cfg, log=print):
        self.cfg, self.log = cfg, log
        self.connected = False
        self.callsign = None
        self.ptt = False
        self.tx_starts = self.tx_ends = 0   # 2.0.4: JS8Call's key-ups, so HF Courier knows when a message aired
        self.inbox = deque()
        self.spots = deque()               # 1.9.14: RX.SPOT (heard stations)
        self.act = {}                 # band activity being put together, per audio offset
        self.sock = None
        self.refusing = False         # 2.0.10: JS8Call accepts us and hangs up again
        self._closing = False
        self._lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    STAY_S = 20.0                     # connected this long = a good connection
    WAITS = (5, 10, 30)               # seconds to wait after the 1st, 2nd, 3rd... quick drop

    def _rest(self, secs):
        """Wait, but stop at once when HF Courier closes. True = go on."""
        t = time.monotonic() + secs
        while time.monotonic() < t:
            if self._closing:
                return False
            time.sleep(0.2)
        return not self._closing

    def _run(self):
        import socket
        if sim_locked(self.cfg):
            return
        host = str(self.cfg.get("js8_host", "127.0.0.1") or "127.0.0.1")
        port = int(self.cfg.get("js8_port", 2442) or 2442)
        warned = False
        quick = 0                     # drops in a row soon after connecting
        while not self._closing:
            try:
                sk = socket.create_connection((host, port), timeout=3)
            except OSError:
                self.refusing, quick = False, 0
                if not warned:
                    self.log("JS8Call not found at %s:%d - HF Courier uses its own narrow channels. (In JS8Call: "
                             "Settings > Reporting > enable the TCP Server API.) Will keep looking." % (host, port))
                    warned = True
                if not self._rest(10):
                    return
                continue
            sk.settimeout(1.0)
            t0 = time.monotonic()
            said = False

            def up():
                self.connected, self.refusing = True, False
                self.log("JS8Call connected (%s:%d): %s"
                         % (host, port, "roll calls, Call Outs and Find go out on our own modem first, then through "
                            "JS8Call" if self.cfg.get("js8_enabled", True) else
                            "listening to it only (sending through it is off in Settings > JS8Call)"))
            self.sock, warned = sk, False
            if not quick:
                up()
                said = True
            self._raw({"type": "STATION.GET_CALLSIGN", "value": "", "params": {}})
            buf = b""
            while not self._closing:
                if not said and time.monotonic() - t0 > self.STAY_S:
                    up()                              # 2.0.10: it holds now: say so, once
                    said, quick = True, 0
                try:
                    chunk = sk.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if line.strip():
                            try:
                                self._handle(json.loads(line.decode("utf-8", "replace")))
                            except ValueError:
                                pass
                except socket.timeout:
                    continue
                except OSError:
                    break
            self.connected = False
            self.ptt = False
            try:
                sk.close()
            except OSError:
                pass
            if self._closing:
                return
            # 2.0.10: never reconnect at once. JS8Call hangs up right away when it has all the connections it
            # allows; HF Courier used to come back thousands of times a second and froze.
            if time.monotonic() - t0 > self.STAY_S:
                quick = 0
                self.log("JS8Call disconnected - back to HF Courier's own narrow channels")
                wait = 2
            else:
                quick += 1
                wait = self.WAITS[min(quick, len(self.WAITS)) - 1]
                if quick == 1:
                    self.log("JS8Call hung up right after we connected - trying again, more slowly each time")
                elif quick == 3:
                    self.refusing = True
                    self.log("JS8Call is turning us away. In JS8Call: Settings > Reporting > raise TCP Max Connections "
                             "(10 works well), then restart JS8Call. HF Courier tries again every 30 seconds.")
            if not self._rest(wait):
                return

    def _handle(self, o):
        t = o.get("type", "")
        p = o.get("params") or {}
        if t == "RIG.PTT":
            v = o.get("value")
            was = self.ptt
            self.ptt = bool(p.get("PTT")) if "PTT" in p else str(v).lower() in ("on", "true", "1")
            if self.ptt and not was:
                self.tx_starts += 1
            elif was and not self.ptt:
                self.tx_ends += 1
        elif t == "STATION.CALLSIGN":
            self.callsign = str(o.get("value") or "").upper()
            mine = str(self.cfg.get("call", "")).upper()
            if self.callsign and mine and self.callsign != mine:
                self.log("WARNING: JS8Call's callsign is %s but HF Courier's is %s" % (self.callsign, mine))
        elif t == "RX.DIRECTED":
            self.inbox.append(dict(frm=p.get("FROM", ""), to=p.get("TO", ""),
                                   text=p.get("TEXT") or o.get("value") or "", snr=p.get("SNR", 0),
                                   dial=p.get("DIAL"), offset=p.get("OFFSET")))
        elif t == "RX.SPOT":
            # 1.9.14: a station JS8Call heard (for the JS8 relay window only)
            c = p.get("CALL") or o.get("value") or ""
            if c:
                self.spots.append(dict(frm=str(c).upper(), snr=p.get("SNR", 0), offset=p.get("OFFSET")))
        elif t == "RX.ACTIVITY":
            # undirected messages ('W7ABC: HFC?') only arrive as band activity, one frame at a time:
            # put the frames together per audio offset until the end-of-message mark
            self._activity(p, str(o.get("value") or ""))
        self._flush_activity()

    def _activity(self, p, text):
        try:
            off = int(round(float(p.get("OFFSET") or 0) / 20.0))
        except (TypeError, ValueError):
            off = 0
        now = time.monotonic()
        a = self.act.get(off)
        if a is None or now - a["t"] > 45:
            a = self.act[off] = dict(text="", t=now, snr=p.get("SNR", 0), dial=p.get("DIAL"), offset=p.get("OFFSET"))
        a["text"] += text
        a["t"] = now
        if "\u2662" in text:
            self._activity_done(off)

    def _activity_done(self, off):
        a = self.act.pop(off, None)
        if not a:
            return
        txt = a["text"].replace("\u2662", " ").strip()
        if ":" in txt[:16] and valid_call(txt.split(":", 1)[0].strip()):
            self.inbox.append(dict(frm=txt.split(":", 1)[0].strip(), to="", text=txt, snr=a["snr"],
                                   dial=a["dial"], offset=a["offset"]))

    def _flush_activity(self):
        now = time.monotonic()
        for off in [k for k, a in self.act.items() if now - a["t"] > 20]:
            self._activity_done(off)

    def _raw(self, obj):
        with self._lock:
            if self.sock is None:
                return False
            try:
                self.sock.sendall((json.dumps(obj) + "\n").encode("utf-8"))
                return True
            except OSError:
                return False

    def send(self, text):
        """Queue a message for JS8Call's next transmit period."""
        return self._raw({"type": "TX.SEND_MESSAGE", "value": text,
                          "params": {"_ID": int(time.time() * 1000)}})

    def close(self):
        self._closing = True
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass


def parse_js8_entries(args, now_wall=None):
    """'CALL SNR HHMM ...' -> [(call, snr, seconds ago)]."""
    now_wall = time.time() if now_wall is None else now_wall
    out = []
    for i in range(0, len(args) - 2, 3):
        c, sn, hm = args[i], args[i + 1], args[i + 2]
        c = valid_call(c)
        try:
            snr = float(sn)
            hh, mm = int(hm[:2]), int(hm[2:4])
        except (ValueError, IndexError):
            continue
        if not c:
            continue
        g = time.gmtime(now_wall)
        t = calendar.timegm((g.tm_year, g.tm_mon, g.tm_mday, hh, mm, 0, 0, 0, 0))
        if t > now_wall + 120:
            t -= 86400
        out.append((c, snr, max(0.0, now_wall - t)))
    return out


# ------------------------------------------------------------------ PTT
def _flrig_proxy(cfg, timeout=4.0):
    """XML-RPC proxy to flrig with a time limit on every call (flrig may be busy
    serving several programs; HF Courier must never hang waiting for it)."""
    import xmlrpc.client

    class T(xmlrpc.client.Transport):
        def make_connection(self, host):
            c = super().make_connection(host)
            c.timeout = timeout
            return c
    url = "http://%s:%s/RPC2" % (cfg.get("flrig_host", "127.0.0.1"), cfg.get("flrig_port", 12345))
    return xmlrpc.client.ServerProxy(url, transport=T(), allow_none=True)


def flrig_probe(cfg, timeout=4.0):
    """Return (proxy, rig name) if flrig answers, else (None, None)."""
    p = _flrig_proxy(cfg, timeout)
    try:
        return p, str(p.rig.get_xcvr())
    except Exception:
        return None, None


def flrig_running():
    """True if a flrig program is running on this computer (answering or not)."""
    import subprocess
    try:
        if sys.platform == "win32":
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq flrig.exe", "/NH"], capture_output=True,
                                 text=True, timeout=10, creationflags=0x08000000).stdout
            return "flrig.exe" in out.lower()
        return subprocess.run(["pgrep", "-ix", "flrig"], capture_output=True, timeout=10).returncode == 0
    except Exception:
        return True          # can't tell: assume it is, never risk a second copy


def flrig_info(proxy):
    """Radio name, dial frequency (Hz) and mode from flrig, as far as it reports them."""
    info = {}
    for key, call in (("rig", "get_xcvr"), ("freq", "get_vfo"), ("mode", "get_mode")):
        try:
            info[key] = getattr(proxy.rig, call)()
        except Exception:
            info[key] = None
    return info


def find_flrig():
    """Path of the flrig program on this computer, or None."""
    import glob
    import shutil
    if sys.platform == "win32":
        hits = []
        for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            hits += glob.glob(os.path.join(os.environ.get(v, ""), "flrig*", "flrig.exe"))
        return sorted(hits)[-1] if hits else None
    if sys.platform == "darwin":
        hits = glob.glob("/Applications/flrig*.app")
        return sorted(hits)[-1] if hits else None
    return shutil.which("flrig")


_flrig_started = [False]


def start_flrig(cfg, log=print, wait=25):
    """Connect to flrig. Starts it ONLY if no copy of flrig is running at all,
    and at most once per HF Courier session. Returns (proxy, name) or (None, None)."""
    if sim_locked(cfg):
        return None, None
    p, name = flrig_probe(cfg)
    if p:
        return p, name
    if cfg.get("flrig_host", "127.0.0.1") not in ("127.0.0.1", "localhost") or not cfg.get("flrig_autostart", True):
        return None, None
    if flrig_running():
        log("flrig is running but busy; waiting for it to answer...")
        t0 = time.time()
        while time.time() - t0 < wait:
            p, name = flrig_probe(cfg, timeout=6.0)
            if p:
                return p, name
            time.sleep(1)
        log("flrig is running but not answering on port %s." % cfg.get("flrig_port", 12345))
        return None, None
    if _flrig_started[0]:
        return None, None
    path = cfg.get("flrig_path") or find_flrig()
    if not path:
        log("flrig is not running and was not found on this computer.")
        return None, None
    import subprocess
    try:
        if sys.platform == "darwin" and path.endswith(".app"):
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen([path], cwd=os.path.dirname(path) or None)
        _flrig_started[0] = True
        log("Started flrig: %s" % path)
    except Exception as e:
        log("Could not start flrig (%s): %s" % (path, e))
        return None, None
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(1)
        p, name = flrig_probe(cfg)
        if p:
            return p, name
    log("flrig was started but is not answering yet (is its radio connected?)")
    return None, None


def _fmt_freq(f):
    try:
        return "%.3f kHz" % (float(f) / 1000)
    except (TypeError, ValueError):
        return ""


def mode_warning(mode):
    """HF Courier needs upper sideband (USB / USB-D / DATA-U / PKT-U)."""
    if not mode:
        return None
    m = str(mode).upper()
    if "LSB" in m or m.endswith("-L") or m in ("CW", "CW-R", "AM", "FM", "WFM", "RTTY", "RTTY-R"):
        return "radio is in %s mode - set it to USB / DATA-U (USB-D) for HF Courier" % mode
    return None


SERIAL_BY_ID = "/dev/serial/by-id"


def port_id(port):
    """2.0.10, Linux: the lasting name of a USB serial port (/dev/serial/by-id/...). /dev/ttyUSB0 and ttyUSB1
    can change places at every start or replug. None when there is none (Windows, Mac, built-in ports)."""
    if not sys.platform.startswith("linux") or not port or not os.path.isdir(SERIAL_BY_ID):
        return None
    try:
        real = os.path.realpath(port)
        for n in sorted(os.listdir(SERIAL_BY_ID)):
            p = os.path.join(SERIAL_BY_ID, n)
            if os.path.exists(p) and os.path.realpath(p) == real:
                return p
    except OSError:
        pass
    return None


def ptt_port(cfg, log=print):
    """2.0.10: the serial port that keys the radio, found again by its lasting name if Linux renumbered it."""
    port = cfg.get("port") or ""
    pid = cfg.get("port_id") or ""
    if pid and cfg.get("port_was") == port:
        if os.path.exists(pid):
            now = os.path.realpath(pid)
            if now != os.path.realpath(port):
                log("PTT port: the same USB device is now %s (was %s)" % (now, port))
                cfg["port"] = cfg["port_was"] = now
            return now
        return port
    pid = port_id(port) if os.path.exists(port) else None      # new, or changed by hand: remember which device it is
    cfg["port_id"], cfg["port_was"] = pid or "", port
    return port


def port_from_source(cfg, line, log=print):
    """2.0.10, Linux: the saved port is gone, but the program its setting was copied from knows the new one."""
    port = cfg.get("port") or ""
    if not sys.platform.startswith("linux") or not port or os.path.exists(port) or os.path.exists(
            cfg.get("port_id") or "/nowhere"):
        return
    for d in detect_station_setup():
        if d["source"] == cfg.get("ptt_from") and d["ptt"] == line and d["port"] and os.path.exists(d["port"]):
            log("PTT port: %s is gone; %s uses %s now, so HF Courier does too" % (port, d["source"], d["port"]))
            cfg["port"] = d["port"]
            return
    log("WARNING: PTT port %s is gone (unplugged or renumbered). Settings > Radio & Audio: enter the new one if the radio "
        "doesn't key." % port)


def old_flrig(proxy):
    """2.0.10: flrig's version if it's older than 2.0.10 (2.0.05 left a radio stuck in transmit), else None."""
    try:
        v = str(proxy.main.get_version())
        n = tuple(int(x) for x in re.findall(r"\d+", v)[:3])
    except Exception:
        return None
    return v if n and n < (2, 0, 10) else None


def open_serial_quiet(port):
    """Open a serial port WITHOUT raising RTS/DTR (many interfaces key the radio on RTS/DTR)."""
    import serial
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = 9600
    ser.rts = False
    ser.dtr = False
    ser.open()
    ser.rts = False
    ser.dtr = False
    return ser


# ------------------------------------------------------------------ copy the station's existing setup
def _ini_values(path, keys):
    out = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if k in keys and v and k not in out:
                    out[k] = v.strip().strip('"')
    except OSError:
        pass
    return out


def detect_station_setup():
    """Read how the station's other digital-mode programs (WSJT-X, JS8Call, fldigi) are set up:
    which sound card goes to the radio and how they key it. Nothing is changed in them.
    Returns a list of dicts: source, in_name, out_name, ptt (flrig/VOX/RTS/DTR/CAT), port."""
    home = os.path.expanduser("~")
    la = os.environ.get("LOCALAPPDATA", "")
    if sys.platform == "win32":
        inis = [("JS8Call", os.path.join(la, "JS8Call", "JS8Call.ini")),
                ("WSJT-X", os.path.join(la, "WSJT-X", "WSJT-X.ini"))]
        fld = os.path.join(home, "fldigi.files", "fldigi_def.xml")
    elif sys.platform == "darwin":
        inis = [("JS8Call", os.path.join(home, "Library", "Preferences", "JS8Call.ini")),
                ("WSJT-X", os.path.join(home, "Library", "Preferences", "WSJT-X.ini"))]
        fld = os.path.join(home, ".fldigi", "fldigi_def.xml")
    else:
        inis = [("JS8Call", os.path.join(home, ".config", "JS8Call.ini")),
                ("WSJT-X", os.path.join(home, ".config", "WSJT-X.ini"))]
        fld = os.path.join(home, ".fldigi", "fldigi_def.xml")
    found = []
    for src, path in inis:
        v = _ini_values(path, ("SoundInName", "SoundOutName", "PTTMethod", "PTTport", "Rig"))
        if not v:
            continue
        pm = v.get("PTTMethod", "").upper()
        rig = v.get("Rig", "").upper()
        if "VOX" in pm:
            ptt = "VOX"
        elif "RTS" in pm:
            ptt = "RTS"
        elif "DTR" in pm:
            ptt = "DTR"
        elif "CAT" in pm and "FLRIG" in rig:
            ptt = "flrig"
        elif "CAT" in pm:
            ptt = "CAT"
        else:
            ptt = None
        found.append(dict(source=src, file=path, in_name=v.get("SoundInName"), out_name=v.get("SoundOutName"),
                          ptt=ptt, port=v.get("PTTport") if ptt in ("RTS", "DTR") else None,
                          mtime=os.path.getmtime(path)))
    try:
        import re
        x = open(fld, encoding="utf-8", errors="replace").read()

        def tag(t):
            m = re.search(r"<%s>(.*?)</%s>" % (t, t), x, re.S | re.I)
            return m.group(1).strip() if m else None
        found.append(dict(source="fldigi", file=fld, in_name=tag("PORTINDEVICE"), out_name=tag("PORTOUTDEVICE"),
                          ptt=None, port=None, mtime=os.path.getmtime(fld)))
    except OSError:
        pass
    found.sort(key=lambda d: d["mtime"], reverse=True)       # most recently used program first
    return found


RADIO_AUDIO_HINTS = ("usb audio codec", "signalink", "digirig", "usb pnp sound", "c-media", "cm108", "cm119",
                     "ic-7", "ic-9", "ft-991", "ft-710", "ftdx", "ts-590", "ts-890", "rigblaster", "usb audio device",
                     "rig", "radio")


def _norm(s):
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def match_device(want, available):
    """Find the available device name that best matches a name from another program."""
    if not want:
        return None
    w = _norm(want)
    for name in available:
        n = _norm(name)
        if n and (n == w or n in w or w in n):
            return name
    return None


def auto_setup(cfg, log=print):
    """Pick audio devices and PTT to match the station's other programs.
    Only fills in what the user hasn't set. Returns True if anything changed."""
    changed = False
    try:
        ins = [n for _, n in list_audio_devices("in", int(cfg.get("rate", 48000)), refresh=False)]
        outs = [n for _, n in list_audio_devices("out", int(cfg.get("rate", 48000)), refresh=False)]
    except Exception:
        ins, outs = [], []
    setups = detect_station_setup()
    for s in setups:
        i, o = match_device(s["in_name"], ins), match_device(s["out_name"], outs)
        if (i or o) and not cfg.get("in_dev") and not cfg.get("out_dev"):
            cfg["in_dev"], cfg["out_dev"] = i, o
            log("Using the same sound card as %s: in '%s', out '%s'" % (s["source"], i or "default", o or "default"))
            changed = True
        if s["ptt"] and not cfg.get("ptt_from"):
            cfg["ptt_line"] = s["ptt"] if s["ptt"] in ("RTS", "DTR") else ""
            cfg["port"] = s["port"] or cfg.get("port", "")
            cfg["ptt_from"] = s["source"]
            log("PTT: %s keys the radio by %s%s; HF Courier will do the same (through flrig when it can)." % (
                s["source"], s["ptt"], (" on " + s["port"]) if s["port"] else ""))
            changed = True
        if cfg.get("in_dev") and cfg.get("ptt_from"):
            break
    if not cfg.get("in_dev") and not cfg.get("out_dev"):
        # nothing to copy from: prefer a radio sound card over the PC's own speakers/mic
        def radio(names):
            for n in names:
                if any(h in n.lower() for h in RADIO_AUDIO_HINTS):
                    return n
            return None
        i, o = radio(ins), radio(outs)
        if i or o:
            cfg["in_dev"], cfg["out_dev"] = i, o
            log("Using the radio sound card: in '%s', out '%s'" % (i or "default", o or "default"))
            changed = True
    return changed


RIG_HOLD_MAX = 180               # 2.0.10: wait this long (s) for another program to stop transmitting
LOG_FILE_MAX = 5_000_000         # 2.0.10: a day's log file starts over at this size (the part before is kept once)
POLL_MAX = 400                   # events the window deals with before it draws again


def set_changed(w, **kw):
    """2.0.10: configure a widget only where something really changed (every configure redraws it)."""
    new = {}
    for k, v in kw.items():
        try:
            if str(w.cget(k)) == str(v):
                continue
        except Exception:
            pass
        new[k] = v
    if new:
        w.configure(**new)


class PTT:
    """Keys the radio.
    'auto' (default): through flrig (like other digital programs) PLUS, if the station's other
    programs key by RTS/DTR on a serial port, the same line on the same port (opened only while
    transmitting). VOX interfaces key themselves from the audio, so they work too.
    'flrig', 'VOX', 'RTS', 'DTR': only that method."""

    def __init__(self, cfg, log=print):
        if sim_locked(cfg):
            raise RuntimeError("simulation only: no PTT")
        self.mode = cfg.get("ptt", "auto")
        self.log = log
        self.cfg = cfg
        self.ser = None
        self.line = None
        self.flrig = None
        self.keyed = False            # 2.0.10: HF Courier itself has the radio keyed
        self.rig_zero = False         # flrig has said "receiving" since our last transmission (so a "keyed" is news)
        self._closing = False
        if self.mode in ("auto", "flrig"):
            # connect in the background so audio/receive start right away even if flrig is busy
            threading.Thread(target=self._connect, daemon=True).start()
        if self.mode == "auto" and cfg.get("ptt_line") in ("RTS", "DTR") and cfg.get("port"):
            self.line = cfg["ptt_line"]
        elif self.mode in ("RTS", "DTR"):
            self.line = self.mode
        if self.line:
            port_from_source(cfg, self.line, log)
            ptt_port(cfg, log)            # 2.0.10: remember which device it is while the name is right

    def _connect(self):
        while not self._closing and self.flrig is None:
            p, name = start_flrig(self.cfg, self.log)
            if p:
                self.flrig = p
                info = flrig_info(p)
                self.log("flrig connected: %s  %s  %s" % (name, _fmt_freq(info.get("freq")), info.get("mode") or ""))
                warn = mode_warning(info.get("mode"))
                if warn:
                    self.log("WARNING: " + warn)
                old = old_flrig(p)
                if old:
                    self.log("flrig here is version %s. If the radio ever sticks in transmit, update flrig to 2.0.10 "
                             "or newer." % old)
                return
            self.log("WARNING: flrig not reachable at %s:%s - will keep trying every 30 s." % (
                self.cfg.get("flrig_host", "127.0.0.1"), self.cfg.get("flrig_port", 12345)))
            for _ in range(30):
                if self._closing:
                    return
                time.sleep(1)

    def other_tx(self):
        """2.0.10: is another program transmitting on this radio? Asks flrig, so it only sees programs that
        key through flrig (or a radio that reports it). Some setups always answer "keyed" or never notice
        the end of our own transmission: it counts only after flrig has said "receiving" since then."""
        if self.keyed or self.flrig is None:
            return False
        try:
            on = bool(int(self.flrig.rig.get_ptt()))
        except Exception:
            return False
        if self.keyed:
            return False
        if not on:
            self.rig_zero = True
        return on and self.rig_zero

    def set(self, on):
        if not on and not self.keyed:
            return                    # 2.0.10: not ours: never unkey the radio under another program
        self.keyed, self.rig_zero = True, False
        self._bad = False
        try:
            self._set(on)
        finally:
            self.keyed = bool(on) or self._bad        # couldn't unkey: still ours, so closing tries again

    def _set(self, on):
        if self.flrig is not None:
            try:
                self.flrig.rig.set_ptt(1 if on else 0)
            except Exception as e:
                # 1.9.10: flrig can be slow to key some radios: one more try with a longer wait
                ok = False
                try:
                    p2 = _flrig_proxy(self.cfg, timeout=8.0)
                    p2.rig.set_ptt(1 if on else 0)
                    ok = True
                    self.flrig = p2
                except Exception as e2:
                    e = e2
                if not ok:
                    self._bad = True
                    answers = flrig_probe(self.cfg, timeout=2.0)[0] is not None
                    if answers:
                        self.log("flrig answered but did not %s the radio (%s). Check flrig's PTT setting: "
                                 "Config > Setup > PTT-Generic." % ("key" if on else "unkey", e))
                    else:
                        self.log("flrig PTT error: %s (flrig isn't answering - is it running?)" % e)
                    if on:          # flrig may have restarted: reconnect for next time
                        self.flrig = flrig_probe(self.cfg)[0] or self.flrig
        if self.line:
            try:
                if on:
                    self.ser = open_serial_quiet(ptt_port(self.cfg, self.log))
                    setattr(self.ser, self.line.lower(), True)
                elif self.ser is not None:
                    self.ser.rts = False
                    self.ser.dtr = False
                    self.ser.close()
                    self.ser = None
            except Exception as e:
                if on:
                    self.log("PTT %s on %s not available (%s) - flrig/VOX keys the radio" % (
                        self.line, self.cfg.get("port"), e))

    def mode_now(self):
        if self.flrig is not None:
            try:
                return str(self.flrig.rig.get_mode())
            except Exception:
                return None
        return None

    def frequency(self):
        if self.flrig is not None:
            try:
                return float(self.flrig.rig.get_vfo())
            except Exception:
                return None
        return None

    def close(self):
        self._closing = True
        self.set(False)


# ------------------------------------------------------------------ audio driver
class Decimator:
    def __init__(self, factor):
        from scipy.signal import firwin, lfilter_zi
        self.f = factor
        if factor > 1:
            self.taps = firwin(16 * factor + 1, 3600 / (FS * factor / 2))
            self.zi = lfilter_zi(self.taps, 1.0) * 0
        self.phase = 0

    def __call__(self, x):
        if self.f == 1:
            return x
        from scipy.signal import lfilter
        y, self.zi = lfilter(self.taps, 1.0, x, zi=self.zi)
        out = y[self.phase::self.f]
        self.phase = (self.phase - len(x)) % self.f
        return out


# ------------------------------------------------------------------ audio devices
_SKIP_WORDS = ("sound mapper", "primary sound", "sysdefault", "dmix", "dsnoop", "surround", "front:",
               "rear", "center_lfe", "iec958", "spdif", "upmix", "vdownmix", "lavrate",
               "samplerate", "speex", "a52", "jack", "oss", "null")


def _preferred_api(sd):
    apis = sd.query_hostapis()
    names = [a["name"] for a in apis]
    order = {"win32": ["Windows WASAPI", "MME", "Windows DirectSound"],
             "darwin": ["Core Audio"]}.get(sys.platform, ["ALSA", "PulseAudio"])
    for n in order:
        if n in names:
            return names.index(n), apis
    return 0, apis


def _pa_refresh():
    import sounddevice as sd
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


def list_audio_devices(kind, rate=48000, refresh=True):
    """Devices that are plugged in and usable, default device first.
    Returns a list of (display_text, device_name)."""
    import sounddevice as sd
    if refresh:
        _pa_refresh()
    api, apis = _preferred_api(sd)
    devs = sd.query_devices()
    key = "max_input_channels" if kind == "in" else "max_output_channels"
    dflt = apis[api]["default_input_device" if kind == "in" else "default_output_device"]
    out, seen = [], set()
    for i, d in enumerate(devs):
        if d["hostapi"] != api or d[key] < 1:
            continue
        name = d["name"].strip()
        if name in seen or any(w in name.lower() for w in _SKIP_WORDS):
            continue
        if resolve_device(name, kind, rate) is None:
            continue          # not plugged in, or can't be opened
        seen.add(name)
        out.append((i == dflt, name))
    out.sort(key=lambda t: not t[0])        # default first, then the rest in system order
    return [(("Default: " if isd else "") + n, n) for isd, n in out]


_HW_NR = re.compile(r"\s*\((plug)?hw:\d+,(\d+)\)\s*$")


def _card_name(n):
    """2.0.10, Linux: a sound card's name without its card number ("USB Audio Device: - (hw:1,0)"), which
    changes when cards are found in another order. The device on the card stays part of the name."""
    m = _HW_NR.search(n or "")
    return (n[:m.start()], m.group(2)) if m else None


def resolve_device(name, kind, rate=48000, refresh=False):
    """Find a working PortAudio device for a saved device name.
    Returns (index, extra_settings) or None.  name None/'' = system default."""
    import sounddevice as sd
    if refresh:
        _pa_refresh()
    devs = sd.query_devices()
    apis = sd.query_hostapis()
    key = "max_input_channels" if kind == "in" else "max_output_channels"
    check = sd.check_input_settings if kind == "in" else sd.check_output_settings
    if not name:
        api, apis = _preferred_api(sd)
        idx = apis[api]["default_input_device" if kind == "in" else "default_output_device"]
        if idx is None or idx < 0:
            return None
        name = devs[idx]["name"].strip()
    cands = []
    for i, d in enumerate(devs):
        if d[key] < 1:
            continue
        dn = d["name"].strip()
        a = apis[d["hostapi"]]["name"]
        same = dn == name or (a == "MME" and len(dn) >= 20 and name.startswith(dn))  # MME cuts names at 31 chars
        if same:
            # MME converts sample rates by itself, so on Windows it is the safest to open
            rank = {"MME": 0, "Windows DirectSound": 1, "Windows WASAPI": 2}.get(a, 0)
            cands.append((rank, i, a))
    if not cands and _card_name(name):               # 2.0.10: the same card under another number
        cands = [(0, i, apis[d["hostapi"]]["name"]) for i, d in enumerate(devs)
                 if d[key] >= 1 and _card_name(d["name"].strip()) == _card_name(name)]
    for _, i, a in sorted(cands):
        extra = None
        if a == "Windows WASAPI":
            try:
                extra = sd.WasapiSettings(auto_convert=True)
            except Exception:
                extra = None
        try:
            check(device=i, channels=1, samplerate=rate, extra_settings=extra)
            return i, extra
        except Exception:
            continue
    return None


TUNE_MAX_S = 30


def drive_level(cfg):
    """TX audio drive (0-1) from the main-window slider."""
    try:
        return max(0.0, min(1.0, float(cfg.get("tx_level", 0.5))))
    except (TypeError, ValueError):
        return 0.5


WF_LO, WF_HI = 300, 2700            # waterfall range (Hz)


def cfg_float(cfg, key, default):
    try:
        return float(cfg.get(key, default) or 0)
    except (TypeError, ValueError):
        return default


def safe_join(base, rel):
    """base/rel, or None if rel is absolute, has a drive, or climbs out of base (zip-slip)."""
    rel = rel.replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel.split("/")[0] or any(p == ".." for p in rel.split("/")):
        return None
    dst = os.path.realpath(os.path.join(base, *[p for p in rel.split("/") if p not in ("", ".")]))
    root = os.path.realpath(base)
    if os.path.commonpath([dst, root]) != root:
        return None
    return dst


def messagebox_ok(parent, title, text):
    from tkinter import messagebox
    return messagebox.askokcancel(title, text, parent=parent)


ARB_PORT = 7390                     # 2.0.1: where the Arbiter finds us (127.0.0.1 only)
ARB_ARQ_WAIT = 2.0                  # longest an ARQ frame (link running) waits for a grant
ARB_EMERG_WAIT = 1.5                # EMERGENCY: ask, jump the line, go after this
ARB_SHOW_WAIT = 1.0                 # show "Waiting for the Arbiter..." + Send now after this


ALC_STEP_THR = 2.0                  # Auto ALC adjust: ALC reading above its start that counts as "moving"
YAESU_CAT_RADIOS = ("FT-991", "FT991", "FTDX", "FT-DX", "FT-710", "FT710", "FT-950", "FT950", "FT-2000", "FT2000",
                    "FT-891", "FT891")   # newer Yaesus: ALC meter read (RM4) through flrig


def yaesu_cat(px):
    """True for the newer Yaesu radios (FT-991A, FT-891, FTDX..., FT-710...) whose ALC meter
    can be read with their own CAT command through flrig's rig.cat_string."""
    try:
        name = str(px.rig.get_xcvr()).upper().replace(" ", "").replace("-", "")
        return any(r.replace("-", "") in name for r in YAESU_CAT_RADIOS)
    except Exception:
        return False


CAT_READ_BAD = {"bad": False}       # 2.0.2: set once a raw read times out or gets no answer; never retried


def cat_read(cfg, cmd, want):
    """2.0.2: one raw READ through flrig (never a command that sets anything: on the FT-991A those get
    no reply and can hang or close flrig). Own short-timeout connection; a timeout or a wrong answer
    turns raw reads off until HF Courier restarts, so flrig is never pushed twice."""
    if CAT_READ_BAD["bad"]:
        return None
    try:
        r = str(_flrig_proxy(cfg, timeout=1.5).rig.cat_string(cmd)).strip().upper()
    except Exception:
        CAT_READ_BAD["bad"] = True
        return None
    m = re.search(want, r)
    if not m:
        CAT_READ_BAD["bad"] = True
        return None
    return m


def alc_reader(px, meths=None, cfg=None):
    """2.0.2: how to read this radio's ALC, 0-100: flrig's rig.get_alc when it has one, otherwise the
    newer Yaesus' own meter read (RM4 = ALC, 0-255) through rig.cat_string. None = no way."""
    try:
        meths = meths if meths is not None else set(px.system.listMethods())
    except Exception:
        return None
    if "rig.get_alc" in meths:
        return lambda: float(px.rig.get_alc())
    if cfg is not None and "rig.cat_string" in meths and yaesu_cat(px) and not CAT_READ_BAD["bad"]:
        def rm4():
            m = cat_read(cfg, "RM4;", r"RM4(\d{3})")
            return int(m.group(1)) * 100.0 / 255.0 if m else None
        return rm4
    return None


RADIO_COL_W = 300                   # 2.0.1: width of the radio column beside the waterfall


class ArbiterLink:
    """2.0.1: optional turn-taking with WM8Q's Arbiter, which shares one radio between programs.

    The Arbiter connects to us on 127.0.0.1 (XML-RPC) and polls ask_state(lease_ms) on a steady
    beat. While those polls keep coming (the lease), a key-up of HF Courier's own modem waits for
    grant(id). The Arbiter never keys or blocks the radio: if it stops polling, the lease runs out
    and HF Courier transmits exactly as it always has. What goes out through JS8Call is JS8Call's
    to ask for, so it never comes through here."""

    def __init__(self, cfg, log):
        self.cfg, self.log = cfg, log
        self.lock = threading.Lock()
        self.lease_until = 0.0
        self.waiting = 0            # id of the key-up we're holding for a yes (0 = none)
        self.granted = 0            # last id the Arbiter cleared
        self.next_id = 1
        self.tx = False
        self.t_wait = None
        self.go_now = False         # operator pressed Send now
        self.srv = None
        self.connected = False

    def start(self):
        if not self.cfg.get("arbiter_on") or sim_locked(self.cfg) or self.cfg.get("audio_mode") == "lan":
            return
        from xmlrpc.server import SimpleXMLRPCServer
        try:
            port = int(self.cfg.get("arbiter_port") or ARB_PORT)
        except (TypeError, ValueError):
            port = ARB_PORT
        err = None
        for _ in range(6):          # a Settings restart may still be letting go of the port
            try:
                srv = SimpleXMLRPCServer(("127.0.0.1", port), logRequests=False, allow_none=True)
                break
            except OSError as e:
                err = e
                time.sleep(0.5)
        else:
            self.log("Arbiter: can't listen on 127.0.0.1:%d (%s) - transmitting as usual" % (port, err))
            return
        srv.register_introspection_functions()
        srv.register_function(self.ask_state, "ask_state")
        srv.register_function(self.grant, "grant")
        self.srv = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.log("Arbiter: listening on 127.0.0.1:%d. Until the Arbiter connects, HF Courier transmits as usual." % port)

    def close(self):
        if self.srv is not None:
            try:
                self.srv.shutdown()
                self.srv.server_close()
            except Exception:
                pass
            self.srv = None

    # ---- the two calls the Arbiter makes
    def ask_state(self, lease_ms=3000):
        try:
            ms = max(0, min(60000, int(lease_ms)))
        except (TypeError, ValueError):
            ms = 3000
        now = time.monotonic()
        with self.lock:
            was = now < self.lease_until
            self.lease_until = now + ms / 1000.0
            out = dict(state="TX" if self.tx else "RX", waiting=int(self.waiting), granted=int(self.granted),
                       who="HF Courier %s" % (self.cfg.get("call") or ""))
        if not was and not self.connected:
            self.connected = True
            self.log("Arbiter connected: HF Courier takes turns with the other programs on this radio")
        return out

    def grant(self, ident):
        try:
            ident = int(ident)
        except (TypeError, ValueError):
            return False
        with self.lock:
            if ident and ident == self.waiting:
                self.granted = ident
                return True
        return False

    # ---- used by the audio driver
    def active(self, now):
        if self.srv is None:
            return False
        live = now < self.lease_until
        if not live and self.connected:
            self.connected = False
            self.log("Arbiter stopped answering: HF Courier transmits as usual")
        return live

    def hold(self, now):
        with self.lock:
            self.waiting = self.next_id
            self.next_id += 1
            self.t_wait = now
            self.go_now = False

    def ready(self, now, max_wait=None):
        """None while still waiting, else why we may go: grant / lease / now / timeout / none."""
        with self.lock:
            if not self.waiting:
                return "none"
            if self.granted == self.waiting:
                why = "grant"
            elif now >= self.lease_until:
                why = "lease"
            elif self.go_now:
                why = "now"
            elif max_wait is not None and now - self.t_wait >= max_wait:
                why = "timeout"
            else:
                return None
            self.waiting, self.t_wait, self.go_now = 0, None, False
            return why

    def cancel(self):
        with self.lock:
            self.waiting, self.t_wait, self.go_now = 0, None, False

    def waited(self, now):
        with self.lock:
            return None if self.t_wait is None else now - self.t_wait

    def set_tx(self, on):
        with self.lock:
            self.tx = bool(on)


class AudioDriver(threading.Thread):
    def __init__(self, engine, cfg, ui_q, cmd_q):
        super().__init__(daemon=True)
        self.engine, self.cfg, self.ui_q, self.cmd_q = engine, cfg, ui_q, cmd_q
        self.running = True
        self.rate = int(cfg.get("rate", 48000))
        self.factor = self.rate // FS
        self.rxq = queue.Queue()
        self.out = np.zeros(0, np.float32)
        self.out_lock = threading.Lock()
        self.out_empty = threading.Event()
        self.out_empty.set()
        self.dial = None              # dial frequency (Hz) and mode from flrig, for tx_check
        self.mode = None
        self.tune_on = False          # Tune button: steady 1500 Hz tone for setting the drive level
        self.arb = ArbiterLink(cfg, self.log)      # 2.0.1: inactive unless "Coordinate with the Arbiter"
        self._held = None             # a key-up waiting for the Arbiter's yes
        self._held_kind = None
        self._arb_shown = False
        self.job = None               # "alc" = Auto ALC adjust, started by the operator (2.0.2: no tuner jobs)
        self._rig_x = None            # 2.0.10: a transmission waiting while another program has the radio keyed
        self._rig_t = self._rig_look = 0.0

    def _rig_hold(self, now):
        """2.0.10: another program is transmitting: wait for it. True = the waiting transmission may go now.
        Send now and EMERGENCY don't wait; after RIG_HOLD_MAX it is dropped (the other end asks again)."""
        if self.arb.go_now or self.cfg.get("emergency_until"):
            with self.arb.lock:
                self.arb.go_now = False
            self._arb_ui(False)
            return True
        if now - self._rig_look < 0.5:
            return False
        self._rig_look = now
        if not (self.ptt and self.ptt.other_tx()):
            self._arb_ui(False)
            return True
        if now - self._rig_t > RIG_HOLD_MAX:
            self.log("Another program kept the radio in transmit for %d minutes - this transmission was skipped"
                     % (RIG_HOLD_MAX / 60))
            self._rig_x = None
            self._arb_ui(False)
            self.engine.tx_done(now)
        return False

    def tune(self, on):
        self.tune_on = bool(on)

    def _tune(self):
        """Steady 1500 Hz tone until the Tune button is clicked again (30 s at most), so the
        operator can set the drive for full power with little or no ALC. Same rules as any TX."""
        eng = self.engine
        if eng.state != "idle" or eng.tx_busy:
            self.log("Tune: wait until HF Courier is idle (not connected or transmitting)")
            self.tune_on = False
            self.ui_q.put(("tune", dict(on=False)))
            return
        if self.ptt and self.ptt.other_tx():                 # 2.0.10
            self.log("Tune: another program is transmitting on this radio - try again when it's done")
            self.tune_on = False
            self.ui_q.put(("tune", dict(on=False)))
            return
        if self.ptt and self.ptt.flrig is not None:
            f = self.ptt.frequency()
            # a failed read means "unknown" (never the last value): the rules check decides
            self.dial, self.mode = (f, self.ptt.mode_now() or self.mode) if f else (None, None)
        if eng.policy:
            pol, why = eng.policy(time.monotonic())
            if pol == "block":
                self.tune_on = False
                self.ui_q.put(("tune", dict(on=False)))
                self.ui_q.put(("tx_blocked", dict(why=why, then="tune")))
                return
        eng.tx_busy = True
        t = np.arange(self.rate // 2) / self.rate
        blk = (AMP_FSK * np.sin(2 * np.pi * CENTER * t)).astype(np.float32)   # 0.5 s, whole cycles
        self.log("Tune: steady %d Hz tone. Set the drive so ALC barely moves (30 s limit)." % CENTER)
        self.ui_q.put(("tune", dict(on=True)))
        if self.ptt:
            self.ptt.set(True)
        t0 = time.monotonic()
        ramp = np.linspace(0, 1, self.rate // 100, dtype=np.float32)
        first = True
        while self.tune_on and self.running and time.monotonic() - t0 < TUNE_MAX_S:
            with self.out_lock:
                if len(self.out) < self.rate // 4:
                    b = blk.copy()
                    if first:
                        b[:len(ramp)] *= ramp
                        first = False
                    self.out = np.concatenate([self.out, b])
                    self.out_empty.clear()
            time.sleep(0.05)
        if time.monotonic() - t0 >= TUNE_MAX_S:
            self.log("Tune: stopped after %d s" % TUNE_MAX_S)
        with self.out_lock:
            n = min(len(self.out), len(ramp))
            self.out = self.out[:n] * ramp[::-1][:n]
        self.out_empty.wait(timeout=1.0)
        time.sleep(0.05)
        if self.ptt:
            self.ptt.set(False)
        while not self.rxq.empty():
            self.rxq.get_nowait()
        self.tune_on = False
        eng.tx_busy = False
        self.ui_q.put(("tune", dict(on=False)))

    # ------------------------------------------------ 2.0.1: Auto ALC adjust
    def start_job(self, job):
        """Operator pressed Auto ALC adjust ("alc"). Press again = stop."""
        if self.job == job:
            self.job = None
            return
        if self.job or self.tune_on:
            self.log("Wait until Tune / Auto ALC adjust has finished")
            return
        self.job = job

    def _ready_to_key(self, what):
        """Same checks as any transmission: idle, legal where the dial is, nobody on the channel."""
        eng = self.engine
        if eng.state != "idle" or eng.tx_busy:
            self.log("%s: wait until HF Courier is idle (not connected or transmitting)" % what)
            return False
        if self.ptt and self.ptt.other_tx():                 # 2.0.10
            self.log("%s: another program is transmitting on this radio - try again when it's done" % what)
            return False
        if self.ptt and self.ptt.flrig is not None:
            f = self.ptt.frequency()
            self.dial, self.mode = (f, self.ptt.mode_now() or self.mode) if f else (None, None)
        if eng.policy:
            pol, why = eng.policy(time.monotonic())
            if pol == "block":
                self.ui_q.put(("tx_blocked", dict(why=why, then="alc")))
                return False
        try:
            if eng.channel_busy(2):
                self.log("%s: someone is on the channel - try again when it's clear" % what)
                return False
        except Exception:
            pass
        return True

    def _tone_feed(self, blk, state):
        with self.out_lock:
            if len(self.out) < self.rate // 4:
                b = blk.copy()
                if state.get("first", True):
                    ramp = np.linspace(0, 1, self.rate // 100, dtype=np.float32)
                    b[:len(ramp)] *= ramp
                    state["first"] = False
                self.out = np.concatenate([self.out, b])
                self.out_empty.clear()

    def _tone_end(self):
        ramp = np.linspace(1, 0, self.rate // 100, dtype=np.float32)
        with self.out_lock:
            n = min(len(self.out), len(ramp))
            self.out = self.out[:n] * ramp[:n]
        self.out_empty.wait(timeout=1.0)
        time.sleep(0.05)
        if self.ptt:
            self.ptt.set(False)
        while not self.rxq.empty():
            self.rxq.get_nowait()

    def _auto_alc(self):
        """Auto ALC adjust: HF Courier's own TX drive starts at 0 and comes up step by step with a
        steady tone while the radio's ALC is read through flrig. At the first sign of ALC it backs
        off to ALC 0 and keeps that drive. Nothing in the radio (or Windows) is changed."""
        what = "Auto ALC adjust"
        self.ui_q.put(("alc", dict(on=True)))
        try:
            px = _flrig_proxy(self.cfg, timeout=3.0)
            rd = alc_reader(px, cfg=self.cfg)
            if rd is not None and "rig.get_alc" not in set(px.system.listMethods()):
                if rd() is None:                         # test read while still receiving: nothing keyed yet
                    rd = None
            if rd is None:
                self.log("%s: HF Courier can't read this radio's ALC through flrig - set TX drive by hand "
                         "(Tune, then watch the radio's ALC meter)" % what)
                return
            if not self._ready_to_key(what):
                return

            def alc():
                try:
                    return rd()
                except Exception:
                    return None
            eng = self.engine
            old = drive_level(self.cfg)
            eng.tx_busy = True
            t = np.arange(self.rate // 2) / self.rate
            blk = (AMP_FSK * np.sin(2 * np.pi * CENTER * t)).astype(np.float32)
            lvl = 0.0
            self.cfg["tx_level"] = 0.0
            self.ui_q.put(("drive", dict(v=0.0)))
            self.log("%s: tone on, TX drive from 0%% up until ALC moves..." % what)
            if self.ptt:
                self.ptt.set(True)
            st = {}
            t0 = time.monotonic()
            base = None
            found = False
            next_step = t0 + 0.6
            while self.job == "alc" and self.running and time.monotonic() - t0 < TUNE_MAX_S:
                self._tone_feed(blk, st)
                now = time.monotonic()
                if now >= next_step:
                    a = alc()
                    if base is None:
                        base = a if a is not None else 0.0
                    elif a is not None and a > base + ALC_STEP_THR:
                        found = True
                        break
                    if lvl >= 1.0:
                        break
                    lvl = min(1.0, lvl + 0.02)
                    self.cfg["tx_level"] = lvl
                    self.ui_q.put(("drive", dict(v=lvl)))
                    next_step = now + 0.3
                time.sleep(0.05)
            stopped = self.job != "alc"
            res = None
            if found and not stopped:
                lvl = max(0.0, lvl - 0.04)            # back off below where ALC first moved
                for _ in range(4):
                    self.cfg["tx_level"] = lvl
                    self.ui_q.put(("drive", dict(v=lvl)))
                    t1 = time.monotonic()
                    while time.monotonic() - t1 < 0.7:
                        self._tone_feed(blk, st)
                        time.sleep(0.05)
                    a = alc()
                    if a is None or a <= base + ALC_STEP_THR or lvl <= 0:
                        break
                    lvl = max(0.0, lvl - 0.02)
                res = round(lvl, 2)
            self._tone_end()
            eng.tx_busy = False
            if res is not None:
                self.ui_q.put(("drive", dict(v=res, keep=True)))
                self.log("%s: TX drive set to %d%%, ALC 0" % (what, round(res * 100)))
            else:
                self.cfg["tx_level"] = old
                self.ui_q.put(("drive", dict(v=old)))
                self.log("%s: %s - TX drive put back to %d%%" % (
                    what, "stopped" if stopped else "ALC never moved, even at 100%", round(old * 100)))
        finally:
            self.job = None
            self.ui_q.put(("alc", dict(on=False)))

    def log(self, text):
        self.ui_q.put(("log", dict(text=text)))

    def _error(self, e):
        import traceback
        tb = traceback.format_exc().strip().splitlines()
        self.log("INTERNAL ERROR (please report): %s | %s" % (e, " / ".join(tb[-3:])))

    def _in_cb(self, indata, frames, t, status):
        self.rxq.put(indata[:, 0].copy())

    def _out_cb(self, outdata, frames, t, status):
        with self.out_lock:
            n = min(frames, len(self.out))
            # the drive level is applied here, so the slider changes it live, even mid-transmission
            outdata[:n, 0] = self.out[:n] * drive_level(self.cfg)
            outdata[n:, 0] = 0
            self.out = self.out[n:]
            if len(self.out) == 0:
                self.out_empty.set()
        for c in range(1, outdata.shape[1]):
            outdata[:, c] = outdata[:, 0]

    def run(self):
        if sim_locked(self.cfg):
            self.log("Simulation only: no sound card or radio is used.")
            return
        import sounddevice as sd
        try:
            self.ptt = PTT(self.cfg, self.log)
        except Exception as e:
            self.log("PTT setup failed: %s" % e)
            self.ptt = None
        if self.ptt is not None:
            _set = self.ptt.set

            def _ptt_set(on, _set=_set):
                self.arb.set_tx(on)
                self._wf_tx = bool(on)               # 2.0.2: waterfall rows while keyed don't set its colours
                if not on:
                    self._wf_tx_until = time.monotonic() + 0.8
                return _set(on)
            self.ptt.set = _ptt_set
        self.arb.start()
        dec = Decimator(self.factor)
        try:
            ind = self.cfg.get("in_dev")
            outd = self.cfg.get("out_dev")
            ind = None if isinstance(ind, int) else ind        # older settings stored numbers
            outd = None if isinstance(outd, int) else outd
            ri = resolve_device(ind, "in", self.rate, refresh=True)
            ro = resolve_device(outd, "out", self.rate)
            if ri is None:
                raise RuntimeError("input '%s' is not plugged in or can't be opened" % (ind or "default"))
            if ro is None:
                raise RuntimeError("output '%s' is not plugged in or can't be opened" % (outd or "default"))
            ins = sd.InputStream(device=ri[0], channels=1, samplerate=self.rate, extra_settings=ri[1],
                                 blocksize=self.rate // 10, dtype="float32", callback=self._in_cb)
            outs = sd.OutputStream(device=ro[0], channels=1, samplerate=self.rate, extra_settings=ro[1],
                                   blocksize=self.rate // 50, dtype="float32", callback=self._out_cb)
            self.log("Audio in:  %s" % sd.query_devices(ri[0])["name"])
            self.log("Audio out: %s" % sd.query_devices(ro[0])["name"])
            if sys.platform.startswith("linux") and str(sd.query_devices(ro[0])["name"]).strip().lower() in (
                    "default", "pulse", "pipewire"):
                self.log("Audio out follows the computer's default sound card. If the radio keys but sends nothing, "
                         "open the system's Sound settings and pick the radio's card, Analog Stereo (not Digital).")
            ins.start()
            outs.start()
        except Exception as e:
            self.log("AUDIO ERROR: %s  -- open Settings and choose your sound card" % e)
            if self.ptt:
                self.ptt.close()
            return
        self.log("Audio running at %d Hz. Listening on 1500 Hz +/-250 Hz." % self.rate)
        last_freq = 0
        while self.running:
            now = time.monotonic()
            while True:
                try:
                    cmd, args = self.cmd_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    getattr(self.engine, "cmd_" + cmd)(*args)
                except Exception as e:
                    self.log("command %s failed: %s" % (cmd, e))
            try:
                x = self.rxq.get(timeout=0.05)
                q = self.rxq.qsize()
                if q:                            # 2.0.4: behind? take everything waiting at once
                    more = [x]
                    for _ in range(q):
                        try:
                            more.append(self.rxq.get_nowait())
                        except queue.Empty:
                            break
                    x = np.concatenate(more)
                    if q >= 10 and now - getattr(self, "_lag_said", 0.0) > 10.0:
                        self._lag_said = now
                        self.log("This PC fell behind: %.1f s of radio audio had piled up (caught up now)"
                                 % (q / 10.0))
                y = dec(x)
                self.engine.feed(y, now)
                if not self.cfg.get("low_power"):
                    self._waterfall(y)
            except queue.Empty:
                pass
            except Exception as e:            # never let one bad frame stop the receiver
                self._error(e)
            if (self.ptt and self.ptt.flrig is not None and now - last_freq > (5 if self.cfg.get("low_power") else 2)
                    and not getattr(self, "_freq_reading", False)):
                last_freq = now
                self._freq_reading = True        # 2.0.2: read in the background - a slow flrig never stalls the waterfall
                threading.Thread(target=self._read_freq, daemon=True).start()
            if self._held_kind in ("tune", "alc") and not (self.tune_on or self.job):
                self.arb.cancel()                     # the operator stopped it while it waited
                self._held_kind = None
                self._arb_ui(False)
            if self.tune_on or self.job:
                if self._held_kind is None and self.arb.active(now):
                    self._held_kind = "tune" if self.tune_on else self.job
                    self.arb.hold(now)
                if self._held_kind is not None and not self._arb_go(now):
                    continue
                self._held_kind = None
                try:
                    if self.tune_on:
                        self._tune()
                    elif self.job == "alc":
                        try:
                            self._auto_alc()
                        except Exception as e:       # 2.0.2: a radio/flrig problem, not a program bug
                            what = "Auto ALC adjust"
                            self.job = None
                            try:
                                if self.ptt:
                                    self.ptt.set(False)
                            except Exception:
                                pass
                            self.log("%s stopped: flrig didn't answer (%s). Check flrig is still running." % (what, e))
                except Exception as e:
                    self._error(e)
                    if self.ptt:
                        self.ptt.set(False)
                    self.engine.tx_busy = False
                    self.tune_on = False
                self.job = None
                continue
            try:
                if self._rig_x is not None:
                    if self._rig_hold(now):
                        x, self._rig_x = self._rig_x, None
                        self._transmit(x, asked=True)
                elif self._held is not None:
                    if self._arb_go(now):
                        x, self._held, self._held_kind = self._held, None, None
                        self._transmit(x)
                else:
                    tx = self.engine.poll_tx(time.monotonic())
                    if tx is not None:
                        if self.arb.active(now):
                            self._held, self._held_kind = tx, "frame"
                            self.arb.hold(now)
                        else:
                            self._transmit(tx)
            except Exception as e:
                self._error(e)
                self._held, self._held_kind, self._rig_x = None, None, None
                if self.ptt:
                    self.ptt.set(False)
                self.engine.tx_busy = False
        self.arb.close()
        if self.ptt:
            self.ptt.close()
        ins.stop()
        outs.stop()

    def _arb_go(self, now):
        """A key-up is waiting for the Arbiter: True once we may key (grant, lease gone, Send now,
        or the longest wait for this kind of transmission)."""
        if self.cfg.get("emergency_until"):
            mw = ARB_EMERG_WAIT
        elif self._held_kind == "frame" and self.engine.state != "idle":
            mw = ARB_ARQ_WAIT             # a link is running: don't let it time out
        else:
            mw = None                     # something the operator started: wait, with Send now
        why = self.arb.ready(now, mw)
        if why is None:
            w = self.arb.waited(now) or 0
            if w >= ARB_SHOW_WAIT and not self._arb_shown:
                self._arb_ui(True)
            return False
        if why == "timeout":
            self.log("Arbiter: no yes within %.1f s - transmitting%s" % (
                mw, " (EMERGENCY)" if self.cfg.get("emergency_until") else " to keep the link"))
        elif why == "now":
            self.log("Send now: transmitting without waiting for the Arbiter")
        elif why == "lease":
            self.log("Arbiter stopped answering - transmitting as usual")
        self._arb_ui(False)
        return True

    def _arb_ui(self, on):
        self._arb_shown = bool(on)
        self.ui_q.put(("arb_wait", dict(on=bool(on))))

    def arb_send_now(self):
        with self.arb.lock:
            self.arb.go_now = True

    def _read_freq(self):
        try:
            f = self.ptt.frequency()
            mode = self.ptt.mode_now()
            if self.tx_on_air():
                return                       # while keyed, _transmit's own check owns dial/mode
            self.dial, self.mode = f, mode
            self.engine.rig_other = (time.monotonic() if self.ptt.other_tx() else -1e9)      # 2.0.10
            if f:
                self.ui_q.put(("freq", dict(hz=f, mode=mode or "")))
            w = mode_warning(mode)
            if w and w != getattr(self, "_mode_warned", None):
                self.log("WARNING: " + w)
            self._mode_warned = w
        except Exception:
            pass
        finally:
            self._freq_reading = False

    def tx_on_air(self):
        return bool(self.engine.tx_busy or self.tune_on or self.job)

    def _transmit(self, x8k, asked=False):
        from scipy.signal import resample_poly
        if not asked and not self.cfg.get("emergency_until") and not self.engine.force_rig \
                and self.ptt and self.ptt.other_tx():
            self.log("Waiting: another program is transmitting on this radio")      # 2.0.10
            self._rig_x, self._rig_t, self._rig_look = x8k, time.monotonic(), time.monotonic()
            with self.arb.lock:
                self.arb.go_now = False
            self._arb_ui(True)                       # WAIT, with Send now
            return
        self.engine.force_rig = False
        # last check right before keying: the dial may have just been moved (FCC 97.305)
        if self.ptt and self.ptt.flrig is not None:
            f = self.ptt.frequency()
            # a failed read means "unknown" (never the last value): the rules check decides
            self.dial, self.mode = (f, self.ptt.mode_now() or self.mode) if f else (None, None)
        if self.engine.policy:
            pol, why = self.engine.policy(time.monotonic())
            if pol == "block":
                self.log("NOT TRANSMITTING: " + why)
                self.engine.tx_done(time.monotonic())
                return
        y = resample_poly(x8k, self.factor, 1) if self.factor > 1 else x8k
        y = y.astype(np.float32)          # drive level: applied in _out_cb (live slider)
        lead = np.zeros(int(float(self.cfg.get("txdelay", 0.15)) * self.rate), np.float32)
        if self.ptt:
            self.ptt.set(True)
        with self.out_lock:
            self.out = np.concatenate([lead, y])
            self.out_empty.clear()
        self.out_empty.wait(timeout=len(y) / self.rate + 10)
        time.sleep(0.05 + float(self.cfg.get("tail", 0.05)))
        if self.ptt:
            self.ptt.set(False)
        while not self.rxq.empty():
            self.rxq.get_nowait()
        self.engine.tx_done(time.monotonic())

    def set_freq(self, hz):
        """Tune the radio through flrig (from the HF Courier frequency dropdown)."""
        def go():
            try:
                if self.ptt and self.ptt.flrig is not None:
                    self.ptt.flrig.rig.set_vfo(float(hz))
                    self.log("Tuned the radio to %.3f kHz through flrig" % (hz / 1000))
                else:
                    self.log("Can't tune: flrig isn't connected")
            except Exception as e:
                self.log("flrig couldn't tune to %.3f kHz: %s" % (hz / 1000, e))
        threading.Thread(target=go, daemon=True).start()

    def _waterfall(self, y):
        if len(y) < 256:
            return
        S = np.abs(np.fft.rfft(y * np.hanning(len(y)), 1024))
        f = np.fft.rfftfreq(1024, 1 / FS)
        sel = (f >= WF_LO) & (f < WF_HI)
        tx = bool(getattr(self, "_wf_tx", False)) or time.monotonic() < getattr(self, "_wf_tx_until", 0.0) \
            or bool(self.tune_on)
        self.ui_q.put(("wf", dict(row=20 * np.log10(S[sel] + 1e-9), tx=tx)))


# ------------------------------------------------------------------ LAN test audio
NET_MAGIC = b"HFLA"
LAN_PKT = 400           # 2.0.5: samples per LAN packet (812 bytes): small enough that the network never splits it
LAN_JB_S = 0.4          # 2.0.5: wait this long at the start of each transmission so Wi-Fi bunching doesn't cut holes
LAN_GAP_MAX = 40        # 2.0.5: fill up to this many lost packets in a row with silence (keeps the timing)


class NetAudioDriver(AudioDriver):
    """LAN test mode: instead of a sound card and radio, transmit audio is sent over the
    local network (UDP broadcast, or to listed IPs) and every other HF Courier in LAN test mode
    hears it, mixed with adjustable noise. No radio is keyed. Works with 2 or more PCs."""

    def __init__(self, engine, cfg, ui_q, cmd_q):
        super().__init__(engine, cfg, ui_q, cmd_q)
        self.me = os.urandom(4)
        self.port = int(cfg.get("net_port", 47011) or 47011)
        peers = [p.strip() for p in str(cfg.get("net_peers", "") or "").split(",") if p.strip()]
        self.dests = [((p.split(":")[0], int(p.split(":")[1])) if ":" in p else (p, self.port))
                      for p in peers] or [("255.255.255.255", self.port)]
        self.bufs = {}                  # sender id -> deque of received samples
        self.blk = threading.Lock()
        snr = str(cfg.get("net_snr", "")).strip()
        self.sigma = 0.0
        if snr not in ("", "off", "none"):
            ps = AMP_FSK ** 2 / 2
            self.sigma = math.sqrt(ps / (10 ** (float(snr) / 10) * 2500 / 4000))
        self.rng = np.random.default_rng()
        self.ptt = None
        self.fixed = bool(peers)        # the operator typed the addresses: use only those
        self.heard_at = {}              # 2.0.5: (ip, port) of other HF Courier PCs -> last time heard
        self.hello_ids = set()          # senders that said hello (HF Courier windows)
        self.anon_at = -1e9             # last audio from a sender that never said hello (the Virtual Net)
        self.last_seq = {}              # sender id -> last packet number we kept
        self.t_first = {}               # sender id -> when its current transmission started arriving
        self.playing = set()            # senders whose audio we are playing out now
        self._lost = self._dups = 0
        self._direct_said = None

    def _rx_thread(self, sock):
        while self.running:
            try:
                data, addr = sock.recvfrom(4096)
            except OSError:
                continue
            if len(data) < 8 or data[4:8] == self.me:
                continue
            if data[:4] == b"HFLH":       # 2.0.5: another HF Courier PC: send our audio straight to it
                with self.blk:
                    self.heard_at[addr] = time.monotonic()
                    self.hello_ids.add(data[4:8])
                try:                      # 2.0.8: the hello says which version it runs
                    info = json.loads(data[8:].decode("utf-8", "replace"))
                    self.cmd_q.put(("note_version", (str(info.get("call", ""))[:12], str(info.get("version", ""))[:16])))
                except (ValueError, AttributeError):
                    pass
                continue
            if len(data) < 12 or data[:4] != NET_MAGIC:
                continue
            if data[4:8] not in self.hello_ids:   # audio from something that never says hello: the Virtual Net
                self.anon_at = time.monotonic()
            self._take(data[4:8], struct.unpack("<I", data[8:12])[0],
                       np.frombuffer(data[12:], dtype="<i2").astype(np.float32) / 32767.0)

    def _take(self, k, seq, x):
        """2.0.5: one packet of audio. Packets are numbered, so a copy that arrives twice (PC on cable
        and Wi-Fi) is ignored, and a packet lost on the way is replaced by the same length of silence,
        so the rest of the frame stays in time and the modem can still decode it."""
        with self.blk:
            last = self.last_seq.get(k)
            if last is not None:
                if seq <= last and last - seq < 1000000:
                    self._dups += 1
                    return
                gap = seq - last - 1
            else:
                gap = 0
            self.last_seq[k] = seq
            b = self.bufs.setdefault(k, deque())
            if not b and k not in self.playing:
                self.t_first[k] = time.monotonic()
            if 0 < gap <= LAN_GAP_MAX:
                self._lost += gap
                b.extend([0.0] * (gap * len(x)))
            b.extend(x.tolist())

    def _audio_dests(self):
        """2.0.5: where our audio goes. Typed addresses always win. Otherwise send straight to each
        HF Courier PC heard in the last 10 s (Wi-Fi resends lost packets that are sent to one PC, but
        never resends broadcasts); with none heard yet, or a Virtual Net on the network (it needs to
        hear everyone, and may share a PC and port with HF Courier windows), broadcast as before."""
        now = time.monotonic()
        if self.fixed or sim_locked(self.cfg) or now - self.anon_at < 30.0:
            return self.dests
        with self.blk:
            got = [a for a, t in self.heard_at.items() if now - t < 10.0]
        return got or self.dests

    def _mix(self, n):
        if sim_locked(self.cfg) and not self.sigma:
            # from the Virtual Net: take its audio as it comes (a little late is fine); never fill
            # gaps with silence, which would cut holes in long frames when the simulator is busy
            with self.blk:
                parts = []
                for k in list(self.bufs):
                    b = self.bufs[k]
                    m = min(len(b), 3 * n)
                    if m:
                        parts.append(np.array([b.popleft() for _ in range(m)], np.float32))
                    if len(b) > 10 * FS:
                        for _ in range(len(b) - 2 * FS):
                            b.popleft()
            if not parts:
                return np.zeros(0, np.float32)
            L = max(len(p) for p in parts)
            out = np.zeros(L, np.float32)
            for p in parts:
                out[:len(p)] += p
            return out
        # 2.0.5: each transmission waits LAN_JB_S before it plays, so packets that Wi-Fi delivers late or
        # in bunches are already here when they're needed. If we fall behind, catch up by reading faster
        # (nothing is thrown away unless we are more than 10 s behind).
        now = time.monotonic()
        parts = []
        with self.blk:
            for k in list(self.bufs):
                b = self.bufs[k]
                if not b:
                    self.playing.discard(k)
                    continue
                if k not in self.playing:
                    if len(b) >= LAN_JB_S * FS or now - self.t_first.get(k, now) >= LAN_JB_S:
                        self.playing.add(k)
                    else:
                        continue
                m = min(len(b), n if len(b) <= (LAN_JB_S + 0.3) * FS else 3 * n)
                parts.append(np.array([b.popleft() for _ in range(m)], np.float32))
                if len(b) > 10 * FS:
                    k_ = len(b) - 2 * FS
                    for _ in range(k_):
                        b.popleft()
                    self._dropped = getattr(self, "_dropped", 0) + k_
                if not b:
                    self.playing.discard(k)
        L = max([n] + [len(p) for p in parts])
        out = self.rng.normal(0, self.sigma, L).astype(np.float32) if self.sigma else np.zeros(L, np.float32)
        for p in parts:
            out[:len(p)] += p
        return out

    def _send(self, sock, x, seq):
        pkt = NET_MAGIC + self.me + struct.pack("<I", seq) + \
            (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        dests = self._audio_dests()
        if dests is not self.dests and dests != self._direct_said:
            self._direct_said = list(dests)
            self.log("LAN: sending straight to %s (heard it on the network)" % ", ".join(a[0] for a in dests))
        for d in dests:
            try:
                sock.sendto(pkt, d)
            except OSError as e:
                if seq == 0:
                    self.log("LAN send to %s failed: %s" % (d[0], e))

    def run(self):
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.5)
        try:
            sock.bind(("", self.port))
        except OSError as e:
            self.log("LAN TEST ERROR: can't use UDP port %d (%s). Is another HF Courier open on this PC?"
                     % (self.port, e))
            return
        threading.Thread(target=self._rx_thread, args=(sock,), daemon=True).start()
        self.log("%s: no radio is used. Sending to %s, port %d, noise %s." % (
            "SIMULATION" if sim_locked(self.cfg) else "LAN TEST MODE",
            "the whole network (then straight to each HF Courier PC it hears)" if self.dests[0][0] == "255.255.255.255"
            else ", ".join(d[0] for d in self.dests),
            self.port, ("SNR %s dB" % self.cfg.get("net_snr")) if self.sigma else "off"))
        self.log("If Windows asks about network access for Python, click Allow (Private networks).")
        n = FS // 10
        t_next = time.monotonic()
        seq = 0
        tx = None
        last_hello = 0.0
        while self.running:
            while True:
                try:
                    cmd, args = self.cmd_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    getattr(self.engine, "cmd_" + cmd)(*args)
                except Exception as e:
                    self.log("command %s failed: %s" % (cmd, e))
            t_next += 0.1
            d = t_next - time.monotonic()
            if d > 0:
                time.sleep(d)
            elif d < -1.0:
                self._stalled = getattr(self, "_stalled", 0.0) - d
                t_next = time.monotonic()      # fell behind (PC busy): resync
            now = time.monotonic()
            if now - getattr(self, "_lag_said", 0.0) > 10.0 and (getattr(self, "_dropped", 0) or
                                                                 getattr(self, "_stalled", 0.0)):
                self._lag_said = now           # 2.0.4: say it, so a slow PC shows in the log
                self.log("LAN: this PC fell behind - %s%s" % (
                    ("dropped %.1f s of received audio" % (self._dropped / FS)) if getattr(self, "_dropped", 0) else "",
                    ("%sthe audio loop stalled %.1f s" % ("; " if getattr(self, "_dropped", 0) else "", self._stalled))
                    if getattr(self, "_stalled", 0.0) else ""))
                self._dropped, self._stalled = 0, 0.0
            if now - getattr(self, "_net_said", 0.0) > 10.0 and (self._lost or self._dups):
                self._net_said = now           # 2.0.5: say what the network did, so Wi-Fi trouble shows
                self.log("LAN: %s%s" % (
                    ("%d packets from the other PC were lost on the way and filled with silence (Wi-Fi?)" % self._lost)
                    if self._lost else "",
                    ("%s%d packets arrived twice and the copies were ignored (is this PC on cable and Wi-Fi?)"
                     % ("; " if self._lost else "", self._dups)) if self._dups else ""))
                self._lost = self._dups = 0
            if now - last_hello > 2.0:         # let a band simulator know we're here
                last_hello = now
                hello = json.dumps(dict(call=self.cfg.get("call", "N0CALL"), port=self.port,
                                        noise=str(self.cfg.get("net_snr", "")).strip(),
                                        version=VERSION)).encode()
                for dd in self.dests:
                    try:
                        sock.sendto(b"HFLH" + self.me + hello, dd)
                    except OSError:
                        pass
            y = self._mix(n)
            if tx is None:
                try:
                    if len(y):
                        self.engine.feed(y, now)
                        if not self.cfg.get("low_power"):
                            self._waterfall(y)
                    a = self.engine.poll_tx(now)
                except Exception as e:
                    self._error(e)
                    self.engine.tx_busy = False
                    a = None
                if a is not None:
                    lead = np.zeros(int(float(self.cfg.get("txdelay", 0.15)) * FS), np.float32)
                    tx = [np.concatenate([lead, a]), 0]
            if tx is not None:                 # stream our transmission in real time
                a, p = tx
                chunk = a[p:p + n]
                for q in range(0, len(chunk), LAN_PKT):     # 2.0.5: two small packets, never split
                    self._send(sock, chunk[q:q + LAN_PKT], seq)
                    seq += 1
                p += n
                if p >= len(a):
                    tx = None
                    with self.blk:              # half duplex: forget what arrived while we sent
                        self.bufs.clear()
                        self.playing.clear()
                    self.engine.tx_done(time.monotonic())
                else:
                    tx[1] = p
        sock.close()


# ------------------------------------------------------------------ group roster (CSV)
def parse_roster_csv(path):
    """Read a group roster CSV (any column order). Needs a 'Callsign' column;
    uses Region, Name, Role, Tier, State/Province, GRID6 when present.
    Returns list of dicts, duplicates removed, file order kept."""
    import csv
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        rows = list(csv.reader(f))
    hi = None
    for i, r in enumerate(rows[:20]):
        if any(c.strip().lower() in ("callsign", "call sign", "call") for c in r):
            hi = i
            break
    if hi is None:
        raise ValueError("no 'Callsign' column found")
    head = [c.strip().lower() for c in rows[hi]]

    def col(*names):
        for n in names:
            if n in head:
                return head.index(n)
        return None
    ci = col("callsign", "call sign", "call")
    cols = dict(region=col("region", "net", "group"), name=col("name", "first name"), role=col("role"),
                tier=col("tier"), state=col("state/province", "state", "province"),
                grid=col("grid6", "grid", "grid square", "locator"))
    out, seen = [], set()
    for r in rows[hi + 1:]:
        if ci >= len(r):
            continue
        call = valid_call(r[ci])
        if not call or call in seen:
            continue
        seen.add(call)
        d = dict(call=call)
        for k, j in cols.items():
            d[k] = r[j].strip() if j is not None and j < len(r) else ""
        out.append(d)
    return out


def rollcall_order(stations):
    """Hubs first, then alternate hubs, then everyone else in file order."""
    rank = {"hub": 0, "alt-hub": 1}
    return [d["call"] for d in sorted(stations, key=lambda d: rank.get(d.get("role", "").lower(), 2))]


# ------------------------------------------------------------------ settings
CFG_PATH = os.path.join(os.path.expanduser("~"), ".hfcourier.json")
OLD_CFG_PATH = os.path.join(os.path.expanduser("~"), ".hflink.json")   # 2.0.0: HFLink is now HF Courier
DEFAULTS = dict(call="N0CALL", in_dev=None, out_dev=None, rate=48000, ptt="auto", ptt_line="", ptt_from="",
                js8_channels=False, slow_pc=False, theme="Olive drab",
                retries=3, partial_hours=48, wf_smooth="Medium", wf_marks=True, test_log=False, ask_long_min=8, show_tips=True, upd_auto=True,
                lim_snr=-5.0, lim_path_snr=-3.0, lim_time_min=7.0, lim_size_kb=5.0, lim_cool_min=5.0, lim_duty=50.0, fldigi_on=False, fldigi_host="127.0.0.1",
                fldigi_port=7362, flmsg_path="", flmsg_copy=False,
                low_power=False, auto_setup_done=False,
                flrig_host="127.0.0.1", flrig_port=12345, port="COM3",
                txdelay=0.15, tail=0.05, tx_level=0.5, start_level=2, max_level=8, levels_version=2, ptt_ok=False,
                flrig_autostart=True, flrig_path="",
                resp_timeout=5.0, idle_disc_min=15, auto_checkin=True, rc_reports=True, checkin_text="",
                id_interval_min=10, id_at_end=True, freqs="", js8_enabled=True, share_files=True,
                js8_host="127.0.0.1", js8_port=2442, auto_hfl=True, js8_timing=False, callout_remind_min=0,
                callout_auto_min=0, ask_callout_qsy=True, callout_after_missed=False, hold_hours=24,
                auto_pickup=False, wl_on=False, wl_extra="",
                rollcall_text=RC_TEXT, open_slots=7, roster=[],
                audio_mode="card", net_snr="10", net_peers="", net_port=47011,
                license_class="General", freq_unknown="block",
                emergency_until=0, arbiter_on=False, arbiter_port=7390,
                courier_dir="", flamp_dir="", flmsg_dir="", shared=[], shared_asked=[],
                network=False, max_hops=3, group=[], rc_list="Heard stations",
                rx_dir=os.path.join(os.path.expanduser("~"), "HFCourier", "received"))


def load_cfg():
    cfg = dict(DEFAULTS)
    if not os.path.exists(CFG_PATH) and os.path.exists(OLD_CFG_PATH):
        try:                                # 2.0.0: keep the settings from the HFLink days (copied, not moved)
            shutil.copyfile(OLD_CFG_PATH, CFG_PATH)
        except Exception:
            pass
    try:
        with open(CFG_PATH) as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    cfg["emergency_until"] = 0      # EMERGENCY never survives a restart
    cfg.pop("send_ok", None)
    if cfg.get("ptt") == "flrig" and not cfg.get("ptt_v2"):   # older versions: switch to auto (still flrig)
        cfg["ptt"] = "auto"
    cfg["ptt_v2"] = True
    if cfg.get("timing_v") != 2:            # 1.9.8: no waiting for JS8 periods (was up to 15 s)
        cfg["js8_timing"] = False
        cfg["timing_v"] = 2
    if cfg.get("levels_version") != 2:      # settings from the old 5-level version
        cfg["max_level"] = NLEVELS
        cfg["levels_version"] = 2
    _wl_migrate(cfg)
    return cfg


def _wl_migrate(cfg):
    """2.0.4: the white list is a checkbox. An old explicit 'roster' choice keeps it on; the old
    'auto' (which switched on by itself when a roster was imported) and 'everyone' leave it off."""
    if "wl_mode" in cfg:
        if "wl_on" not in cfg:
            cfg["wl_on"] = cfg.get("wl_mode") == "roster"
        cfg.pop("wl_mode", None)
    return cfg


def save_cfg(cfg):
    out = {k: v for k, v in cfg.items() if k not in ("emergency_until", "emergency_basis", "send_ok")}   # memory only
    with open(CFG_PATH, "w") as f:
        json.dump(out, f, indent=2)


# ------------------------------------------------------------------ GUI
# 1.9.15: tooltips (what the button does; second line: whether it uses JS8Call, how and why)
TIPS = {
    "Connect": ("Links to the station in the Call box for live keyboard chat. Messages and files don't need it. "
                "Red while linked: press to disconnect.",
                "HF Courier's own signal: a live link needs HF Courier's speed and error correction."),
    "Abort": ("Stops what HF Courier is transmitting or trying to send, right now.", ""),
    "HFC? Roll Call": ("Asks which HF Courier stations are on the air. Stations check in, and you get a list with "
                       "their signals.",
                       "On HF Courier's own signal first (about 30 seconds, up to 14 answers at once), so every "
                       "station can answer. If JS8Call is open it asks there too, for weaker stations."),
    "Call Out": ("Tells HF Courier stations you're on the air and which stations you hear. Sends once.",
                 "On HF Courier's own signal first, then through JS8Call if it's open, so everyone can hear it."),
    "Find": ("Searches the network for a path to the station in the Call box. Only stations that can reach it "
             "answer.",
             "On HF Courier's own signal first. If nobody answers and JS8Call is open, it asks there too, so a "
             "weak station can still be found."),
    "EMERGENCY": ("Puts your station first in line to transmit. It still waits for whoever is sending now to finish. "
                  "Stays on until you turn it off or restart HF Courier.", ""),
    "Forms": ("FLMSG forms you've received. Open one in FLMSG.", ""),
    "Network": ("ON: your station relays and answers for others automatically. OFF: nothing goes out unless "
                "you press something.",
                "Other stations aren't told your setting. With OFF, your station simply stays quiet."),
    "Settings": ("Your callsign, radio, frequencies, limits, folders and look.", ""),
    "Freq": ("Pick a frequency. HF Courier tunes the radio through flrig.", ""),
    "Radio": ("Opens the radio panel: a big frequency readout you can tune by scrolling over a digit, band "
              "buttons from your frequency table, the mode, and meters if your radio reports them.",
              "Everything goes through flrig. The frequency only changes when you scroll, type or click."),
    "Edit": ("Your frequency table: add, change, delete or reorder frequencies with a description.", ""),
    "Ch 3-4": ("Also uses channels 3 and 4 (1800 and 2400 Hz) for more room. Turn off for radios with "
               "narrow filters.", ""),
    "Low power": ("For slow computers: waterfall off, simpler pop-up windows, fewer screen updates. Everything on "
                  "the air still works.", ""),
    "Updates": ("Looks on the internet for a newer HF Courier. If there is one, it asks before installing it and "
                "restarting.", "Uses the internet only, never the radio."),
    "TX drive": ("Audio level going to the radio, remembered per band. Set it so the ALC barely moves.", ""),
    "Tune": ("Sends a steady tone so you can set your power. Press again to stop.", "HF Courier's own tone."),
    "Shared files": ("Choose which files other stations can ask you for (Get file): from your HF Courier, "
                     "FLAMP and FLMSG folders (Settings > Shared files) or any other file. Nothing is shared "
                     "until you add it.", "HF Courier's own signal when someone asks for one."),
    "Auto ALC adjust": ("Finds the TX drive for ALC 0 by itself: a steady tone starts with the drive at 0 and "
                        "comes up until the radio's ALC moves, then backs off. Only HF Courier's own TX drive "
                        "changes - nothing in the radio. Press again to stop.",
                        "HF Courier's own tone. Needs a radio whose ALC HF Courier can read through flrig; "
                        "if it can't, it tells you and nothing is sent."),
    "Send now": ("Another program is transmitting on this radio, or the Arbiter hasn't said go yet. "
                 "Click to transmit right away anyway.", ""),
    "Radio frequency": ("Your radio's frequency, read from flrig. Click the top half of a digit to go up, the "
                        "bottom half to go down, or scroll over it. Click a digit, then use the arrow keys. The "
                        "radio only changes when you do this.", "Tunes the radio through flrig, not JS8Call."),
    "Radio power": ("Your radio's power setting. Scroll over it to change it 1 W at a time, click the top or "
                    "bottom half for 5 W, or double-click to type it.", "Through flrig. Some radios don't let "
                    "flrig set power: then it only shows."),
    "Radio TX/RX": ("RX = receiving. TX = transmitting (HF Courier, JS8Call or another program). WAIT = "
                    "waiting for the Arbiter's go.", "Read from HF Courier, JS8Call and flrig."),
    "Radio meters": ("S-meter on receive; power out, SWR and ALC while transmitting, if your radio reports "
                     "them through flrig. SWR turns amber above 2:1 and red above 3:1; ALC turns amber above 0. "
                     "Off in Low power.", "Display only. Read from flrig."),
    "Roll call list": ("What this list shows: who is on the network now, every station heard, or your roster. A roll call asks everyone on the air, whatever is picked here.", ""),
    "Import CSV": ("Load your group's roster file. It stays on your computer only.", ""),
    "Forget selected": ("Removes the selected station from this list.", ""),
    "Move up": ("Changes the station's turn in the roll call.", ""),
    "Move down": ("Changes the station's turn in the roll call.", ""),
    "Report a problem": ("Saves a zip of the log and settings where you choose. Send it to K7VDA on Telegram.", ""),
    "Message": ("Type a short message and press Send. It goes to the station in the Call box, connecting by "
                "itself.", "HF Courier's network: it needs HF Courier's error correction."),
    "Send": ("Type a short message and press Send. It goes to the station in the Call box, connecting by "
             "itself.", "HF Courier's network: it needs HF Courier's error correction."),
    "New Message / Attach": ("Write a message with files or forms. HF Courier finds the station, through relays "
                             "if needed.", "HF Courier's network: JS8 is too slow for files."),
    "Broadcast": ("A one-way message to one station or to ALL. Nobody answers.", "HF Courier's own signal."),
    "JS8 relay": ("Sends a short text through JS8Call, passed from station to station.",
                  "Always JS8Call (CALL>CALL>CALL MSG), so it reaches stations that don't run HF Courier. "
                  "Texts only, 200 characters or less."),
    "QSY TO ?": ("Asks a station to change to another frequency with you.",
                 "JS8Call only (HC40, reply HC41): a short request that gets through on a crowded or weak band."),
    "Received files": ("Files and messages that reached you.", ""),
    "Get file": ("Asks the network for a file. Up to 4 stations can send it to you at once (theoretically), "
                 "each on its own channel. If you already have it, or part of it, HF Courier asks first.",
                 "HF Courier's own signal. Each station sends on one channel; your radio listens to all of them."),
    "Outbox": ("Your messages still waiting to go out. Retry or delete them.", ""),
    "Forward": ("Traffic other stations sent through you, waiting to go on. Press to send it now.",
                "HF Courier's network."),
    "Partial files": ("Files you've only got part of. Get just the missing blocks.", ""),
}
TIP_NOTE = ""


DATA_MODES = ("DATA", "PKT", "DIG", "USB-D", "D-U", "USBD", "RTTY-R")   # 1.9.17: data / digital modes


def is_data_mode(mode):
    m = str(mode or "").upper()
    return any(k in m for k in DATA_MODES)


def tip_key(text):
    """Button text -> TIPS key ('Outbox (3)' -> 'Outbox', 'Network: ON' -> 'Network')."""
    s = str(text or "").strip().rstrip(".").strip()
    for k in ("Network", "Low power", "Ch 3-4", "Outbox", "Forward"):
        if s.startswith(k):
            return k
    if s in ("Connect", "Disconnect"):
        return "Connect"
    if s in ("Update available", "Updating"):
        return "Updates"
    return s if s in TIPS else None


def parse_freq_mhz(s):
    """1.9.14: a frequency the way hams write it -> MHz, or None.
    7.1125, 7112.5, 7.112.5 (kHz with a dot), '7112.5 kHz', '7.1125 MHz' all give 7.1125."""
    s = str(s or "").strip().lower().replace(",", "")
    khz = "khz" in s
    s = s.replace("khz", "").replace("mhz", "").strip()
    if not s:
        return None
    parts = s.split(".")
    try:
        if len(parts) > 2:                       # 7.112.5 = 7112.5 kHz
            v = float(parts[0] + parts[1] + "." + "".join(parts[2:])) / 1000.0
        else:
            v = float(s)
            if khz or v >= 100:                  # 7112.5 or 14105 are kHz
                v /= 1000.0
    except ValueError:
        return None
    return round(v, 6) if 1.0 <= v <= 60.0 else None


def freq_table(cfg):
    """[(MHz, description), ...] from Settings: the 1.9.14 table, or the older comma list."""
    tab = cfg.get("freq_table")
    out = []
    if isinstance(tab, list):
        for row in tab:
            try:
                f = parse_freq_mhz(row[0])
            except (TypeError, IndexError):
                continue
            if f:
                out.append((f, str(row[1] if len(row) > 1 else "").strip()))
        return out
    for item in [v.strip() for v in str(cfg.get("freqs", "") or "").split(",") if v.strip()]:
        tok = item.split(None, 1)
        f = parse_freq_mhz(tok[0])
        if f:
            out.append((f, tok[1].strip() if len(tok) > 1 else ""))
    return out


def fmt_mhz(f):
    s = ("%.6f" % f).rstrip("0")
    return s + "0" if s.endswith(".") else s


def lim_label(k, v):
    v = float(v)
    if k in ("lim_snr", "lim_path_snr"):
        return "%+.0f dB" % v
    if k == "lim_time_min":
        return "%g min" % v
    if k == "lim_size_kb":
        return "%g KB" % v
    if k == "lim_cool_min":
        return "Off" if v <= 0 else "%g min" % v
    if k == "lim_duty":
        return "Off" if v <= 0 else "%g%%" % v
    return str(v)


def lim_parse(s):
    s = str(s).strip()
    if s.lower().startswith("off"):
        return 0.0
    import re as _re
    m = _re.search(r"[-+]?\d+(\.\d+)?", s)
    return float(m.group(0)) if m else 0.0


def _size(n):
    return "%d bytes" % n if n < 2000 else ("%.1f kB" % (n / 1000) if n < 2e6 else "%.1f MB" % (n / 1e6))


def _dur(sec):
    return "%.0f s" % sec if sec < 90 else ("%.0f min" % (sec / 60) if sec < 5400 else "%.1f h" % (sec / 3600))


# ------------------------------------------------------------------ themes (1.9.13)
# Dark, low-glare themes, all in one list. STOP / EMERGENCY stay red and the transmit light looks the same
# in every theme. name: (background, panel, accent, accent2, text)
THEMES = {
    "Olive drab":    ("#121410", "#1B1E17", "#7E8B5A", "#B39B72", "#D9DBCF"),
    "Desert":        ("#17150F", "#221F17", "#C2A878", "#8C7B5A", "#E6DFCF"),
    "Maritime":      ("#0F151B", "#172029", "#5F7F99", "#9AA8B5", "#D7DEE5"),
    "Brass":         ("#161B24", "#1F2633", "#C9A45C", "#7D93B0", "#E0E3E8"),
    "Hunter green":  ("#141A16", "#1C241F", "#6F9A7A", "#C9A45C", "#DFE6E0"),
    "Mahogany":      ("#1E1614", "#2A1E1B", "#B5714E", "#C9B38A", "#EAE0D8"),
    "Rose":          ("#211A22", "#2C222D", "#C98BA6", "#A89BC9", "#E8DCE4"),
    "Lavender dusk": ("#1C1A26", "#26233A", "#B4A3E0", "#8FB3C9", "#E2DEF0"),
    "Teal garden":   ("#16201F", "#1F2B2A", "#7FBFB2", "#D9A7A0", "#DDE8E5"),
    "Night (red)":   ("#0A0000", "#160404", "#9E1F1F", "#7A1818", "#C83A3A"),
}
DEFAULT_THEME = "Olive drab"


def _mix(a, b, t):
    a = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def theme_palette(name):
    bg, panel, acc, acc2, text = THEMES.get(name, THEMES[DEFAULT_THEME])
    if str(name).startswith("Night"):
        acc = "#4A0C0C"
    return dict(BG=bg, PANEL=panel, FG=text, DIM=_mix(text, bg, 0.45), ACC=acc, ENTRY=_mix(bg, panel, 0.5),
                HOVER=_mix(panel, text, 0.08), SEL=_mix(panel, acc, 0.45), SLIDER=_mix(text, bg, 0.45),
                ACC2=acc2, ON_ACC="#E04848" if str(name).startswith("Night") else bg)


# The colors the screens were built with (the old blue-gray look): mapped to the new ones when the theme changes.
_BASE_COLORS = dict(BG="#16181c", PANEL="#1f2228", FG="#c8ccd2", DIM="#7c838d", ACC="#d08a2e", ENTRY="#262a31",
                    HOVER="#2c3038", SEL="#33373f", SLIDER="#8a919c", ACC2="#d08a2f", ON_ACC="#000001")
_cur_pal = dict(_BASE_COLORS)
BG, PANEL, FG, DIM, ACC, ENTRY = (_cur_pal[k] for k in ("BG", "PANEL", "FG", "DIM", "ACC", "ENTRY"))
GREEN, RED, BLUE = "#5fae6a", "#c0504a", "#5a8fc8"


def set_theme(name):
    """Set the module colors for theme `name`; returns {old color: new color} for recoloring open widgets."""
    global BG, PANEL, FG, DIM, ACC, ENTRY, _cur_pal
    new = theme_palette(name)
    remap = {}
    for k, old in _cur_pal.items():
        remap[old.lower()] = new[k]
    remap["#2c4a6e"] = new["SEL"]                  # selected list row
    _cur_pal = new
    BG, PANEL, FG, DIM, ACC, ENTRY = (new[k] for k in ("BG", "PANEL", "FG", "DIM", "ACC", "ENTRY"))
    return remap



# ------------------------------------------------------------------ UVLink look (CustomTkinter kit)
try:
    import customtkinter as _ctk
    import themes as _kit_themes
    from ui_kit import Kit as _Kit
except Exception:                      # not installed: HF Courier still starts, with the plain/rounded look
    _ctk = _kit_themes = _Kit = None

_CFG_MAP = {"bg": "fg_color", "background": "fg_color", "fg": "text_color", "foreground": "text_color"}
_CFG_DROP = {"activebackground", "activeforeground", "relief", "bd", "padx", "pady", "font", "style", "width",
             "highlightthickness", "borderwidth"}


def kit_compat(w, kit):
    """Lets old code call .configure(bg=, fg=, foreground=) on a kit widget: the colors are translated to the kit's."""
    orig = w.configure

    def conf(**kw):
        P = kit.P
        cmap = {PANEL.lower(): P["panel2"], DIM.lower(): P["muted"], FG.lower(): P["text"], ACC.lower(): P["accent"],
                "#5a1f1c": P["panel2"], "#f0d0cc": P["emerg"], GREEN.lower(): P["accent"], BLUE.lower(): P["accent2"],
                "#2f6b3a": P["accent"], RED.lower(): P["emerg"], BG.lower(): P["on_accent"]}
        out = {}
        for k, v in kw.items():
            if k in _CFG_DROP:
                continue
            if k in _CFG_MAP:
                k, v = _CFG_MAP[k], cmap.get(str(v).lower(), v)
            out[k] = v
        return orig(**out) if out else None
    w.configure = conf
    return w


class KitProgress:
    """prog["value"] / prog["maximum"] on top of the kit's progress bar."""
    def __init__(self, bar):
        self.bar, self.v, self.m = bar, 0.0, 1.0

    def __setitem__(self, k, val):
        if k == "value":
            self.v = float(val)
        elif k == "maximum":
            self.m = max(1.0, float(val))
        try:
            self.bar.set(min(1.0, self.v / self.m))
        except Exception:
            pass

    def pack(self, **kw):
        self.bar.pack(**kw)


class KitList:
    """The 'Stations heard' list as rounded rows (at most 100): same calls as a tk.Listbox."""
    MAX = 100

    def __init__(self, kit, master):
        self.kit, self.items, self.sel, self.rows, self._cb = kit, [], None, [], None
        self.box = kit.scroll(master)

    def pack(self, **kw):
        self.box.pack(**kw)

    def pack_forget(self):
        self.box.pack_forget()

    def bind(self, seq, fn):
        if "Double" in seq:
            self._cb = fn

    def delete(self, a, b=None):
        self.items = []
        self.sel = None

    def insert(self, where, text):
        self.items.append(text)

    def selection_set(self, i):
        self.sel = i

    def curselection(self):
        return (self.sel,) if self.sel is not None and self.sel < len(self.items) else ()

    def get(self, i):
        return self.items[i]

    def refresh(self):
        k = self.kit
        items = self.items[:self.MAX]
        if self.rows and len(self.rows) == len(items):
            # 2.0.4: same rows, new text (a station heard again): change only what changed. Rebuilding
            # every rounded row took ~0.1 s per 22 rows on a fast PC, on every frame heard, and starved
            # the audio loop on slower PCs.
            for i, (r, t) in enumerate(zip(self.rows, items)):
                if r._hfc_text != t:
                    r._hfc_lab.configure(text=t)
                    r._hfc_text = t
                want = k.P["rx"] if i == self.sel else k.P["panel2"]
                if r._hfc_sel != (i == self.sel):
                    r.configure(fg_color=want)
                    r._hfc_sel = i == self.sel
            return
        for r in self.rows:
            r.destroy()
        self.rows = []
        for i, t in enumerate(self.items[:self.MAX]):
            r = k.row(self.box, k.P["rx"] if i == self.sel else None)
            lab = k.label(r, t, 12, anchor="w")
            lab.pack(fill="x", padx=8, pady=3)
            r._hfc_lab, r._hfc_text, r._hfc_sel = lab, t, i == self.sel
            for w in (r, lab):
                w.bind("<Button-1>", lambda e, i=i: self._pick(i))
                w.bind("<Double-Button-1>", lambda e, i=i: (self._pick(i), self._cb and self._cb(e)))
            self.rows.append(r)

    def _pick(self, i):
        self.sel = i
        for j, r in enumerate(self.rows):
            r.configure(fg_color=self.kit.P["rx"] if j == i else self.kit.P["panel2"])
            r._hfc_sel = j == i


# ------------------------------------------------------------------ rounded look (1.9.13)
_UI = {}


def _rr_points(x1, y1, x2, y2, r):
    return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]


def ui_classes(tk):
    """RoundButton and RoundPanel, drawn on a Canvas (no extra package needed). Built once, when tkinter is loaded."""
    if _UI:
        return _UI["RB"], _UI["RP"]
    from tkinter import font as tkfont

    def hexc(w, c):
        try:
            r, g, b = (v // 257 for v in w.winfo_rgb(c))
            return "#%02x%02x%02x" % (r, g, b)
        except Exception:
            return "#000000"

    def parent_bg(master):
        try:
            return master.cget("bg")
        except Exception:
            return _cur_pal["BG"]

    class RoundButton(tk.Canvas):
        """A rounded button that takes the same options as tk.Button / ttk.Button."""
        _OWN = ("text", "command", "width", "font", "bg", "background", "fg", "foreground", "activebackground",
                "activeforeground", "style", "padx", "pady", "state")

        def __init__(self, master=None, text="", command=None, width=None, font=None, bg=None, fg=None,
                     activebackground=None, activeforeground=None, style=None, padx=None, pady=None,
                     state="normal", **ignored):
            tk.Canvas.__init__(self, master, highlightthickness=0, bd=0, takefocus=0, cursor="hand2",
                               background=parent_bg(master))
            self._t, self._cmd, self._wch = str(text), command, width
            self._font = font or ("Segoe UI", 10)
            self._bg, self._fg, self._ab, self._af = bg, fg, activebackground, activeforeground
            tool = style == "Tool.TButton"
            self._padx = padx if padx is not None else (8 if tool else 12)
            self._pady = pady if pady is not None else (3 if tool else 5)
            self._state, self._hover, self._down = state, False, False
            self.bind("<Enter>", lambda e: self._set(hover=True))
            self.bind("<Leave>", lambda e: self._set(hover=False, down=False))
            self.bind("<ButtonPress-1>", lambda e: self._set(down=True))
            self.bind("<ButtonRelease-1>", self._release)
            self._layout()

        def _set(self, **kw):
            for k, v in kw.items():
                setattr(self, "_" + k, v)
            self._draw()

        def _release(self, e):
            was = self._down
            self._set(down=False)
            if was and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
                self.invoke()

        def invoke(self):
            if self._state != "disabled" and self._cmd:
                return self._cmd()

        def _layout(self):
            f = tkfont.Font(root=self, font=self._font)
            w = f.measure(self._t)
            if self._wch:
                w = max(w, f.measure("0") * int(self._wch))
            tk.Canvas.configure(self, width=w + 2 * self._padx, height=f.metrics("linespace") + 2 * self._pady)
            self._draw()

        def _draw(self):
            P = _cur_pal
            tk.Canvas.configure(self, background=parent_bg(self.master))
            self.delete("all")
            w, h = int(self.cget("width")), int(self.cget("height"))
            face = self._bg if self._bg and self._bg.lower() != P["PANEL"].lower() else P["HOVER"]
            fg = self._fg or P["FG"]
            if self._state == "disabled":
                fg, face = P["DIM"], _mix(hexc(self, parent_bg(self.master)), hexc(self, face), 0.5)
            elif self._down:
                face, fg = P["ACC2"], P["ON_ACC"]
            elif self._hover:
                face = self._ab or _mix(hexc(self, face), hexc(self, P["FG"]), 0.14)
                fg = self._af or fg
            r = min(12, h // 2)
            self.create_polygon(_rr_points(1, 1, w - 1, h - 1, r), smooth=True, fill=face, outline=face)
            self.create_text(w // 2, h // 2, text=self._t, fill=fg, font=self._font)

        def configure(self, cnf=None, **kw):
            kw = dict(cnf or {}, **kw)
            relayout = False
            for k in list(kw):
                if k not in self._OWN:
                    if k in ("relief", "bd", "borderwidth", "takefocus", "cursor", "anchor", "justify",
                             "wraplength", "image", "compound", "default", "highlightthickness", "padding",
                             "underline", "textvariable", "height"):
                        kw.pop(k)
                    continue
                v = kw.pop(k)
                k = {"background": "bg", "foreground": "fg"}.get(k, k)
                attr = {"text": "_t", "command": "_cmd", "width": "_wch", "font": "_font", "bg": "_bg", "fg": "_fg",
                        "activebackground": "_ab", "activeforeground": "_af", "padx": "_padx", "pady": "_pady",
                        "state": "_state", "style": None}[k]
                if attr:
                    setattr(self, attr, str(v) if k == "text" else v)
                    relayout = relayout or k in ("text", "width", "font", "padx", "pady")
                if k == "style" and v == "Tool.TButton":
                    self._padx, self._pady, relayout = 8, 3, True
            if kw:
                tk.Canvas.configure(self, **kw)
            if relayout:
                self._layout()
            else:
                self._draw()

        config = configure

        def cget(self, key):
            m = {"text": self._t, "command": self._cmd, "state": self._state, "bg": self._bg, "fg": self._fg,
                 "background": self._bg, "foreground": self._fg, "font": self._font}
            return m[key] if key in m else tk.Canvas.cget(self, key)

        def state(self, spec=None):
            if spec is None:
                return ("disabled",) if self._state == "disabled" else ()
            for sp in spec:
                if sp == "disabled":
                    self._state = "disabled"
                elif sp == "!disabled":
                    self._state = "normal"
            self._draw()

        def instate(self, spec, callback=None):
            return ("disabled" in spec) == (self._state == "disabled")

        def _retheme(self, remap):
            for a in ("_bg", "_fg", "_ab", "_af"):
                v = getattr(self, a)
                if isinstance(v, str) and v.lower() in remap:
                    setattr(self, a, remap[v.lower()])
            self._draw()

        __setitem__ = lambda self, k, v: self.configure(**{k: v})
        __getitem__ = cget

    class RoundPanel(tk.Canvas):
        """A rounded panel. Put widgets in `.inner`, then pack/grid the panel itself."""

        def __init__(self, master, fill="PANEL", radius=14, pad=6):
            self._fillkey, self._r, self._pad = fill, radius, pad
            tk.Canvas.__init__(self, master, highlightthickness=0, bd=0, background=parent_bg(master))
            self.inner = tk.Frame(self, bg=self._fill())
            self._win = self.create_window(pad, pad, window=self.inner, anchor="nw")
            self.bind("<Configure>", self._resize)
            self.inner.bind("<Configure>", self._want)

        def _fill(self):
            return _cur_pal.get(self._fillkey, self._fillkey)

        def _want(self, e=None):
            w, h = self.inner.winfo_reqwidth() + 2 * self._pad, self.inner.winfo_reqheight() + 2 * self._pad
            if int(self.cget("width")) != w or int(self.cget("height")) != h:
                tk.Canvas.configure(self, width=w, height=h)

        def _resize(self, e=None):
            w, h = self.winfo_width(), self.winfo_height()
            self.itemconfigure(self._win, width=max(1, w - 2 * self._pad), height=max(1, h - 2 * self._pad))
            self._paint(w, h)

        def _paint(self, w=None, h=None):
            w, h = w or self.winfo_width(), h or self.winfo_height()
            self.delete("bg")
            f = self._fill()
            self.create_polygon(_rr_points(1, 1, max(w - 1, 4), max(h - 1, 4), self._r), smooth=True, fill=f,
                                outline=f, tags="bg")
            self.tag_lower("bg")

        def _retheme(self, remap=None):
            tk.Canvas.configure(self, background=parent_bg(self.master))
            self.inner.configure(bg=self._fill())
            self._paint()

    _UI["RB"], _UI["RP"] = RoundButton, RoundPanel
    return RoundButton, RoundPanel


class App:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.cfg = load_cfg()
        set_theme(self.cfg.get("theme"))
        self.RB, self.RP = ui_classes(tk)
        # 1.9.13: rounded look. Low power mode keeps the plain look (lighter on slow PCs).
        self._rounded = not self.cfg.get("low_power")
        if self._rounded:
            tk.Button = ttk.Button = self.RB
        if sim_locked(self.cfg):           # from the Virtual Net: simulation only, always
            self.cfg.update(sim_lock=True, audio_mode="lan", js8_enabled=False, auto_setup_done=True)
        self._last_user = time.monotonic()
        self.ui_q, self.cmd_q = queue.Queue(), queue.Queue()
        if sys.platform.startswith("win"):
            try:                                   # own taskbar entry and icon (not Python's)
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MRVDA.HFCourier")
            except Exception:
                pass
        self.kit = None
        if _ctk is not None and not (os.environ.get("HFCOURIER_PLAIN") or os.environ.get("HFLINK_PLAIN")):
            try:
                _ctk.set_appearance_mode("dark")
                self.root = _ctk.CTk()
                self.kit = _Kit(self.root, self.cfg.get("theme") if self.cfg.get("theme") in _kit_themes.THEMES
                                else _kit_themes.DEFAULT)
            except Exception:
                self.kit = None
        if self.kit is None:
            self.root = tk.Tk()
        self._set_icon(self.root)
        if self.kit is not None:                     # CustomTkinter puts its own icon on after 200 ms
            self.root.after(300, lambda: self._set_icon(self.root))
        self.root.title("%s %s  -  %s%s" % (APP, VERSION, self.cfg["call"], "   [SIMULATION - NOT ON THE AIR]" if sim_locked(self.cfg) else ""))
        if self.kit is None:
            self.root.configure(bg=BG)
        self.root.after(1000, self._link_tick)
        self.root.after(300, self._attach_tips)
        sw = self.root.winfo_screenwidth()
        base = 1340 if sw >= 1400 else 1290 if sw >= 1340 else 1220
        if not sim_locked(self.cfg):        # 2.0.1: wider by the radio column, so the waterfall keeps its width
            base = min(base + RADIO_COL_W + 8, max(base, sw - 40))
        sh = self.root.winfo_screenheight()          # 2.0.4: fit smaller screens (taskbar included)
        hh = max(560, min(860, sh - 90))         # 2.0.7: up to 860 (was 760: the log had no room)
        if self.kit is not None and (sw < 1200 or sh < 800):   # 2.0.7: small or short screens: 10% smaller
            _ctk.set_widget_scaling(0.9)
        self._short = sh < 860                     # short screen: shorter Stations heard, so the log shows
        self._start_w = min(base, sw)
        self.root.geometry("%dx%d+%d+0" % (min(base, sw), hh, max(0, (sw - min(base, sw)) // 2)))
        self._style()
        self.root.minsize(min(900, sw - 20), min(620, hh))
        (self._build_ctk if self.kit is not None else self._build)()
        if self.kit is None and _ctk is None:
            self.log("The UVLink look needs CustomTkinter: run  pip install customtkinter==5.2.2  (or the Install file) and restart.")
        self.wf = np.zeros((110, int(round((WF_HI - WF_LO) / (FS / 1024)))))
        self.engine = None
        self.driver = None
        self._last_wf = 0.0
        self._last_user = time.monotonic()
        if not self.cfg.get("auto_setup_done"):
            # match the station's other programs (WSJT-X / JS8Call / fldigi): sound card + PTT
            try:
                auto_setup(self.cfg, self.log)
            except Exception as e:
                self.log("Auto setup skipped: %s" % e)
            self.cfg["auto_setup_done"] = True
            save_cfg(self.cfg)
        self._start()
        self.root.after(2500, self._make_shortcut)
        self.root.after(60000, self._upd_tick)
        if self.cfg.get("low_power"):
            self.wf_c.create_text(10, 50, anchor="w", fill=DIM, font=("Segoe UI", 10),
                                  text="Waterfall off (Low power mode)")
        self._lan_look()
        if self.cfg.get("audio_mode") == "lan" and "--setup-ptt" not in sys.argv:
            self.root.after(800, lambda: self._ask(
                "lan", "LAN test mode is on",
                "HF Courier is in LAN TEST MODE: everything goes over your computer network, NOT over the radio.\n\n"
                "For real on-air operation, switch to Radio.",
                [("Switch to Radio now", self._to_radio), ("Stay in LAN test", None)]))
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self._first_run = self.cfg["call"] == "N0CALL"
        if "--setup-ptt" in sys.argv:
            self.root.after(500, self.ptt_wizard)
        elif self._first_run:
            self.root.after(300, self.settings)

    def _make_shortcut(self):
        """1.9.9 (Windows): once, put an HF Courier icon on the desktop if there isn't one."""
        if not sys.platform.startswith("win") or self.cfg.get("shortcut_done") or sim_locked(self.cfg):
            return
        self.cfg["shortcut_done"] = True
        save_cfg(self.cfg)
        here = os.path.dirname(os.path.abspath(__file__))
        bat = os.path.join(here, "Start HF Courier (Windows).bat")
        if not os.path.exists(bat):
            return
        ps = ("$d=[Environment]::GetFolderPath('Desktop'); $p=Join-Path $d 'HF Courier.lnk'; if (-not (Test-Path $p)) {"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p); $s.TargetPath='%s'; "
              "$s.WorkingDirectory='%s'; $s.IconLocation='%s'; $s.WindowStyle=7; $s.Description='HF Courier'; "
              "$s.Save(); 'made'}" % (bat.replace("'", "''"), here.replace("'", "''"),
                                      os.path.join(here, "hfcourier.ico").replace("'", "''")))
        def run():                                 # in the background: never holds up the window
            try:
                import subprocess
                r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                                   capture_output=True, text=True, timeout=30,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if "made" in (r.stdout or ""):
                    self.ui_q.put(("log", dict(text="Added an HF Courier icon to your desktop")))
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    @staticmethod
    def _set_icon(win):
        """1.9.9: the HF Courier icon (globe) on the window and the taskbar."""
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            png = os.path.join(here, "hfcourier_icon.png")
            if os.path.exists(png):
                import tkinter as tk
                win._hfl_icon = tk.PhotoImage(file=png)
                win.iconphoto(True, win._hfl_icon)
            ico = os.path.join(here, "hfcourier.ico")
            if sys.platform.startswith("win") and os.path.exists(ico):
                win.iconbitmap(default=ico)
        except Exception:
            pass

    def _style(self):
        s = self.ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=ENTRY, bordercolor=PANEL,
                    lightcolor=PANEL, darkcolor=PANEL, troughcolor=PANEL, font=("Segoe UI", 10))
        P = _cur_pal
        s.configure("TButton", background=PANEL, foreground=FG, padding=5, bordercolor=PANEL, focuscolor=PANEL)
        s.map("TButton", background=[("pressed", P["ACC2"]), ("active", P["HOVER"])],
              foreground=[("pressed", P["ON_ACC"])], bordercolor=[("focus", ACC)])
        s.configure("TEntry", fieldbackground=ENTRY, foreground=FG, insertcolor=FG)
        s.configure("TCombobox", fieldbackground=ENTRY, foreground=FG, background=PANEL, arrowcolor=FG)
        s.map("TCombobox", fieldbackground=[("readonly", ENTRY)], foreground=[("readonly", FG)])
        s.configure("Horizontal.TProgressbar", background=ACC, troughcolor=PANEL)
        s.configure("TNotebook", background=BG, bordercolor=PANEL, tabmargins=(2, 4, 2, 0))
        s.configure("TNotebook.Tab", background=PANEL, foreground=DIM, padding=(10, 4), bordercolor=PANEL,
                    lightcolor=PANEL, darkcolor=PANEL, focuscolor=PANEL)
        s.map("TNotebook.Tab", background=[("selected", ACC), ("active", P["HOVER"])],
              foreground=[("selected", P["ON_ACC"]), ("active", FG)],
              bordercolor=[("selected", ACC)], lightcolor=[("selected", ACC)], darkcolor=[("selected", ACC)])
        s.configure("Horizontal.TScale", background=_cur_pal["SLIDER"], troughcolor=ENTRY, sliderlength=14)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("Dim.TLabel", foreground=DIM)
        s.configure("Treeview", background=ENTRY, fieldbackground=ENTRY, foreground=FG, rowheight=22)
        s.configure("Treeview.Heading", background=PANEL, foreground=FG, bordercolor=PANEL, lightcolor=PANEL,
                    darkcolor=PANEL)
        s.map("Treeview", background=[("selected", _cur_pal["SEL"])], foreground=[("selected", "white")])
        self.root.option_add("*TCombobox*Listbox.background", ENTRY)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)

    def _ptt_set(self, on):
        self._tx_on = bool(on)
        if self.kit is not None:
            P = self.kit.P
            self.ptt_l.configure(text=" TX " if on else " RX ", text_color=P["tx"] if on else P["text"])
        else:
            self.ptt_l.configure(text=" TX " if on else " RX ", bg=RED if on else GREEN)

    def _build_ctk(self):
        """Main window with the UVLink kit (1.9.13): same layout and button positions as before."""
        k, tk = self.kit, self.tk
        P = k.P
        for w in self.root.winfo_children():
            if not isinstance(w, (tk.Toplevel, _ctk.CTkToplevel)):
                w.destroy()
        self.root.configure(fg_color=P["bg"])
        cp = lambda w: kit_compat(w, k)

        def btn(master, text, cmd, kind="plain", wide=None):
            b = cp(k.button(master, text, cmd, kind=kind, width=wide or max(56, int(len(text) * 7.7 + 20)), height=32))
            return b

        def lab(master, text="", small=True, **kw):
            return cp(k.label(master, text, 13 if small else 14, **kw))

        top = k.clear(self.root)
        top.pack(fill="x", padx=14, pady=(12, 4))
        lab(top, "Call:", False).pack(side="left", padx=(2, 4))
        self.call_e = k.entry(top, "", 120)
        self.call_e.pack(side="left", padx=(0, 8))
        self.conn_b = btn(top, "Connect", self.toggle_connect, "accent", wide=110)
        self.conn_b.pack(side="left", padx=(0, 6))
        btn(top, "Abort", lambda: self.cmd("abort", time.monotonic())).pack(side="left", padx=(0, 6))
        btn(top, "HFC? Roll Call", self.rollcall).pack(side="left", padx=(14, 6))
        btn(top, "Call Out", self.callout).pack(side="left", padx=(0, 6))
        btn(top, "Find", self.find).pack(side="left", padx=(0, 6))
        self.emg_b = btn(top, "EMERGENCY", self.emergency)
        self.emg_b.pack(side="left", padx=(14, 6))
        btn(top, "Forms", self.forms_window).pack(side="left", padx=(6, 6))
        btn(top, "Settings", self.settings).pack(side="right")
        self.net_b = btn(top, "Network: OFF", self.toggle_net, wide=120)
        self.net_b.pack(side="right", padx=8)

        bn = k.clear(self.root)                       # warning banners (empty = no height)
        bn.configure(height=0)
        bn.pack(fill="x", padx=14)
        self.emg_l = cp(k.label(bn, "", 14, True, color="white", fg_color=P["emerg"], corner_radius=12))
        self.lan_l = cp(k.label(bn, "", 14, True, fg_color=P["warn_bg"], corner_radius=12))
        self.link_l = k.label(self.root, "", 15, True, fg_color=P["panel2"], corner_radius=12)   # 1.9.14
        self.link_l.pack(fill="x", padx=14, pady=(2, 2))
        st = k.clear(self.root)
        st.pack(fill="x", padx=14, pady=(2, 2))
        self.ptt_l = k.pill(st, " RX ", color=P["text"])
        self.ptt_l.pack(side="left")
        self.status_l = lab(st, "idle", color=P["text"])
        self.status_l.pack(side="left", padx=10)
        self.lp_b = btn(st, "Low power: OFF", self.toggle_lp, wide=120)
        self.lp_b.pack(side="right", padx=2)
        self.ch34_b = btn(st, "Ch 3-4 OFF", self.toggle_ch34, wide=100)
        self.ch34_b.pack(side="right", padx=2)
        self._ch34_look()
        self._net_look()
        self.freq_l = lab(st, "", color=P["muted"])
        self.freq_l.pack(side="right", padx=6)
        self.freq_v = tk.StringVar(value="")
        self.freq_cb = k.option(st, ["-"], lambda v: self._pick_freq(), width=130, variable=self.freq_v)
        self.freq_cb.pack(side="right", padx=(2, 0))
        btn(st, "Radio", self.radio_window, wide=56).pack(side="right", padx=(4, 0))
        btn(st, "Edit", self.freq_table_window, wide=50).pack(side="right", padx=(4, 0))
        lab(st, "Freq (MHz):", color=P["muted"]).pack(side="right")
        self._freq_values()
        self.js8_l = lab(st, "", color=P["muted"])
        self.js8_l.pack(side="right", padx=(2, 8))
        self.tlog_l = lab(st, "", color=RED)             # 2.0.3: shows while the on-air test log is on
        self.tlog_l.pack(side="right", padx=(8, 0))
        self.cpu_l = lab(st, "", color=P["muted"])
        self.cpu_l.pack(side="right", padx=6)
        self._cpu_later()
        self.prog = KitProgress(k.progress(st, 160))
        self.prog.pack(side="right", padx=10)

        dr = k.clear(self.root)                         # TX drive: live, remembered per band
        if not sim_locked(self.cfg):
            dr.pack(fill="x", padx=14, pady=(2, 2))
        lab(dr, "TX drive:", color=P["muted"]).pack(side="left")
        self.drive_v = tk.DoubleVar(value=round(drive_level(self.cfg) * 100))
        self.drive_s = k.slider(dr, 0, 100, 100, 240, lambda v: self._drive_moved())
        self.drive_s.configure(variable=self.drive_v)
        self.drive_s.pack(side="left", padx=8)
        self.drive_l = lab(dr, "", color=P["text"], width=48)
        self.drive_l.pack(side="left")
        self.upd_b = btn(dr, "Updates", self.check_updates)      # 2.0.8
        self.upd_b.pack(side="right", padx=(6, 2))
        self._upd_look()
        self.tune_b = btn(dr, "Tune", self.tune)
        self.tune_b.pack(side="left", padx=(8, 6))
        lab(dr, "Tune sends a steady tone: set the drive so ALC barely moves (or let Auto ALC adjust do it).",
            color=P["muted"]).pack(side="left", padx=6)
        self._drive_label()

        wrow = k.clear(self.root)                       # 2.0.1: radio column beside the waterfall
        wrow.pack(fill="x", padx=14, pady=6)
        if not sim_locked(self.cfg):
            rc = tk.Frame(wrow, bg=PANEL, width=RADIO_COL_W, height=10)
            rc.pack(side="right", fill="y", padx=(6, 0))
            rc.pack_propagate(False)
            self._build_radio_col(rc)
        wf = k.frame(wrow)
        wf.pack(side="left", fill="x", expand=True)
        self.wf_c = k.canvas(wf, height=110)            # 2.0.3: no "Waterfall" heading - same size picture
        self.wf_c.pack(fill="x", padx=14, pady=14)
        self.wf_img = None

        bot = k.clear(self.root)                        # full width, under both panels
        bot.pack(side="bottom", fill="x", padx=14, pady=(4, 12))
        mid = k.clear(self.root)
        mid.pack(fill="both", expand=True, padx=14)
        right = k.frame(mid)                              # packed first: it keeps its width
        right.pack(side="right", fill="y", padx=(6, 0))
        right.configure(width=350)
        right.pack_propagate(False)
        left = k.frame(mid)
        left.pack(side="left", fill="both", expand=True)
        k.heading(left, "Messages")
        self.chat = k.textbox(left, 120)
        self.chat.configure(state="disabled")
        self.chat.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        for tag, col in (("me", P["accent"]), ("peer", P["accent2"]), ("sys", P["muted"]), ("err", P["emerg"]), ("ok", P["text"])):
            self.chat.tag_config(tag, foreground=col)

        # 2.0.7: the file buttons sit in their own group, so they can go on a second line (_wrap_files)
        row1 = k.clear(bot)
        files = k.clear(bot)
        self._bot_rows, self._bot_wrapped = (row1, files), None
        self.msg_e = k.entry(row1, "", 110)
        self.msg_e.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.msg_e.bind("<Return>", lambda e: self.send())
        btn(row1, "Send", self.send, "accent").pack(side="left", padx=(0, 4))
        btn(row1, "New Message / Attach", self.compose).pack(side="left", padx=(0, 4))
        btn(row1, "Broadcast", self.broadcast).pack(side="left", padx=(0, 4))
        btn(row1, "JS8 relay...", lambda: self.js8_relay_dialog(
            valid_call(self.call_e.get()) or "", self.msg_e.get().strip())).pack(side="left", padx=(0, 4))
        btn(row1, "QSY TO ?", self.meet).pack(side="left", padx=(0, 4))
        btn(files, "Received files", self.open_rx_dir).pack(side="left", padx=(0, 4))
        btn(files, "Shared files", self.shared_window).pack(side="left", padx=(0, 4))
        btn(files, "Get file...", self.get_file).pack(side="left", padx=(0, 4))
        self.outbox_b = btn(files, "Outbox (0)", self.outbox_window)
        self.outbox_b.pack(side="left", padx=(0, 4))
        self.fwd_b = btn(files, "Forward 0", self._fwd_click)
        self.fwd_b.pack(side="left", padx=(0, 4))
        self.fwd_b.configure(fg=DIM)
        self.part_b = btn(files, "Partial files", self.partials_window)
        self.part_b.pack(side="left")
        self._wrap_files()
        self.root.bind("<Configure>", self._wrap_files, add="+")

        lf = k.clear(right)
        lf.pack(fill="x", padx=14, pady=(12, 4))
        lab(lf, "Show:", color=P["muted"]).pack(side="left")
        self.list_v = tk.StringVar(value=self.cfg.get("rc_list", "Heard stations"))
        self.list_cb = k.option(lf, ["Heard stations"], lambda v: self._list_changed(), width=130, variable=self.list_v)
        self.list_cb.pack(side="left", padx=6)
        btn(lf, "Import CSV", self.import_csv).pack(side="right")
        self._list_values()
        self.heard = KitList(k, right)
        self.heard.box.configure(corner_radius=3)       # 2.0.7: less empty edge, more stations
        self.heard.box.configure(height=110 if getattr(self, "_short", False) else 200)
        self.heard.pack(fill="x", padx=14, pady=(0, 6))
        self.heard.bind("<Double-Button-1>", self._pick_heard)
        rb = k.clear(right)
        rb.pack(fill="x", padx=14)
        btn(rb, "Forget selected", self._forget).pack(side="left", padx=(0, 4))
        btn(rb, "Move up", lambda: self._move(-1)).pack(side="left", padx=(0, 4))
        btn(rb, "Move down", lambda: self._move(1)).pack(side="left")
        lh = k.clear(right)
        lh.pack(fill="x", padx=14, pady=(10, 4))
        lab(lh, "Log", False, bold=True).pack(side="left")
        btn(lh, "Report a problem", self.report_problem).pack(side="right")
        # 2.0.7: a very short screen gets a shorter log, so Stations heard still shows
        self.log_t = k.textbox(right, 70 if self.root.winfo_screenheight() < 800 else 120)
        self.log_t.configure(state="disabled", text_color=P["muted"])
        # 2.0.4 (2.0.7: on every screen, not only short ones): the log is packed first, from the
        # bottom, so it always has room, and Stations heard gets what's left
        self.log_t.pack(side="bottom", fill="x", padx=14, pady=(0, 14), before=lf)
        lh.pack_forget()
        lh.pack(side="bottom", fill="x", padx=14, pady=(6, 4), before=lf)
        rb.pack_forget()
        rb.pack(side="bottom", fill="x", padx=14, before=lf)
        self.heard.pack_forget()
        self.heard.pack(fill="both", expand=True, padx=14, pady=(0, 6))
        self.heard_calls = getattr(self, "heard_calls", {})
        self._draw_roster()

    def _wrap_files(self, ev=None):
        """2.0.7: the file buttons go beside the message box when the window is wide enough, and on a
        second line when it isn't (before, Outbox, Forward and Partial files were cut off)."""
        if ev is not None and ev.widget is not self.root:
            return
        try:
            row1, files = self._bot_rows
            self.root.update_idletasks() if ev is None else None
            width = self.root.winfo_width()
            if width < 300:                          # not on the screen yet
                width = self._start_w
            # 170: window edges, and room for longer names such as "Outbox (3, 1 held)"
            need = row1.winfo_reqwidth() + files.winfo_reqwidth() + 170
            if self._bot_wrapped:
                need += 30                           # don't flip back and forth at the edge
            wrap = width < need
            if wrap == self._bot_wrapped:
                return
            self._bot_wrapped = wrap
            row1.pack_forget()
            files.pack_forget()
            if wrap:
                files.pack(side="bottom", anchor="w", pady=(6, 0))
                row1.pack(side="top", fill="x")
            else:
                files.pack(side="right", padx=(8, 0))
                row1.pack(side="left", fill="x", expand=True)
        except Exception:
            pass

    def _build(self):
        tk, ttk = self.tk, self.ttk
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")
        self.ttk.Style().configure("Tool.TButton", padding=(6, 3))
        _B = ttk.Button

        class _TB(_B):            # compact toolbar buttons, sized to their text
            def __init__(s2, master=None, **kw):
                kw.setdefault("style", "Tool.TButton")
                kw.setdefault("width", len(kw.get("text", "")) + 1)
                _B.__init__(s2, master, **kw)
        ttk = type("T", (), {"Button": _TB, "Entry": ttk.Entry, "Label": ttk.Label, "Frame": ttk.Frame})
        ttk.Label(top, text="Call:").pack(side="left")
        _po, _pi = self._panel(top, "ENTRY", 10, 3)
        self.call_e = ttk.Entry(_pi, width=12)
        self.call_e.pack()
        _po.pack(side="left", padx=4)
        self.conn_b = tk.Button(top, text="Connect", command=self.toggle_connect, relief="flat", bd=0, padx=10,
                                font=("Segoe UI", 10, "bold"), bg=GREEN, fg=BG, activebackground=PANEL)
        self.conn_b.pack(side="left", padx=2)
        ttk.Button(top, text="Abort", command=lambda: self.cmd("abort", time.monotonic())).pack(side="left", padx=2)
        ttk.Button(top, text="HFC? Roll Call", command=self.rollcall).pack(side="left", padx=(14, 2))
        ttk.Button(top, text="Call Out", command=self.callout).pack(side="left", padx=2)
        ttk.Button(top, text="Find", command=self.find).pack(side="left", padx=2)
        self.emg_b = tk.Button(top, text="EMERGENCY", command=self.emergency, relief="flat", bd=0, padx=10,
                               font=("Segoe UI", 10, "bold"), bg="#5a1f1c", fg="#f0d0cc",
                               activebackground="#7a2a26", activeforeground="white")
        self.emg_b.pack(side="left", padx=(14, 2))
        ttk.Button(top, text="Forms", command=self.forms_window).pack(side="left", padx=(6, 2))
        ttk.Button(top, text="Settings", command=self.settings).pack(side="right")
        ttk = self.ttk
        self.net_b = tk.Button(top, command=self.toggle_net, relief="flat", font=("Segoe UI", 10, "bold"),
                               padx=10, activebackground=PANEL, bd=0)
        self.net_b.pack(side="right", padx=8)
        self._top_pending = True

        bn = ttk.Frame(self.root, padding=(6, 0))       # full-width warning banners (empty = no height)
        bn.pack(fill="x")
        st = ttk.Frame(self.root, padding=(6, 0))
        st.pack(fill="x")
        self.ptt_l = tk.Label(st, text=" RX ", bg=GREEN, fg=BG, font=("Segoe UI", 10, "bold"))
        self.ptt_l.pack(side="left")
        self.emg_l = tk.Label(bn, text="", bg=RED, fg="white", font=("Segoe UI", 11, "bold"))
        self.lan_l = tk.Label(bn, text="", bg="#7a4a12", fg="white", font=("Segoe UI", 11, "bold"))
        self.link_l = tk.Label(self.root, text="", bg=PANEL, fg=DIM, font=("Segoe UI", 12, "bold"), anchor="w",
                               padx=10, pady=3)                                       # 1.9.14
        self.link_l.pack(fill="x", padx=6, pady=(2, 2), before=st)
        self.status_l = ttk.Label(st, text="idle")
        self.status_l.pack(side="left", padx=10)
        self.lp_b = tk.Button(st, command=self.toggle_lp, relief="flat", font=("Segoe UI", 9, "bold"),
                              padx=8, activebackground=PANEL, bd=0)
        self.lp_b.pack(side="right", padx=2)
        self.ch34_b = tk.Button(st, command=self.toggle_ch34, relief="flat", bd=0, padx=8,
                                font=("Segoe UI", 9, "bold"), activebackground=_cur_pal["HOVER"])
        self.ch34_b.pack(side="right", padx=2)
        self._ch34_look()
        self._net_look()
        self.freq_l = ttk.Label(st, text="", style="Dim.TLabel")
        self.freq_l.pack(side="right", padx=6)
        self.freq_v = tk.StringVar(value="")
        _po, _pi = self._panel(st, "ENTRY", 10, 3)
        self.freq_cb = ttk.Combobox(_pi, textvariable=self.freq_v, width=11, state="readonly")
        self.freq_cb.pack()
        _po.pack(side="right", padx=(2, 0))
        self.freq_cb.bind("<<ComboboxSelected>>", lambda e: self._pick_freq())
        ttk.Button(st, text="Radio", command=self.radio_window).pack(side="right", padx=(4, 0))
        ttk.Button(st, text="Edit", command=self.freq_table_window).pack(side="right", padx=(4, 0))
        ttk.Label(st, text="Freq (MHz):", style="Dim.TLabel").pack(side="right")
        self._freq_values()
        self.js8_l = ttk.Label(st, text="", style="Dim.TLabel")
        self.js8_l.pack(side="right", padx=(2, 8))
        self.tlog_l = ttk.Label(st, text="", foreground=RED, font=("Segoe UI", 9, "bold"))
        self.tlog_l.pack(side="right", padx=(8, 0))
        self.cpu_l = ttk.Label(st, text="", style="Dim.TLabel")
        self.cpu_l.pack(side="right", padx=6)
        self._cpu_later()
        self.prog = ttk.Progressbar(st, length=180, mode="determinate")
        self.prog.pack(side="right", padx=10)

        dr = ttk.Frame(self.root, padding=(6, 2, 6, 0))     # TX drive: live, remembered per band
        if not sim_locked(self.cfg):                         # (no radio in a simulator window)
            dr.pack(fill="x")
        ttk.Label(dr, text="TX drive:", style="Dim.TLabel").pack(side="left")
        self.drive_v = tk.DoubleVar(value=round(drive_level(self.cfg) * 100))
        self.drive_s = tk.Scale(dr, from_=0, to=100, orient="horizontal", length=240, variable=self.drive_v,
                                showvalue=0, resolution=1, sliderlength=16, width=12, bd=0,
                                highlightthickness=0, sliderrelief="flat", bg=_cur_pal["SLIDER"], troughcolor=ENTRY,
                                activebackground=ACC, command=lambda v: self._drive_moved())
        self.drive_s.pack(side="left", padx=4)
        self.drive_l = ttk.Label(dr, text="", width=5)
        self.drive_l.pack(side="left")
        self.upd_b = tk.Button(dr, text="Updates", command=self.check_updates, relief="flat", bd=0, padx=10,
                               font=("Segoe UI", 9, "bold"), bg=PANEL, fg=FG,
                               activebackground=_cur_pal["HOVER"], activeforeground=FG)
        self.upd_b.pack(side="right", padx=(6, 2))
        self._upd_look()
        self.tune_b = tk.Button(dr, text="Tune", command=self.tune, relief="flat", bd=0, padx=10,
                                font=("Segoe UI", 9, "bold"), bg=PANEL, fg=FG,
                                activebackground=_cur_pal["HOVER"], activeforeground=FG)
        self.tune_b.pack(side="left", padx=(8, 2))
        ttk.Label(dr, text="Tune sends a steady tone: set the drive so ALC barely moves (or let Auto ALC adjust do it).",
                  style="Dim.TLabel").pack(side="left", padx=6)
        self._drive_label()

        wrow = ttk.Frame(self.root)                    # 2.0.1: radio column beside the waterfall
        wrow.pack(fill="x", padx=6, pady=4)
        if not sim_locked(self.cfg):
            rc = tk.Frame(wrow, bg=PANEL, width=RADIO_COL_W, height=10)
            rc.pack(side="right", fill="y", padx=(6, 0))
            rc.pack_propagate(False)
            self._build_radio_col(rc)
        _po, _pi = self._panel(wrow, "PANEL", 14, 5)
        self.wf_c = tk.Canvas(_pi, height=110, bg="black", highlightthickness=0)
        self.wf_c.pack(fill="x")
        _po.pack(side="left", fill="x", expand=True)
        self.wf_img = None

        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, padx=6)
        right = ttk.Frame(mid, width=300)                  # packed first: it keeps its width (1.9.9)
        right.pack(side="right", fill="y", padx=(6, 0))
        left = ttk.Frame(mid)
        left.pack(side="left", fill="both", expand=True)
        _po, _pi = self._panel(left, "PANEL", 14, 8)
        self.chat = tk.Text(_pi, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", relief="flat", highlightthickness=0,
                            font=("Consolas", 11), state="disabled")
        self.chat.pack(fill="both", expand=True)
        _po.pack(fill="both", expand=True)
        for tag, col in (("me", ACC), ("peer", BLUE), ("sys", DIM), ("err", RED), ("ok", GREEN)):
            self.chat.tag_config(tag, foreground=col)
        bot = ttk.Frame(self.root, padding=(6, 0))         # full width, under both panels (1.9.9)
        bot.pack(side="bottom", fill="x", pady=4, before=mid)
        _po, _pi = self._panel(bot, "ENTRY", 10, 3)
        self.msg_e = ttk.Entry(_pi, width=14)
        self.msg_e.pack(fill="x", expand=True)
        _po.pack(side="left", fill="x", expand=True)
        self.msg_e.bind("<Return>", lambda e: self.send())
        ttk.Button(bot, text="Send", command=self.send).pack(side="left", padx=2)
        ttk.Button(bot, text="New Message / Attach", command=self.compose).pack(side="left", padx=2)
        ttk.Button(bot, text="Broadcast", command=self.broadcast).pack(side="left", padx=2)
        ttk.Button(bot, text="JS8 relay...", command=lambda: self.js8_relay_dialog(
            valid_call(self.call_e.get()) or "", self.msg_e.get().strip())).pack(side="left", padx=2)
        ttk.Button(bot, text="QSY TO ?", command=self.meet).pack(side="left", padx=2)
        ttk.Button(bot, text="Received files", command=self.open_rx_dir).pack(side="left", padx=(10, 2))
        ttk.Button(bot, text="Shared files", command=self.shared_window).pack(side="left", padx=2)
        ttk.Button(bot, text="Get file...", command=self.get_file).pack(side="left", padx=2)
        self.outbox_b = ttk.Button(bot, text="Outbox (0)", command=self.outbox_window)
        self.outbox_b.pack(side="left", padx=2)
        self.fwd_b = tk.Button(bot, text="Forward 0", command=self._fwd_click, relief="flat", bd=0, padx=8,
                               font=("Segoe UI", 9, "bold"), bg=PANEL, fg=DIM,
                               activebackground=_cur_pal["HOVER"], activeforeground=FG)
        self.fwd_b.pack(side="left", padx=2)
        self.part_b = ttk.Button(bot, text="Partial files", command=self.partials_window)
        self.part_b.pack(side="left", padx=2)
        for w in bot.winfo_children():          # compact, sized to their text
            if isinstance(w, ttk.Button):
                w.configure(style="Tool.TButton", width=0)

        lf = ttk.Frame(right)
        lf.pack(fill="x")
        ttk.Label(lf, text="Show:", style="Dim.TLabel").pack(side="left")
        self.list_v = tk.StringVar(value=self.cfg.get("rc_list", "Heard stations"))
        _po, _pi = self._panel(lf, "ENTRY", 10, 3)
        self.list_cb = ttk.Combobox(_pi, textvariable=self.list_v, state="readonly", width=16)
        self.list_cb.pack()
        _po.pack(side="left", padx=4)
        self.list_cb.bind("<<ComboboxSelected>>", lambda e: self._list_changed())
        ttk.Button(lf, text="Import CSV", command=self.import_csv).pack(side="right")
        self._list_values()
        _po, _pi = self._panel(right, "PANEL", 14, 8)
        self.heard = tk.Listbox(_pi, bg=PANEL, fg=FG, selectbackground=_cur_pal["SEL"], relief="flat",
                                width=48, height=7 if getattr(self, "_short", False) else 13,
                                font=("Consolas", 10), highlightthickness=0)
        self.heard.pack(fill="x")
        _po.pack(fill="x")
        self.heard.bind("<Double-Button-1>", self._pick_heard)
        rb = ttk.Frame(right)
        rb.pack(fill="x", pady=(2, 0))
        ttk.Button(rb, text="Forget selected", command=self._forget).pack(side="left")
        ttk.Button(rb, text="Move up", command=lambda: self._move(-1)).pack(side="left", padx=2)
        ttk.Button(rb, text="Move down", command=lambda: self._move(1)).pack(side="left")
        lh = ttk.Frame(right)
        lh.pack(fill="x", pady=(6, 0))
        ttk.Label(lh, text="Log", style="Dim.TLabel").pack(side="left")
        ttk.Button(lh, text="Report a problem", style="Tool.TButton", command=self.report_problem).pack(side="right")
        _po, _pi = self._panel(right, "PANEL", 14, 8)
        self.log_t = tk.Text(_pi, bg=PANEL, fg=DIM, relief="flat", highlightthickness=0, width=48, font=("Consolas", 9), state="disabled")
        self.log_t.pack(fill="both", expand=True)
        _po.pack(fill="both", expand=True)
        self.heard_calls = {}
        self._draw_roster()

    # ---------------------------------------------------------- helpers
    # commands that transmit when the operator presses the button
    TX_CMDS = {"callout", "connect", "find", "forward", "get_file", "get_missing", "meet", "pickup", "retry",
               "rollcall", "send_file", "send_msg", "send_net", "send_text", "unproto"}

    def cmd(self, name, *args):
        if name not in ("prompt_again", "js8_resend"):
            self.cmd_q.put(("prompt_again", ()))
        if name in self.TX_CMDS:
            self.cmd_q.put(("op_press", ()))
        self.cmd_q.put((name, args))

    NOFILE_PREFIX = ("NOT TRANSMITTING", "Transmit blocked", "Can't transmit")

    def _file_log(self, kind, text):
        """What's shown is also saved: HF Courier/logs/YYYY-MM-DD.txt (local time). Never saved: anything
        while the EMERGENCY override is on, and HF Courier's notes about transmissions it refused."""
        if emergency_active(self.cfg):
            return
        lines = [t for t in (text if isinstance(text, list) else [text]) if not str(t).startswith(self.NOFILE_PREFIX)]
        if not lines:
            return
        try:
            d = os.path.join(app_home(self.cfg), "logs")
            os.makedirs(d, exist_ok=True)
            fn = os.path.join(d, time.strftime("%Y-%m-%d") + ".txt")
            if os.path.exists(fn) and os.path.getsize(fn) > LOG_FILE_MAX:      # 2.0.10: the newest part is kept
                os.replace(fn, fn[:-4] + "-earlier.txt")
            with open(fn, "a", encoding="utf-8") as f:
                f.write("".join("%s %s %s\n" % (time.strftime("%H:%M:%S"), kind, t) for t in lines))
        except OSError:
            pass

    def _tlog(self, event, **kv):
        """2.0.3 on-air test log (Settings > Station > On-air test log): one line per event in
        HF Courier/logs/testlog-YYYY-MM-DD.txt, times in UTC so stations can line their logs up.
        Signal reports and timing only - never message or file contents. Off during EMERGENCY."""
        if not self.cfg.get("test_log") or emergency_active(self.cfg):
            return
        try:
            d = os.path.join(app_home(self.cfg), "logs")
            os.makedirs(d, exist_ok=True)
            dial = getattr(getattr(self, "driver", None), "dial", None)
            band = band_of(dial) if dial else ""
            cols = [time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), str(self.cfg.get("call", "")),
                    "%.3f" % (dial / 1000.0) if dial else "", band or "", event]
            cols += ["%s=%s" % (k, ("%+.1f" % v) if isinstance(v, float) else v) for k, v in kv.items() if v is not None]
            fn = os.path.join(d, "testlog-%s.txt" % time.strftime("%Y-%m-%d", time.gmtime()))
            new = not os.path.exists(fn)
            with open(fn, "a", encoding="utf-8") as f:
                if new:
                    f.write("# HF Courier %s on-air test log. Columns: UTC time, station, dial kHz, band, event, "
                            "details. No message or file contents.\n" % VERSION)
                f.write("\t".join(cols) + "\n")
        except OSError:
            pass

    LOG_SAME = 20           # the same line this often within a minute, or...
    LOG_ALL = 400           # ...this many lines in a minute: the rest is only counted
    LOG_KEEP = 600          # lines the Log box keeps
    CHAT_KEEP = 5000        # lines the Messages box keeps (the log file has them all)

    def write(self, text, tag="sys"):
        self._log_flush()
        self._file_log("MSG", text)
        self.chat.configure(state="normal")
        self.chat.insert("end", time.strftime("%H:%M ") + text + "\n", tag)
        if int(self.chat.index("end").split(".")[0]) > self.CHAT_KEEP:
            self.chat.delete("1.0", "%d.0" % (self.CHAT_KEEP // 10))
        self.chat.see("end")
        self.chat.configure(state="disabled")

    def log(self, text):
        """2.0.10: lines are shown in batches, and a flood (the same line over and over) is counted, not shown."""
        text = str(text)
        now = time.monotonic()
        lf = self.__dict__.setdefault("_lf", dict(t=now, n=0, same={}, skip={}))
        if now - lf["t"] >= 60:
            self._log_minute(now)
        lf["n"] += 1
        k = lf["same"][text] = lf["same"].get(text, 0) + 1 if len(lf["same"]) < 2000 or text in lf["same"] else 1
        if k > self.LOG_SAME or lf["n"] > self.LOG_ALL:
            key = text if k > self.LOG_SAME else "other lines"
            lf["skip"][key] = lf["skip"].get(key, 0) + 1
            return
        self._log_put(text)
        if not getattr(self, "_in_poll", False):
            self._log_flush()

    def _log_put(self, text):
        self.__dict__.setdefault("_log_new", []).append(time.strftime("%H:%M:%S ") + text)
        self.__dict__.setdefault("_log_file", []).append(text)

    def _log_minute(self, now):
        """A minute is over: say what was left out, and start counting again."""
        lf = self._lf
        skip = sorted(lf["skip"].items(), key=lambda kv: -kv[1])
        lf.update(t=now, n=0, same={}, skip={})
        for text, n in skip[:5]:
            line = "(repeated %s times in the last minute) %s" % ("{:,}".format(n), text)
            if text.startswith(self.NOFILE_PREFIX):        # never in the file, repeated or not
                self.__dict__.setdefault("_log_new", []).append(time.strftime("%H:%M:%S ") + line)
            else:
                self._log_put(line)

    def _log_flush(self):
        new, files = self.__dict__.get("_log_new"), self.__dict__.get("_log_file")
        if not new:
            return
        self._log_new, self._log_file = [], []
        self._file_log("LOG", files)
        self.log_t.configure(state="normal")
        self.log_t.insert("end", "\n".join(new) + "\n")
        n = int(self.log_t.index("end").split(".")[0])
        if n > self.LOG_KEEP:
            self.log_t.delete("1.0", "%d.0" % (n - self.LOG_KEEP + 100))
        self.log_t.see("end")
        self.log_t.configure(state="disabled")

    def attended(self):
        """HF Courier never decides whether the operator is at the station (see tx_check)."""
        return True

    def _start(self):
        def emit(ev, **kw):
            self.ui_q.put((ev, kw))
        old = self.engine.export_net() if getattr(self, "engine", None) else None
        if getattr(self, "engine", None) is not None:
            self.engine._partials_dirty = True
            self.engine.save_partials()                  # partial files survive the restart
            if self.engine.fldigi is not None:
                self.engine.fldigi.stop = True
        if getattr(self, "engine", None):
            self.engine.save_net(self.engine.now_feed)
        self.cfg["state_dir"] = os.path.join(app_home(self.cfg), "state")
        self.engine = Engine(self.cfg, emit)
        self.engine.now_feed = time.monotonic()
        self.engine.policy = lambda now, span=None: tx_check(self.cfg, getattr(self.driver, "dial", None),
                                                             getattr(self.driver, "mode", None), self.attended(),
                                                             span=span or self.engine.policy_span())
        if sim_locked(self.cfg):
            self.cfg.update(audio_mode="lan", js8_enabled=False)
        cls = NetAudioDriver if self.cfg.get("audio_mode") == "lan" else AudioDriver
        self.driver = cls(self.engine, self.cfg, self.ui_q, self.cmd_q)
        if self.cfg.get("audio_mode") == "lan":
            self.engine.set_band(str(self.cfg.get("lan_band") or "LAN"))
        else:                                    # 2.0.9: always listen to JS8Call; the setting is about sending
            self.js8 = JS8Link(self.cfg, log=lambda t: self.ui_q.put(("log", dict(text=t))))
            self.engine.js8 = self.js8
        if old is not None:
            self.engine.import_net(old)                  # a restart keeps Stations heard, links, Outbox
            self.engine.load_partials()
        else:                                            # program start: what was saved on disk
            self.engine.load_net(time.monotonic())
            self.engine.load_state(time.monotonic())
            self.engine.load_partials()
        seed = self.cfg.pop("heard_seed", None)          # from the Virtual Net: a warmed-up network
        if seed:
            save_cfg(self.cfg)
            self.engine.seed_heard(seed, time.monotonic())
        self.driver.start()

    # ---------------------------------------------------------- prompts
    def _ask(self, key, title, text, buttons):
        """Non-blocking prompt; only one window per key at a time."""
        tk, ttk = self.tk, self.ttk
        self._asks = getattr(self, "_asks", {})
        w = self._asks.get(key)
        if w is not None and w.winfo_exists():
            return
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=BG)
        win.transient(self.root)
        win.attributes("-topmost", True)
        self._asks[key] = win
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        tk.Label(f, text=title, bg=BG, fg=ACC, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(f, text=text, wraplength=520, justify="left").pack(anchor="w", pady=(6, 12))
        bf = ttk.Frame(f)
        bf.pack(anchor="e")

        def mk(cmd):
            def run():
                win.destroy()
                if cmd:
                    cmd()
            return run
        for label, cmd in buttons:
            if self.kit is not None:
                self.kit.button(bf, label, mk(cmd), kind="accent" if label is buttons[0][0] else "plain",
                                width=max(90, len(label) * 9 + 24), height=32).pack(side="left", padx=3)
            else:
                ttk.Button(bf, text=label, command=mk(cmd)).pack(side="left", padx=3)
        try:
            self.root.bell()
        except Exception:
            pass

    def _to_radio(self):
        if sim_locked(self.cfg):
            self.write("This window is simulation only (opened from the Virtual Net).", "err")
            return
        self.cfg["audio_mode"] = "card"
        save_cfg(self.cfg)
        self.write("Switched to Radio (sound card).", "sys")
        self._restart()

    def outbox_window(self):
        tk, ttk = self.tk, self.ttk
        w = getattr(self, "_outbox_win", None)
        if w is not None and w.winfo_exists():
            w.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("Outbox")
        win.configure(bg=BG)
        win.geometry("760x320")
        self._outbox_win = win
        tree = ttk.Treeview(win, columns=("desc", "status"), show="headings", height=10)
        tree.heading("desc", text="Message")
        tree.heading("status", text="Status")
        tree.column("desc", width=380)
        tree.column("status", width=340)
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        self._outbox_tree = tree
        bf = ttk.Frame(win)
        bf.pack(fill="x", padx=8, pady=(0, 8))

        def sel():
            return [str(i) for i in tree.selection()]
        ttk.Button(bf, text="Retry selected", command=lambda: [self.cmd("retry", o, time.monotonic()) for o in sel()]
                   ).pack(side="left")
        ttk.Button(bf, text="Delete selected", command=lambda: [self.cmd("delete", o, 0) for o in sel()]
                   ).pack(side="left", padx=4)
        ttk.Label(bf, text="Held messages wait for a path (a Call Out tells the net you hold them) until "
                           "they're delivered, you retry or delete them, or they expire.",
                  style="Dim.TLabel").pack(side="left", padx=10)
        self._fill_outbox(getattr(self, "_outbox_rows", []))

    # ---------------------------------------------------------- Forward box (held traffic) + Archive
    def forward_window(self):
        tk, ttk = self.tk, self.ttk
        w = getattr(self, "_fwd_win", None)
        if w is not None and w.winfo_exists():
            w.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("Forward box")
        win.configure(bg=BG)
        win.geometry("860x380")
        self._fwd_win = win
        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        f1, f2 = ttk.Frame(nb, padding=6), ttk.Frame(nb, padding=6)
        nb.add(f1, text="Held for other stations")
        nb.add(f2, text="Archive")
        cols = ("qid", "dest", "src", "size", "held", "note")
        t1 = ttk.Treeview(f1, columns=cols, show="headings", height=9)
        for c, txt, wd in (("qid", "Queue ID", 80), ("dest", "D2D (to)", 100), ("src", "From", 90),
                           ("size", "Size", 70), ("held", "Held", 80), ("note", "Note", 380)):
            t1.heading(c, text=txt)
            t1.column(c, width=wd)
        t1.pack(fill="both", expand=True)
        self._fwd_tree = t1
        bf = ttk.Frame(f1)
        bf.pack(fill="x", pady=(6, 0))
        sel = lambda: [str(i) for i in t1.selection()]
        ttk.Button(bf, text="Forward selected", command=lambda: self.cmd("forward", sel(), time.monotonic())
                   ).pack(side="left")
        ttk.Button(bf, text="Forward all", command=lambda: self.cmd("forward", "all", time.monotonic())
                   ).pack(side="left", padx=4)
        ttk.Button(bf, text="Archive selected", command=lambda: self.cmd("archive", sel(), 0)).pack(side="left")
        self._pick_l = ttk.Label(bf, text="", style="Dim.TLabel")
        self._pick_l.pack(side="left", padx=10)
        self._pick_b = ttk.Button(bf, text="Get my traffic", command=self._get_pickups)
        t2 = ttk.Treeview(f2, columns=("when", "qid", "desc", "status"), show="headings", height=10)
        for c, txt, wd in (("when", "When", 130), ("qid", "Queue ID", 80), ("desc", "Message", 300),
                           ("status", "What happened", 320)):
            t2.heading(c, text=txt)
            t2.column(c, width=wd)
        t2.pack(fill="both", expand=True)
        self._arch_tree = t2
        self._fill_forward(getattr(self, "_fwd_kw", dict(rows=[], archive=[], pickups=[])))

    # ---------------------------------------------------------- 1.9.9: limits countdown, pop-ups
    def _limit_look(self):
        """Countdown on the Forward button while file traffic waits for the cooldown / TX duty limit."""
        lw = getattr(self, "_lim_wait", None)
        kw = getattr(self, "_fwd_kw", None) or dict(rows=[])
        n = len(kw["rows"])
        if lw and lw["n"] and lw["why"]:
            left = lw["until"] - time.monotonic()
            if left > 0:
                set_changed(self.fwd_b, text="Forward %d  %s" % (n, _mmss(left)), bg="#7a4a12", fg="white")
                return
        set_changed(self.fwd_b, text="Forward %d" % n, bg="#e0342c" if n else PANEL, fg="white" if n else DIM)

    def _fwd_click(self):
        lw = getattr(self, "_lim_wait", None)
        if lw and lw["n"] and lw["why"] and lw["until"] > time.monotonic():
            self._ask("limwait", "Send now anyway?",
                      "%d file transfer(s) are waiting: %s.\n\nThe cooldown and TX duty limit protect your "
                      "radio's final amplifier from long data runs. Send now anyway?" % (lw["n"], lw["why"]),
                      [("Yes, send now", lambda: (self.cmd("limit_override", time.monotonic()),
                                                  self.__dict__.__setitem__("_lim_wait", None))),
                       ("No, keep waiting", None), ("Open Forward box", self.forward_window)])
            return
        self.forward_window()

    def _popup(self, key, title, text, buttons, auto_close=None, countdown=None):
        """Dark, non-blocking pop-up (doesn't stop anything). auto_close: closes by itself after that
        many seconds. countdown: (seconds, label) shown and counted down."""
        tk, ttk = self.tk, self.ttk
        reg = self._send_asks = getattr(self, "_send_asks", {})
        w = reg.get(key)
        if w is not None and w.winfo_exists():
            return w
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=BG)
        win.transient(self.root)
        win.attributes("-topmost", True)
        reg[key] = win
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        tk.Label(f, text=title, bg=BG, fg=ACC, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(f, text=text, wraplength=480, justify="left").pack(anchor="w", pady=(6, 8))
        cd = ttk.Label(f, text="", style="Dim.TLabel")
        cd.pack(anchor="w")
        bf = ttk.Frame(f)
        bf.pack(anchor="e", pady=(8, 0))

        def mk(cmd):
            def run():
                reg.pop(key, None)
                win.destroy()
                if cmd:
                    cmd()
            return run
        for label, cmd in buttons:
            if self.kit is not None:
                self.kit.button(bf, label, mk(cmd), kind="accent" if label is buttons[0][0] else "plain",
                                width=max(90, len(label) * 9 + 24), height=32).pack(side="left", padx=3)
            else:
                ttk.Button(bf, text=label, command=mk(cmd)).pack(side="left", padx=3)
        end = time.monotonic() + (countdown[0] if countdown else (auto_close or 0))

        def tick():
            if not win.winfo_exists():
                return
            left = end - time.monotonic()
            if countdown:
                cd.configure(text=countdown[1] % max(0, left))
            if (auto_close or countdown) and left <= 0:
                if auto_close:
                    reg.pop(key, None)
                    win.destroy()
                return
            win.after(500, tick)
        if auto_close or countdown:
            tick()
        try:
            self.root.bell()
        except Exception:
            pass
        return win

    def _ask_send(self, kw):
        key = kw["key"]
        yes = lambda: self.cmd("answer", key, True, time.monotonic())
        no = lambda: self.cmd("answer", key, False, time.monotonic())
        cd = None
        if kw.get("auto_s"):
            cd = (kw["auto_s"], "Goes ahead by itself in %.0f s (Network is ON).")
        elif kw.get("expires_s"):
            cd = (kw["expires_s"], "This question closes in %.0f s.")
        label = "Check in" if key == "checkin" else ("Resume" if key.startswith("resume:") else "Yes, send")
        w = self._popup(key, kw.get("title") or "Send now?", kw["text"], [(label, yes), ("No", no)], countdown=cd)
        self.log("Question: %s" % kw["text"])
        w.protocol("WM_DELETE_WINDOW", lambda: (self._send_asks.pop(key, None), w.destroy(), no()))

    def _have_skip(self, kw):
        lines = ["Not sent: %s - %s (%s)" % (it["oid"], it["why"], _size(it["size"])) for it in kw["items"]]
        mins = kw.get("saved_s", 0) / 60.0
        text = "\n".join(lines) + "\n\nSaved about %s on the air." % (
            ("%.0f minutes" % mins) if mins >= 1.5 else "a minute")
        for ln in lines:
            self.write(ln, "sys")
        self._popup("have:%s" % time.monotonic(), "Already there - not sent", text, [("OK", None)], auto_close=30)

    def _get_pickups(self):
        for h in (getattr(self, "_fwd_kw", {}) or {}).get("pickups", []):
            self.cmd("pickup", h, time.monotonic())

    def _fill_forward(self, kw):
        self._fwd_kw = kw
        self._limit_look()
        t1 = getattr(self, "_fwd_tree", None)
        if t1 is None or not t1.winfo_exists():
            return
        t1.delete(*t1.get_children())
        for r in kw["rows"]:
            h = r["held"]
            t1.insert("", "end", iid=r["oid"], values=(r["oid"], r["dst"], r["src"], _size(r["size"]),
                                                       ("%.0f min" % (h / 60)) if h < 7200 else ("%.1f h" % (h / 3600)),
                                                       r.get("note", "")))
        pk = kw.get("pickups", [])
        self._pick_l.configure(text=("Holding traffic for you: %s" % ", ".join(pk)) if pk else "")
        if pk and not self._pick_b.winfo_ismapped():
            self._pick_b.pack(side="left")
        elif not pk and self._pick_b.winfo_ismapped():
            self._pick_b.pack_forget()
        t2 = self._arch_tree
        t2.delete(*t2.get_children())
        for a in reversed(kw.get("archive", [])):
            t2.insert("", "end", values=(time.strftime("%m-%d %H:%M", time.localtime(a.get("when", 0))),
                                         a.get("oid"), a.get("desc"), a.get("status")))

    # ---------------------------------------------------------- 1.9.7: channels, partial files, forms
    def _ch34_look(self):
        on = bool(self.cfg.get("js8_channels"))
        self.ch34_b.configure(text="Ch 3-4 ON" if on else "Ch 3-4 OFF", bg="#2f6b3a" if on else PANEL,
                              fg="white" if on else DIM)

    def toggle_ch34(self):
        self.cfg["js8_channels"] = not self.cfg.get("js8_channels")
        save_cfg(self.cfg)
        self._ch34_look()
        self.write("Channels 3-4 (1800 / 2400 Hz, the JS8 area) %s. HF Courier still listens before it "
                   "transmits on them." % ("ON" if self.cfg["js8_channels"] else "OFF"), "sys")

    def _cpu_tick(self):
        """HF Courier's real CPU and memory use, measured by the computer (psutil), not estimated."""
        try:
            import psutil
            p = getattr(self, "_proc", None)
            if p is None:
                p = self._proc = psutil.Process()
                p.cpu_percent(None)
            else:
                cpu = p.cpu_percent(None) / max(1, psutil.cpu_count() or 1)
                mem = p.memory_info().rss / 1e6
                self.cpu_l.configure(text="CPU %.0f%%  RAM %.0f MB" % (cpu, mem))
        except Exception:
            self.cpu_l.configure(text="(install psutil for CPU/RAM)")
            return
        self._cpu_later()

    def _cpu_later(self):
        """2.0.10: one CPU timer, however often a theme change rebuilds the window."""
        if getattr(self, "_cpu_job", None) is not None:
            try:
                self.root.after_cancel(self._cpu_job)
            except Exception:
                pass
        self._cpu_job = self.root.after(3000, self._cpu_tick)

    def partials_window(self):
        tk, ttk = self.tk, self.ttk
        w = getattr(self, "_part_win", None)
        if w is not None and w.winfo_exists():
            w.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("Partial files")
        win.configure(bg=BG)
        win.geometry("900x340")
        self._part_win = win
        fr = ttk.Frame(win, padding=8)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="Blocks of files heard on the air (any transfer) and file fills that stopped short. "
                           "Get missing blocks asks only for the blocks below that are missing.",
                  style="Dim.TLabel", wraplength=860).pack(anchor="w")
        cols = ("name", "src", "have", "missing", "map")
        t = ttk.Treeview(fr, columns=cols, show="headings", height=9)
        for c, txt, wd in (("name", "File", 170), ("src", "From", 110), ("have", "Blocks", 80),
                           ("missing", "Missing blocks", 170), ("map", "Block map (# = have)", 330)):
            t.heading(c, text=txt)
            t.column(c, width=wd)
        t.pack(fill="both", expand=True, pady=4)
        self._part_tree = t
        bf = ttk.Frame(fr)
        bf.pack(fill="x")
        sel = lambda: [str(i) for i in t.selection()]
        ttk.Button(bf, text="Get missing blocks", command=lambda: [self.cmd("get_missing", k, time.monotonic())
                                                                  for k in sel()[:1]]).pack(side="left")
        ttk.Button(bf, text="Delete", command=lambda: [self.cmd("delete_partial", k) for k in sel()]).pack(
            side="left", padx=4)
        self._fill_partials(getattr(self, "_part_rows", []))

    def _fill_partials(self, rows):
        self._part_rows = rows
        self.part_b.configure(text="Partial files (%d)" % len(rows) if rows else "Partial files")
        t = getattr(self, "_part_tree", None)
        if t is None or not t.winfo_exists():
            return
        t.delete(*t.get_children())
        for r in rows:
            t.insert("", "end", iid=r["key"], values=(r["name"], r["src"], "%d / %d" % (r["have"], r["total"]),
                                                      r["missing"][:60], r["map"][:120]))

    def _flmsg_exe(self):
        p = str(self.cfg.get("flmsg_path") or "").strip()
        if p and os.path.exists(p):
            return p
        import glob
        import shutil
        for pat in (r"C:\Program Files (x86)\flmsg*\flmsg.exe", r"C:\Program Files\flmsg*\flmsg.exe",
                    "/Applications/flmsg*.app/Contents/MacOS/flmsg"):
            hits = sorted(glob.glob(pat))
            if hits:
                return hits[-1]
        return shutil.which("flmsg")

    def open_in_flmsg(self, path):
        import subprocess
        exe = self._flmsg_exe()
        if not exe:
            self.write("FLMSG not found - set its location in Settings > FLMSG.", "err")
            return
        try:
            subprocess.Popen([exe, path])
        except OSError as e:
            self.write("Could not start FLMSG: %s" % e, "err")

    def _flmsg_received(self, path, name, data):
        self.write("    FLMSG form - open it from Forms (or it's in %s)" % path, "ok")
        if self.cfg.get("flmsg_copy"):
            try:
                d = os.path.join(os.path.expanduser("~"), "NBEMS.files", "WRAP", "recv")
                os.makedirs(d, exist_ok=True)
                txt = data.decode("latin-1", "replace")
                with open(os.path.join(d, os.path.basename(path) + ".wrap"), "w", encoding="latin-1",
                          newline="") as f:
                    f.write(make_wrap(name, txt))
            except OSError as e:
                self.write("Could not copy the form to FLMSG's folder: %s" % e, "err")

    def forms_window(self):
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title("FLMSG forms received")
        win.configure(bg=BG)
        win.geometry("700x320")
        fr = ttk.Frame(win, padding=8)
        fr.pack(fill="both", expand=True)
        t = ttk.Treeview(fr, columns=("name", "when", "size"), show="headings", height=10)
        for c, txt, wd in (("name", "Form", 380), ("when", "Received", 150), ("size", "Size", 80)):
            t.heading(c, text=txt)
            t.column(c, width=wd)
        t.pack(fill="both", expand=True, pady=4)
        d = self.cfg["rx_dir"]
        rows = []
        try:
            for fn in os.listdir(d):
                p = os.path.join(d, fn)
                if os.path.isfile(p):
                    with open(p, "rb") as f:
                        head = f.read(8)
                    if is_flmsg(fn, head):
                        rows.append((os.path.getmtime(p), fn, os.path.getsize(p)))
        except OSError:
            pass
        for mt, fn, sz in sorted(rows, reverse=True):
            t.insert("", "end", iid=fn, values=(fn, time.strftime("%m-%d %H:%M", time.localtime(mt)), _size(sz)))
        bf = ttk.Frame(fr)
        bf.pack(fill="x")
        ttk.Button(bf, text="Open in FLMSG", command=lambda: [self.open_in_flmsg(os.path.join(d, i))
                                                             for i in t.selection()[:1]]).pack(side="left")
        ttk.Label(bf, text="Send a form: New Message > attach the form file FLMSG saved." if rows else
                  "No forms yet. Forms arrive over HF Courier.",
                  style="Dim.TLabel").pack(side="left", padx=10)

    def _fill_outbox(self, rows):
        self._outbox_rows = rows
        nfail = sum(1 for r in rows if r["status"].startswith("HELD"))
        self.outbox_b.configure(text="Outbox (%d%s)" % (len(rows), ", %d held" % nfail if nfail else ""))
        tree = getattr(self, "_outbox_tree", None)
        if tree is None or not tree.winfo_exists():
            return
        tree.delete(*tree.get_children())
        for r in rows:
            tree.insert("", "end", iid=str(r["oid"]), values=("%s  %s" % (r["oid"], r["desc"]), r["status"]))

    # ---------------------------------------------------------- emergency override
    def _emg_look(self):
        if emergency_active(self.cfg):
            if float(self.cfg["emergency_until"]) == -1:
                self.emg_l.configure(text=" EMERGENCY - first in line to transmit, until you end it ")
            else:
                left = float(self.cfg["emergency_until"]) - time.time()
                self.emg_l.configure(text=" EMERGENCY - first in line to transmit, %d:%02d left " % (left // 60, left % 60))
            if not self.emg_l.winfo_ismapped():
                self.emg_l.pack(fill="x", pady=(0, 3))
            self.emg_b.configure(text="END EMERGENCY", bg=RED, fg="white")
        else:
            if self.cfg.get("emergency_until"):
                self.cfg["emergency_until"] = 0          # in memory only: never saved
            if self.emg_l.winfo_ismapped():
                self.emg_l.pack_forget()
            self.emg_b.configure(text="EMERGENCY", bg="#5a1f1c", fg="#f0d0cc")

    def rules_window(self, c=None):
        tk, ttk = self.tk, self.ttk
        c = c or country(self.cfg)
        win = tk.Toplevel(self.root)
        win.title("Rules HF Courier follows - %s" % COUNTRIES[c]["name"])
        win.configure(bg=BG)
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        tk.Label(f, text=COUNTRIES[c]["name"], bg=BG, fg=ACC, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(f, text="The radio protocol is the same in every country; only these checks and citations "
                          "change. The control operator is responsible for the station.",
                  style="Dim.TLabel", wraplength=640).pack(anchor="w", pady=(2, 8))
        for rule, what in RULES_TEXT[c]:
            tk.Label(f, text=rule, bg=BG, fg=FG, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(4, 0))
            ttk.Label(f, text=what, wraplength=640, justify="left").pack(anchor="w", padx=(12, 0))
        ttk.Button(f, text="Close", command=win.destroy).pack(anchor="e", pady=(12, 0))

    def _send_anyway(self, kw):
        """2.0.8: Send anyway on the reminder. Quiet until the frequency changes; memory only. What was
        waiting goes by itself; a held JS8Call command, Tune or Auto ALC adjust starts now."""
        d = getattr(self, "driver", None)
        dial = getattr(d, "dial", None)
        self.cfg["send_ok"] = float(dial) if dial else "unknown"
        if kw.get("js8"):
            self.cmd("js8_resend", time.monotonic())
        if d is not None and kw.get("then") == "tune":
            d.tune(True)
        elif d is not None and kw.get("then") == "alc":
            d.start_job("alc")

    def emergency(self):
        """EMERGENCY: first in line to transmit. In memory only - nothing is written to any file (no log,
        not in the settings file, not in a problem report)."""
        tk, ttk = self.tk, self.ttk
        if emergency_active(self.cfg):
            self.cfg["emergency_until"] = 0
            self._emg_look()
            return
        win = tk.Toplevel(self.root)
        win.title("EMERGENCY")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()
        f = ttk.Frame(win, padding=14)
        f.pack(fill="both", expand=True)
        tk.Label(f, text="EMERGENCY puts you first in line to transmit.", bg=BG, fg=RED,
                 font=("Segoe UI", 13, "bold")).pack(anchor="w")
        ttk.Label(f, text="Use it for emergency traffic.").pack(anchor="w", pady=(4, 10))
        row = ttk.Frame(f)
        row.pack(anchor="w", pady=(4, 2))
        ttk.Label(row, text="Keep it on for").pack(side="left")
        dur = tk.StringVar(value="until I end it")
        ttk.Combobox(row, textvariable=dur, values=["until I end it", "15 min", "30 min", "60 min", "120 min"],
                     width=14, state="readonly").pack(side="left", padx=6)

        def go():
            if dur.get().startswith("until"):
                self.cfg["emergency_until"] = -1
            else:
                self.cfg["emergency_until"] = time.time() + 60 * float(dur.get().split()[0])
            win.destroy()
            self._emg_look()

        bb = ttk.Frame(f)
        bb.pack(anchor="e", pady=(10, 0))
        ttk.Button(bb, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(bb, text="Go", command=go).pack(side="left")

    def _lan_look(self):
        if self.cfg.get("audio_mode") == "lan":
            self.freq_l.configure(text=("SIMULATION (no radio)" if sim_locked(self.cfg) else
                                        "LAN TEST MODE (no radio)") + "  noise: %s" % (
                ("SNR %s dB" % self.cfg.get("net_snr")) if str(self.cfg.get("net_snr", "")).strip() else "off"),
                foreground=ACC)
            self.lan_l.configure(text=" SIMULATION - NOT ON THE AIR (opened from the Virtual Net) "
                                 if sim_locked(self.cfg) else
                                 " LAN TEST MODE - NOT ON THE AIR (Settings > Audio goes to: Radio) ")
            if not self.lan_l.winfo_ismapped():
                self.lan_l.pack(fill="x", pady=(0, 3))
        else:
            self.freq_l.configure(text="", foreground=DIM)
            if self.lan_l.winfo_ismapped():
                self.lan_l.pack_forget()

    def _panel(self, master, fill="PANEL", radius=14, pad=6):
        """A rounded panel (or a plain frame in Low power mode): returns (outer, inner)."""
        if not self._rounded:
            f = self.tk.Frame(master, bg=_cur_pal.get(fill, fill))
            return f, f
        p = self.RP(master, fill=fill, radius=radius, pad=pad)
        return p, p.inner

    def _rebuild_ctk(self):
        """Theme change with the kit: new colors, then the whole main window is built again (what's shown is kept)."""
        keep = {}
        for n in ("chat", "log_t"):
            try:
                keep[n] = self.__dict__[n].get("1.0", "end-1c")
            except Exception:
                pass
        txt = {}
        for n in ("status_l", "freq_l", "js8_l", "cpu_l", "outbox_b", "fwd_b", "ptt_l", "emg_l", "lan_l"):
            try:
                txt[n] = self.__dict__[n].cget("text")
            except Exception:
                pass
        name = self.cfg.get("theme")
        self.kit.set_theme(name if name in _kit_themes.THEMES else _kit_themes.DEFAULT)
        call, msg = self.call_e.get(), self.msg_e.get()
        self._build_ctk()
        self.call_e.insert(0, call)
        self.msg_e.insert(0, msg)
        for n, t in keep.items():
            w = self.__dict__[n]
            w.configure(state="normal")
            w.insert("end", t)
            w.see("end")
            w.configure(state="disabled")
        for n, t in txt.items():
            if t:
                self.__dict__[n].configure(text=t)
        self._emg_look()
        self._lan_look()
        self._draw_roster()
        self.root.after(300, self._attach_tips)    # 2.0.5: the rebuilt window gets its tooltips back

    def apply_theme(self):
        """Change the colors of everything that's open, right now (1.9.13)."""
        remap = set_theme(self.cfg.get("theme"))
        self._style()
        if self.kit is not None:
            self._rebuild_ctk()
        else:
            self.root.configure(bg=BG)
        opts = ("background", "foreground", "activebackground", "activeforeground", "selectbackground",
                "selectforeground", "troughcolor", "highlightbackground", "highlightcolor", "insertbackground",
                "disabledforeground")

        def walk(w):
            if not w.winfo_class().startswith("T") or w.winfo_class() in ("Toplevel", "Text"):
                for o in opts:
                    try:
                        v = str(w.cget(o)).lower()
                    except Exception:
                        continue
                    if v in remap:
                        try:
                            w.configure(**{o: remap[v]})
                        except Exception:
                            pass
            for c in w.winfo_children():
                walk(c)
            if hasattr(w, "_retheme"):
                w._retheme(remap)
        try:
            if self.kit is None:
                walk(self.root)
            else:                      # the main window was rebuilt; recolor the open Settings / other windows
                for w in self.root.winfo_children():
                    if w.winfo_class() == "Toplevel":
                        w.configure(bg=BG)
                        walk(w)
        except Exception:
            pass

    def _restart(self):
        self._stop_driver()
        self.root.title("%s %s  -  %s%s" % (APP, VERSION, self.cfg["call"], "   [SIMULATION - NOT ON THE AIR]" if sim_locked(self.cfg) else ""))
        self._lan_look()
        self._start()

    # ---------------------------------------------------------- tooltips (1.9.15)
    def _tip_bind(self, w, key=None):
        """Show a tooltip after 3/4 s of resting the mouse on w. key=None: from the widget's text,
        looked up again each time (the Connect button turns into Disconnect)."""
        state = {}

        def hide(*_):
            j = state.pop("job", None)
            if j is not None:
                try:
                    self.root.after_cancel(j)
                except Exception:
                    pass
            tw = state.pop("win", None)
            if tw is not None:
                try:
                    tw.destroy()
                except Exception:
                    pass

        def show():
            state.pop("job", None)
            if not self.cfg.get("show_tips", True):
                return
            k = key
            if k is None:
                try:
                    k = tip_key(w.cget("text"))
                except Exception:
                    k = None
            if not k or k not in TIPS:
                return
            main, note = TIPS[k]
            hide()
            try:
                tw = self.tk.Toplevel(self.root)
                tw.withdraw()                    # 2.0.8: hidden until it's in place (it flashed at the
                tw.wm_overrideredirect(True)     # top left of the screen on Linux)
                tw.attributes("-topmost", True)
                fr = self.tk.Frame(tw, bg=PANEL, highlightthickness=1, highlightbackground=DIM, padx=9, pady=6)
                fr.pack()
                self.tk.Label(fr, text=main, bg=PANEL, fg=FG, justify="left", wraplength=340,
                              font=("Segoe UI", 10)).pack(anchor="w")
                if note:
                    self.tk.Label(fr, text=note, bg=PANEL, fg=DIM, justify="left", wraplength=340,
                                  font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 0))
                tw.update_idletasks()
                x = w.winfo_rootx()
                y = w.winfo_rooty() + w.winfo_height() + 4
                x = max(0, min(x, tw.winfo_screenwidth() - tw.winfo_reqwidth() - 4))
                if y + tw.winfo_reqheight() > tw.winfo_screenheight():
                    y = w.winfo_rooty() - tw.winfo_reqheight() - 4
                tw.geometry("+%d+%d" % (x, y))
                tw.deiconify()
                state["win"] = tw
            except Exception:
                pass

        def enter(*_):
            hide()
            state["job"] = self.root.after(750, show)
        try:
            w.bind("<Enter>", enter, "+")
            w.bind("<Leave>", hide, "+")
            w.bind("<ButtonPress>", hide, "+")
        except Exception:
            pass

    def _attach_tips(self):
        """Tooltips on every main-window button (found by their text) and a few named controls."""
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, self.tk.Toplevel):
                    continue
                txt = None
                try:
                    txt = c.cget("text")
                except Exception:
                    pass
                k = tip_key(str(txt).rstrip(":")) if txt else None
                if k:
                    self._tip_bind(c)
                    continue                         # don't also bind the button's own inner parts
                walk(c)
        try:
            walk(self.root)
        except Exception:
            pass
        for attr, k in (("freq_cb", "Freq"), ("msg_e", "Message"), ("drive_s", "TX drive"),
                        ("list_cb", "Roll call list")):
            w = getattr(self, attr, None)
            if w is not None:
                self._tip_bind(w, k)

    def toggle_connect(self):
        """1.9.14: one button - Connect when idle, Disconnect while a link is up or being made."""
        e = self.engine
        if e is not None and e.state in ("connected", "connecting", "disconnecting"):
            self.cmd("disconnect", time.monotonic())
            return
        self.connect()

    def _base_title(self):
        return "%s %s  -  %s%s" % (APP, VERSION, self.cfg["call"],
                                   "   [SIMULATION - NOT ON THE AIR]" if sim_locked(self.cfg) else "")

    def _link_look(self, st=None):
        """1.9.14: the connected sign (banner, button, window title). Called on every status and once a second."""
        if not hasattr(self, "link_l"):
            return
        if st is not None:
            self._link_st = st
        st = getattr(self, "_link_st", None) or {}
        state, peer = st.get("state", "idle"), st.get("peer")
        on = state in ("connected", "connecting", "disconnecting") and peer
        if on and state == "connected":
            if getattr(self, "_link_since", None) is None or self._link_peer != peer:
                self._link_since, self._link_peer = time.monotonic(), peer
        elif not on:
            self._link_since, self._link_peer = None, None
        if on:
            self._standby = None
            word = {"connected": "CONNECTED to", "connecting": "CONNECTING to",
                    "disconnecting": "DISCONNECTING from"}[state]
            bits = ["Ch %s" % st.get("ch", 2)]
            if st.get("snr") is not None:
                bits.append("You hear them %+.0f dB" % st["snr"])     # 2.0.9: both directions
                if st.get("them") is not None:
                    bits.append("They hear you %+.0f dB" % st["them"])
            bits.append("HF%d" % max(1, min(NLEVELS, int(st.get("level") or 1))))
            if self._link_since is not None:
                bits.append(_mmss(time.monotonic() - self._link_since))
            prog = getattr(self, "_link_prog", "")
            text = "  \u25cf  %s %s      %s%s" % (word, peer, "   ".join(bits), ("      " + prog) if prog else "")
            colors = ("#1f4d2a", "#e8ffe9")
            btxt, bcol = "Disconnect", RED
            title = "%s  -  CONNECTED %s" % (self._base_title(), peer) if state == "connected" else \
                "%s  -  %s %s" % (self._base_title(), word.split()[0], peer)
        else:
            text, colors = "  \u25cf  Not connected", (None, None)
            sb = getattr(self, "_standby", None)          # 2.0.1: more coming after the other station's cooldown
            if sb is not None:
                left = sb[1] - time.monotonic()
                if left > 0:
                    text = "  \u25cf  Not connected      Stand by for %s: %s has more for you after its cooldown" % (
                        _mmss(left), sb[0])
                    colors = ("#4d3d12", "#ffeec2")
                else:
                    self._standby = None
            btxt, bcol = "Connect", GREEN
            title = self._base_title()
        try:
            if self.kit is not None:
                P = self.kit.P
                self.link_l.configure(text=text, fg_color=colors[0] or P["panel2"],
                                      text_color=colors[1] or P["muted"], anchor="w")
            else:
                self.link_l.configure(text=text, bg=colors[0] or PANEL, fg=colors[1] or DIM)
            self.conn_b.configure(text=btxt, bg=bcol, fg="white" if on else BG)
            if self.root.title() != title:
                self.root.title(title)
        except Exception:
            pass

    def _link_tick(self):
        self._link_look()
        self.root.after(1000, self._link_tick)

    def connect(self):
        c = valid_call(self.call_e.get())
        if not c:
            self.write("Enter a valid callsign to connect to.", "err")
            return
        self.cmd("connect", c, time.monotonic())

    def send(self):
        """Connected: chat. Not connected: deliver to the station in the Call box (auto connect)."""
        t = self.msg_e.get().strip()
        if not t:
            return
        if self.engine and self.engine.state == "connected":
            self.msg_e.delete(0, "end")
            self.cmd("send_text", t)
            self.write("%s: %s" % (self.cfg["call"], t), "me")
            return
        dst = valid_call(self.call_e.get())
        if not dst:
            self.write("Type the station's callsign in the Call box (or use Broadcast for everyone).", "err")
            return
        e = self.engine
        if e is not None and e.js8_ok() and len(t) <= e.JS8_RELAY_MAX:
            now = time.monotonic()
            mp = e.my_path(dst, now)
            if mp is None or mp[0]:
                # short text that needs relays: JS8Call carries it (HF Courier suggests the chain)
                self.js8_relay_dialog(dst, t)
                return
        self.msg_e.delete(0, "end")
        self.cmd("send_msg", dst, "", t, [], time.monotonic())
        self.write("%s > %s: %s   (queued; HF Courier connects, delivers and disconnects by itself)"
                   % (self.cfg["call"], dst, t), "me")

    def js8_relay_dialog(self, dst="", text=""):
        """Short texts go through JS8Call's relay. Pick each relay from the stations heard;
        each next list narrows to the stations the previous relay reported hearing."""
        tk, ttk = self.tk, self.ttk
        e = self.engine
        if e is None or not e.js8_ok():
            self.write("JS8Call isn't connected (Settings > JS8Call).", "err")
            return
        now = time.monotonic()
        win = tk.Toplevel(self.root)
        win.title("Send through JS8Call relay")
        win.configure(bg=BG)
        win.transient(self.root)
        fr = ttk.Frame(win, padding=10)
        fr.pack(fill="both", expand=True)
        to_v = tk.StringVar(value=dst)
        rv = [tk.StringVar() for _ in range(3)]
        lab = lambda r: "%s  %+.0f dB  %s" % (r[0], r[1], fmt_age(r[2]))
        SHOW = ("JS8Call heard stations", "JS8Call stations using HF Courier")
        show_v = tk.StringVar(value=SHOW[0])                       # 1.9.14
        ttk.Label(fr, text="Show:").grid(row=0, column=2, sticky="e", padx=(12, 4))
        ttk.Combobox(fr, textvariable=show_v, values=SHOW, width=28, state="readonly").grid(
            row=0, column=3, sticky="w")
        ttk.Label(fr, text="To:").grid(row=0, column=0, sticky="w")
        to_cb = ttk.Combobox(fr, textvariable=to_v, width=14)
        to_cb.grid(row=0, column=1, sticky="w")
        boxes = []
        for i in range(3):
            ttk.Label(fr, text="Relay %d:" % (i + 1)).grid(row=1 + i, column=0, sticky="w", pady=2)
            cb = ttk.Combobox(fr, textvariable=rv[i], width=30, state="readonly")
            cb.grid(row=1 + i, column=1, columnspan=3, sticky="w", pady=2)
            boxes.append(cb)

        def choices(prev, now_):
            """Strongest first. First relay: the stations picked by Show. Later relays: stations the
            previous relay is known to hear, then the rest of the Show list."""
            pool = e.js8_heard_rows(now_, hfl_only=show_v.get() == SHOW[1])
            if prev is None:
                return pool
            known = e.js8_relay_choices(prev, now_)
            seen = {r[0] for r in known} | {prev}
            return known + [r for r in pool if r[0] not in seen]
        prev_l = ttk.Label(fr, text="", style="Dim.TLabel")
        prev_l.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 2))
        ttk.Label(fr, text="Message:").grid(row=5, column=0, sticky="nw")
        txt = tk.Text(fr, width=52, height=4, bg=PANEL, fg=FG, insertbackground=FG, wrap="word")
        txt.grid(row=5, column=1, columnspan=2, sticky="w")
        txt.insert("1.0", text)
        cnt_l = ttk.Label(fr, text="")
        cnt_l.grid(row=6, column=1, sticky="w")

        def call_of(v):
            return v.get().split()[0] if v.get().split() else ""

        def refresh(*_):
            prev = None
            to_cb["values"] = [r[0] for r in e.js8_heard_rows(time.monotonic(), hfl_only=show_v.get() == SHOW[1])]
            for i, cb in enumerate(boxes):
                rows = choices(prev, time.monotonic())
                cb["values"] = ["(none)"] + [lab(r) for r in rows]
                c = call_of(rv[i])
                if c and c != "(none)" and c not in [r[0] for r in rows]:
                    rv[i].set("")
                c = call_of(rv[i])
                if not c or c == "(none)":
                    for j in range(i + 1, 3):
                        rv[j].set("")
                        boxes[j]["values"] = []
                    break
                prev = c
            path = [call_of(v) for v in rv if call_of(v) and call_of(v) != "(none)"]
            prev_l.configure(text="Path: " + " > ".join([self.cfg["call"]] + path + [to_v.get().upper() or "?"]))
            n = len(" ".join(txt.get("1.0", "end").split()))
            cnt_l.configure(text="%d / %d characters" % (n, e.JS8_RELAY_MAX),
                            foreground=RED if n > e.JS8_RELAY_MAX else DIM)

        sug = e.js8_suggest_chain(valid_call(dst) or "", now) if dst else None
        if sug:
            prev = None
            for i, c in enumerate(sug[:3]):
                r = next((r for r in choices(prev, now) if r[0] == c), None)
                rv[i].set(lab(r) if r else c)
                prev = c
        for v in rv + [to_v, show_v]:
            v.trace_add("write", refresh)
        txt.bind("<KeyRelease>", refresh)
        refresh()
        ttk.Label(fr, text=("HF Courier suggested this chain from what it has heard." if sug else
                            "No path known yet - pick relays from the stations heard, or ask HFC? first."),
                  style="Dim.TLabel").grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 0))

        def go():
            body = " ".join(txt.get("1.0", "end").split())
            d = valid_call(to_v.get())
            if not d or not body:
                return
            if len(body) > e.JS8_RELAY_MAX:
                self.write("Over %d characters: send it with New Message instead (it goes through the "
                           "HF Courier network)." % e.JS8_RELAY_MAX, "err")
                return
            path = [call_of(v) for v in rv if call_of(v) and call_of(v) != "(none)"]
            if e.courier_only(d, time.monotonic()):            # 1.9.14: JS8 can't reach it
                from tkinter import messagebox
                if messagebox.askyesno("HF Courier only", "%s only uses HF Courier. Send it as an HF Courier message "
                                       "instead?" % d, parent=win):
                    self.cmd("send_msg", d, "", body, [], time.monotonic())
                    self.write("Message to %s queued (HF Courier): %s" % (d, body[:60]), "me")
                    self.msg_e.delete(0, "end")
                    win.destroy()
                return
            self.cmd("js8_relay", path, d, body, time.monotonic())
            self.write("%s > %s: %s   (through JS8Call%s)" % (
                self.cfg["call"], d, body, (" via " + " > ".join(path)) if path else ""), "me")
            self.msg_e.delete(0, "end")
            win.destroy()
        bf = ttk.Frame(fr)
        bf.grid(row=8, column=0, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(bf, text="Send via JS8Call", command=go).pack(side="left", padx=4)
        ttk.Button(bf, text="Cancel", command=win.destroy).pack(side="left")

    def get_file(self):
        """Ask the net for a file by name; up to two stations that have it send it at once."""
        from tkinter import simpledialog
        name = simpledialog.askstring(
            "Get file", "File name (as it is in the other stations' Received files):", parent=self.root)
        if not (name and name.strip() and self.engine):
            return
        name = name.strip()
        from tkinter import messagebox
        e = self.engine
        base = os.path.basename(name).replace("|", "_")
        parts = [k for k in getattr(e, "partials", {}) if k.split("|", 1)[0].lower() == base.lower()]
        if parts:                                                    # 2.0.1
            pt = e.partials[parts[0]]
            if not messagebox.askyesno("Get file", "You already have part of %s (%d blocks).\n\n"
                                       "Get only the missing blocks?" % (base, len(pt.get("blocks", {}))),
                                       parent=self.root):
                for k in parts:                                      # No = get all of it again
                    e.partials.pop(k, None)
        elif e._find_file(base):
            if not messagebox.askyesno("Get file", "You already have %s.\n\nGet it again?" % base, parent=self.root):
                return
        self.cmd("get_file", name, time.monotonic())

    def _on_fill(self, kw):
        w = kw["what"]
        if w == "asking":
            self.write("Asking the net for %s ..." % kw["name"], "me")
        elif w == "start":
            hs = kw["holders"]
            self.write("Getting %s (%s) from %s" % (kw["name"], _size(kw["size"]), (
                "%s on 1500 Hz and %s on 850 Hz at the same time" % (hs[0], hs[1])) if len(hs) > 1 else hs[0]), "sys")
            self.prog["maximum"], self.prog["value"] = 1, 0
        elif w == "progress":
            self.prog["maximum"], self.prog["value"] = max(1, kw["total"]), kw["got"]
        elif w == "done":
            self.write("Got %s (%s) in %.0f s" % (kw["name"], _size(kw["size"]), kw["secs"]), "ok")
            self.prog["value"] = 0
        elif w == "failed":
            self.write("Could not get %s: %s" % (kw["name"], kw["why"]), "err")
            self.prog["value"] = 0

    def shared_window(self):
        """2.0.1 "Files I share": pick files from your HF Courier / FLAMP / FLMSG folders (Settings >
        Shared files) or any other file. Only files you add here are shared (plus Received files if
        Settings > Network says so). Names are saved in your settings, never the contents."""
        tk, ttk = self.tk, self.ttk
        from tkinter import filedialog, messagebox
        old = getattr(self, "_shared_win", None)
        if old is not None and old.winfo_exists():
            old.lift()
            return
        win = tk.Toplevel(self.root)
        self._shared_win = win
        win.title("Shared files")
        win.configure(bg=BG)
        win.geometry("820x460")
        top = ttk.Frame(win, padding=8)
        top.pack(fill="both", expand=True)
        ttk.Label(top, text="Files other stations can ask you for (Get file). Nothing is shared until you add it.",
                  style="Dim.TLabel").pack(anchor="w")
        cols = ("share", "file", "folder", "size", "id")
        tv = ttk.Treeview(top, columns=cols, show="headings", height=14, selectmode="extended")
        for c, lab, w in (("share", "Shared", 70), ("file", "File", 300), ("folder", "Folder", 100),
                          ("size", "Size", 160), ("id", "ID", 60)):
            tv.heading(c, text=lab)
            tv.column(c, width=w, anchor="w")
        tv.pack(fill="both", expand=True, pady=6)
        rows = {}

        def lim_b():
            return cfg_float(self.cfg, "lim_size_kb", LIM_DEFAULTS["lim_size_kb"]) * 1024

        def shared():
            return list(self.cfg.get("shared") or [])

        def ask_once(key, lab, d, fs):
            asked = list(self.cfg.get("shared_asked") or [])
            tag = "%s|%s" % (key, d)
            if not fs or tag in asked:
                return
            asked.append(tag)
            self.cfg["shared_asked"] = asked
            if messagebox.askyesno("Shared files", "Your %s folder already has %d file%s.\n\nShare all of them?\n"
                                   "(You can stop sharing any of them here later.)" % (lab, len(fs), "" if len(fs) == 1 else "s"),
                                   parent=win):
                sh = shared()
                for pth in fs:
                    try:
                        if os.path.getsize(pth) <= lim_b() and pth not in sh:
                            sh.append(pth)
                    except OSError:
                        pass
                self.cfg["shared"] = sh
            save_cfg(self.cfg)

        def fill(first=False):
            tv.delete(*tv.get_children())
            rows.clear()
            seen, sh = set(), shared()
            listing = []
            for key, lab in SHARE_FOLDERS:
                d = share_dir(self.cfg, key)
                if not d:
                    continue
                fs = folder_files(d)
                if first:
                    ask_once(key, lab, d, fs)
                listing += [(pth, lab) for pth in fs]
            listing += [(pth, "Other") for pth in shared() if pth not in {x for x, _ in listing}]
            sh = shared()
            for pth, lab in listing:
                if pth in seen:
                    continue
                seen.add(pth)
                try:
                    size = os.path.getsize(pth)
                    fid = file_id(open(pth, "rb").read()) if size <= 2000000 else "-"
                except OSError:
                    size, fid = None, "-"
                big = size is not None and size > lim_b()
                stxt = "missing" if size is None else (_size(size) + ("  too big to send" if big else ""))
                iid = tv.insert("", "end", values=("yes" if pth in sh else "", os.path.basename(pth), lab, stxt, fid))
                rows[iid] = (pth, big)
            n = sum(1 for p_, _ in rows.values() if p_ in sh)
            cnt.configure(text="%d shared. Max file size %g KB (Settings > Limits)." % (
                n, cfg_float(self.cfg, "lim_size_kb", LIM_DEFAULTS["lim_size_kb"])))

        def share(on):
            sh = shared()
            refused = []
            for iid in tv.selection():
                pth, big = rows[iid]
                if on and big:
                    refused.append(os.path.basename(pth))
                    continue
                if on and pth not in sh:
                    sh.append(pth)
                if not on and pth in sh:
                    sh.remove(pth)                      # 2.0.1: nothing is said on the air about it
            self.cfg["shared"] = sh
            save_cfg(self.cfg)
            if refused:
                messagebox.showinfo("Shared files", "Too big to send with your file size limit:\n%s\n\n"
                                    "Raise the limit in Settings > Limits to share them." % "\n".join(refused), parent=win)
            fill()

        def add_other():
            sh = shared()
            for pth in filedialog.askopenfilenames(parent=win, title="Share files"):
                try:
                    if os.path.getsize(pth) > lim_b():
                        messagebox.showinfo("Shared files", "%s is too big to send with your file size limit."
                                            % os.path.basename(pth), parent=win)
                        continue
                except OSError:
                    continue
                if pth not in sh:
                    sh.append(pth)
            self.cfg["shared"] = sh
            save_cfg(self.cfg)
            fill()

        cnt = ttk.Label(top, text="", style="Dim.TLabel")
        cnt.pack(anchor="w")
        bb = ttk.Frame(top)
        bb.pack(fill="x", pady=(6, 0))
        ttk.Button(bb, text="Share selected", command=lambda: share(True)).pack(side="left")
        ttk.Button(bb, text="Stop sharing selected", command=lambda: share(False)).pack(side="left", padx=4)
        ttk.Button(bb, text="Browse...", command=add_other).pack(side="left", padx=4)
        for key, lab in SHARE_FOLDERS:
            def view(key=key, lab=lab):
                d = share_dir(self.cfg, key)
                if not d:
                    messagebox.showinfo("Shared files", "No %s folder set yet: Settings > Shared files > Browse." % lab,
                                        parent=win)
                    return
                try:
                    open_folder(d)
                except Exception as ex:
                    self.write("The %s folder is %s (%s)" % (lab, d, ex), "sys")
            ttk.Button(bb, text="View %s" % lab, command=view).pack(side="left", padx=(8 if key == "courier_dir" else 2, 0))
        ttk.Button(bb, text="Close", command=win.destroy).pack(side="right")
        fill(first=True)

    def open_rx_dir(self):
        d = self.cfg["rx_dir"]
        os.makedirs(d, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(d)
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", d])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            self.write("Received files are in %s (%s)" % (d, e), "sys")

    def compose(self):
        """Message window: To, Subject, text and attachments. Send queues it; no connect needed."""
        tk, ttk = self.tk, self.ttk
        from tkinter import filedialog
        win = tk.Toplevel(self.root)
        win.title("New message")
        win.configure(bg=BG)
        win.transient(self.root)
        win.geometry("660x600")
        files = []
        f = ttk.Frame(win, padding=8)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="To (callsign):").grid(row=0, column=0, sticky="w")
        to_v = tk.StringVar(value=valid_call(self.call_e.get()) or (self._sel_call() or ""))
        to_e = ttk.Entry(f, textvariable=to_v, width=16)
        to_e.grid(row=0, column=1, sticky="w", pady=3)
        ttk.Label(f, text="Subject:").grid(row=1, column=0, sticky="w")
        subj_v = tk.StringVar()
        ttk.Entry(f, textvariable=subj_v, width=60).grid(row=1, column=1, sticky="we", pady=3)
        ttk.Label(f, text="Message:").grid(row=2, column=0, sticky="nw")
        body = tk.Text(f, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", wrap="word",
                       font=("Consolas", 11), height=12)
        body.grid(row=2, column=1, sticky="nsew", pady=3)
        ttk.Label(f, text="Attachments:").grid(row=3, column=0, sticky="nw")
        att = tk.Listbox(f, bg=PANEL, fg=FG, relief="flat", height=5, font=("Consolas", 10),
                         selectbackground=_cur_pal["SEL"])
        att.grid(row=3, column=1, sticky="nsew", pady=3)
        info = ttk.Label(f, text="", style="Dim.TLabel")
        info.grid(row=5, column=1, sticky="w")
        f.columnconfigure(1, weight=1)
        f.rowconfigure(2, weight=1)

        def lim_kb():
            return cfg_float(self.cfg, "lim_size_kb", LIM_DEFAULTS["lim_size_kb"])

        def refresh():
            att.delete(0, "end")
            for n, d in files:
                att.insert("end", "%s   (%s)" % (os.path.basename(n), _size(len(d))))
            total = sum(len(d) for _, d in files) + len(body.get("1.0", "end").strip().encode())
            fb = sum(len(d) for _, d in files)
            over = files and lim_kb() > 0 and fb > lim_kb() * 1024
            if over:
                info.configure(text="Attachments %s - OVER the %g KB limit (change it below)" % (_kb(fb), lim_kb()))
                return
            est = self.engine.estimate_send(to_v.get(), total, time.monotonic()) if self.engine else None
            if est is None:
                info.configure(text="Total %s. No recent signal from %s, so no time estimate yet - try Find first." % (
                    _size(total), valid_call(to_v.get()) or "that station"))
                return
            info.configure(text=self._est_text(total, est))

        # 1.9.9: the Limits, right here too (same settings as Settings > Limits)
        lf = ttk.Frame(f)
        lf.grid(row=7, column=0, columnspan=2, sticky="we", pady=(10, 0))
        ttk.Label(lf, text="Limits:", style="Dim.TLabel").grid(row=0, column=0, sticky="w")
        lims = (("lim_path_snr", "start SNR"), ("lim_snr", "keep SNR"), ("lim_time_min", "max time"),
                ("lim_size_kb", "max size"), ("lim_cool_min", "cooldown"), ("lim_duty", "TX duty"))
        for j, (k, lab) in enumerate(lims):
            ttk.Label(lf, text=lab, style="Dim.TLabel").grid(row=0, column=1 + j, sticky="w", padx=4)
            lv = tk.StringVar(value=lim_label(k, cfg_float(self.cfg, k, LIM_DEFAULTS[k])))
            cb = ttk.Combobox(lf, textvariable=lv, values=[lim_label(k, v) for v in LIM_CHOICES[k]], width=8,
                              state="readonly")
            cb.grid(row=1, column=1 + j, sticky="w", padx=4)

            def changed(e=None, k=k, lv=lv):
                self.cfg[k] = lim_parse(lv.get())
                save_cfg(self.cfg)
                refresh()
            cb.bind("<<ComboboxSelected>>", changed)

        def add():
            for p in filedialog.askopenfilenames(parent=win, title="Attach files"):
                try:
                    d = open(p, "rb").read()
                except OSError as e:
                    self.write("Can't read %s: %s" % (p, e), "err")
                    continue
                files.append((p, d))
            refresh()

        def remove():
            for i in reversed(att.curselection()):
                files.pop(i)
            refresh()

        def send():
            dst = valid_call(to_v.get())
            text = body.get("1.0", "end").strip()
            total0 = sum(len(d) for _, d in files) + len(text.encode())
            est = self.engine.estimate_send(dst, total0, time.monotonic()) if (self.engine and dst) else None
            ask = cfg_float(self.cfg, "ask_long_min", 8)
            if est is not None and ask > 0 and est["total"] > ask * 60:
                from tkinter import messagebox
                if not messagebox.askyesno("Long send", "This will take about %s to reach %s%s.\n\nSend anyway?" % (
                        _dur(est["total"]), dst, self._est_detail(est)), parent=win):
                    return
            if not dst:
                info.configure(text="Enter a valid callsign in To.")
                return
            if not text and not files:
                info.configure(text="Write a message or attach a file.")
                return
            total = sum(len(d) for _, d in files)
            if files and lim_kb() > 0 and total > lim_kb() * 1024:
                info.configure(text="Attachments are %s, over your %g KB file size limit. Raise the limit below "
                                    "or send a smaller file." % (_kb(total), lim_kb()))
                return
            self.cmd("send_msg", dst, subj_v.get().strip(), text,
                     [(os.path.basename(n), d) for n, d in files], time.monotonic())
            names = ", ".join(os.path.basename(n) for n, _ in files)
            self.write("Message to %s queued: %s%s%s   (HF Courier connects, delivers and disconnects by itself)" % (
                dst, subj_v.get().strip() or text[:40], "  [attached: %s]" % names if names else "",
                ""), "me")
            win.destroy()

        bf = ttk.Frame(f)
        bf.grid(row=4, column=1, sticky="we")
        # 2.0.1: pick from your HF Courier / FLAMP / FLMSG folders, or Browse for any other file
        src_v, file_v = tk.StringVar(), tk.StringVar()
        dirs = {lab: share_dir(self.cfg, k) for k, lab in SHARE_FOLDERS if share_dir(self.cfg, k)}
        src_cb = ttk.Combobox(bf, textvariable=src_v, values=list(dirs), width=11, state="readonly")
        file_cb = ttk.Combobox(bf, textvariable=file_v, values=[], width=26, state="readonly")

        def src_pick(e=None):
            fs = folder_files(dirs.get(src_v.get(), ""))
            file_cb.configure(values=[os.path.basename(x) for x in fs])
            file_v.set(os.path.basename(fs[0]) if fs else "(empty folder)")
        src_cb.bind("<<ComboboxSelected>>", src_pick)

        def add_pick():
            pth = os.path.join(dirs.get(src_v.get(), ""), file_v.get())
            if not os.path.isfile(pth):
                return
            try:
                files.append((pth, open(pth, "rb").read()))
            except OSError as e:
                self.write("Can't read %s: %s" % (pth, e), "err")
            refresh()
        if dirs:
            src_cb.pack(side="left")
            file_cb.pack(side="left", padx=4)
            ttk.Button(bf, text="Attach", command=add_pick).pack(side="left")
            src_v.set(next(iter(dirs)))
            src_pick()
        ttk.Button(bf, text="Browse...", command=add).pack(side="left", padx=(8, 0))
        ttk.Button(bf, text="Remove selected", command=remove).pack(side="left", padx=4)
        bb = ttk.Frame(f)
        bb.grid(row=6, column=1, sticky="e", pady=(8, 0))
        ttk.Button(bb, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(bb, text="Send", command=send).pack(side="left")
        body.bind("<KeyRelease>", lambda e: refresh())
        to_v.trace_add("write", lambda *_: refresh())
        refresh()
        (body if to_v.get() else to_e).focus_set()

    def _est_detail(self, est):
        bits = []
        if est["hops"] > 1:
            bits.append("%d hops through %s" % (est["hops"], ", ".join(est["calls"][:-1])))
        bits.append("%d session%s" % (est["sessions"], "" if est["sessions"] == 1 else "s"))
        if est["cooldowns"]:
            bits.append("%d cooldown%s" % (est["cooldowns"], "" if est["cooldowns"] == 1 else "s"))
        return " (" + ", ".join(bits) + ")"

    def _est_text(self, total, est):
        return "%s to %s (%+.0f dB): about %s on the air, about %s to reach it%s" % (
            _size(total), est["calls"][-1], est["snrs"][0], _dur(est["air"]), _dur(est["total"]),
            self._est_detail(est))

    def broadcast(self):
        t = self.msg_e.get().strip()
        if not t:
            self.broadcast_window()
            return
        dst = valid_call(self.call_e.get()) or "ALL"
        self.msg_e.delete(0, "end")
        self.cmd("unproto", dst, t)
        self.write("%s>%s (broadcast): %s" % (self.cfg["call"], dst, t), "me")

    def broadcast_window(self):
        """1.9.14: Broadcast with nothing typed opens this window (To + Message)."""
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title("Broadcast")
        win.configure(bg=BG)
        win.transient(self.root)
        fr = ttk.Frame(win, padding=10)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="To:").grid(row=0, column=0, sticky="w")
        to_v = tk.StringVar(value=valid_call(self.call_e.get()) or "ALL")
        ttk.Combobox(fr, textvariable=to_v, values=["ALL"] + sorted(self.heard_calls), width=14).grid(
            row=0, column=1, sticky="w", pady=3)
        ttk.Label(fr, text="Message:").grid(row=1, column=0, sticky="nw")
        txt = tk.Text(fr, width=50, height=5, bg=PANEL, fg=FG, insertbackground=FG, wrap="word")
        txt.grid(row=1, column=1, sticky="we", pady=3)
        note = ttk.Label(fr, text="One-way: goes out once, nobody answers.", style="Dim.TLabel")
        note.grid(row=2, column=1, sticky="w")

        def go():
            body = " ".join(txt.get("1.0", "end").split())
            dst = valid_call(to_v.get()) or ("ALL" if to_v.get().strip().upper() == "ALL" else None)
            if not body:
                note.configure(text="Write a message first.")
                return
            if not dst:
                note.configure(text="To: ALL or a valid callsign.")
                return
            self.cmd("unproto", dst, body)
            self.write("%s>%s (broadcast): %s" % (self.cfg["call"], dst, body), "me")
            win.destroy()
        bb = ttk.Frame(fr)
        bb.grid(row=3, column=1, sticky="e", pady=(8, 0))
        ttk.Button(bb, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(bb, text="Send", command=go).pack(side="left")
        txt.focus_set()

    def send_file(self):
        from tkinter import filedialog
        if not self.engine or self.engine.state != "connected":
            self.write("Connect first to send a file.", "err")
            return
        p = filedialog.askopenfilename()
        if not p:
            return
        data = open(p, "rb").read()
        if len(data) > 2_000_000:
            self.write("File too large for HF (limit 2 MB).", "err")
            return
        self.cmd("send_file", p, data)
        self.write("Queued file %s (%d bytes)" % (os.path.basename(p), len(data)), "me")

    def _sel_call(self):
        sel = self.heard.curselection()
        if not sel:
            return None
        return self.heard.get(sel[0]).split()[1]

    def _pick_heard(self, e):
        call = self._sel_call()
        if call:
            self.call_e.delete(0, "end")
            self.call_e.insert(0, call)

    def _forget(self):
        if self.list_v.get() != "Heard stations":
            self.write("Forget / Move only change the 'Heard stations' list. Edit the CSV for group lists.", "sys")
            return
        call = self._sel_call()
        if call:
            self.heard_calls.pop(call, None)
            self.cmd("forget", call)

    def _move(self, d):
        # reorder the roster (= check-in slot order); done in the engine thread
        if self.list_v.get() != "Heard stations":
            self.write("Forget / Move only change the 'Heard stations' list. Edit the CSV for group lists.", "sys")
            return
        call = self._sel_call()
        if call:
            self.cmd("move", call, d)

    def _heard(self, call, snr, mark=""):
        self.heard_calls[call] = (time.strftime("%H:%M"), snr, mark)
        self._draw_roster()

    def _list_values(self):
        regs = sorted({d.get("region", "") for d in self.cfg.get("group", []) if d.get("region")})
        vals = ["Heard stations", NETNOW_LIST] + (["Whole group"] if self.cfg.get("group") else []) + regs
        self.list_cb.configure(values=vals)
        if self.list_v.get() not in vals:
            self.list_v.set("Heard stations")

    def _list_changed(self):
        self.cfg["rc_list"] = self.list_v.get()
        save_cfg(self.cfg)
        self._draw_roster()

    def current_list(self):
        sel = self.list_v.get()
        if sel == "Heard stations":
            return list(self.cfg.get("roster", []))
        if sel == NETNOW_LIST:                      # 2.0.9
            return [r[0] for r in getattr(self, "_netnow", [])]
        g = self.cfg.get("group", [])
        if sel != "Whole group":
            g = [d for d in g if d.get("region") == sel]
        return [c for c in rollcall_order(g) if c != self.cfg["call"]]

    def _info(self, call):
        for d in self.cfg.get("group", []):
            if d["call"] == call:
                return d
        return None

    def _who(self, call):
        d = self._info(call)
        return "%s (%s%s)" % (call, d.get("name", ""), ", " + d["region"] if d.get("region") else "") if d else call

    def _draw_roster(self):
        sel = self._sel_call()
        self.heard.delete(0, "end")
        now_ = {r[0]: r for r in getattr(self, "_netnow", [])} if self.list_v.get() == NETNOW_LIST else {}
        for i, c in enumerate(self.current_list()):
            t, s, m = self.heard_calls.get(c, ("--:--", None, ""))
            if c in now_ and now_[c][2]:            # not heard by us: net control hears it
                t, s, m = "     ", None, "via %s" % now_[c][2]
            snr = "%+5.1f dB" % s if s is not None else "        "
            d = self._info(c)
            nm = (d.get("name", "")[:7] if d else "")
            self.heard.insert("end", "%2d %-8s %-7s %s %s %s" % (i + 1, c, nm, t, snr, m))
            if c == sel:
                self.heard.selection_set(i)
        if hasattr(self.heard, "refresh"):
            self.heard.refresh()

    def import_csv(self):
        from tkinter import filedialog
        p = filedialog.askopenfilename(title="Import group roster", filetypes=[("CSV", "*.csv"), ("All", "*.*")])
        if not p:
            return
        try:
            g = parse_roster_csv(p)
        except Exception as e:
            self.write("Could not import %s: %s" % (os.path.basename(p), e), "err")
            return
        self.cfg["group"] = g
        save_cfg(self.cfg)
        self._list_values()
        mine = self._info(self.cfg["call"])
        if mine and mine.get("region"):
            self.list_v.set(mine["region"])
            self._list_changed()
        regs = sorted({d.get("region") for d in g if d.get("region")})
        self.write("Imported %d stations from %s (%d regions)" % (len(g), os.path.basename(p), len(regs)), "ok")

    def remove_roster(self, done=None):
        """2.0.8: forget the imported roster (Settings > Network). Stations heard stay."""
        n = len(self.cfg.get("group") or [])
        if not n:
            self.write("No roster is loaded.", "sys")
            return

        def go():
            self.cfg["group"] = []
            self.cfg["rc_list"] = "Heard stations"
            save_cfg(self.cfg)
            self._list_values()
            self.list_v.set("Heard stations")
            self._list_changed()
            self.write("Roster removed (%d stations). Stations heard are kept.%s" % (
                n, " Your white list is on and now allows only the callsigns you typed in Settings > Network."
                if self.cfg.get("wl_on") else ""), "ok")
            if done:
                done()
        self._ask("rmroster", "Remove roster?", "Remove the imported roster (%d stations) from HF Courier? Your CSV "
                                                "file isn't touched, so you can import it again." % n,
                  [("Remove", go), ("Cancel", None)])

    # ---------------------------------------------------------- network
    def _net_look(self):
        on = bool(self.cfg.get("network", False))
        self.net_b.configure(text="Network: ON" if on else "Network: OFF", bg=GREEN if on else PANEL,
                             fg=BG if on else DIM)
        lp = bool(self.cfg.get("low_power", False))
        self.lp_b.configure(text="Low power: ON" if lp else "Low power: OFF", bg=BLUE if lp else PANEL,
                            fg=BG if lp else DIM)

    def toggle_lp(self):
        """Low power mode for slow PCs: waterfall off, simpler (square) buttons and panels in pop-up windows,
        the screen updated 5 times a second instead of 10, flrig asked for the frequency every 5 s instead of 2.
        Everything on the air works normally (decoding, sending, relaying, roll calls, Network)."""
        if time.monotonic() - getattr(self, "_lp_t", -9.0) < 1.0:
            return                           # 2.0.10: a second click on a slow computer undid the first
        self.cfg["low_power"] = not bool(self.cfg.get("low_power", False))
        save_cfg(self.cfg)
        self._net_look()
        if self.cfg["low_power"]:
            self.wf[:] = 0
            self.wf_c.delete("all")
            self.wf_c.create_text(10, 50, anchor="w", fill=DIM, font=("Segoe UI", 10),
                                  text="Waterfall off (Low power mode)")
        self.write("Low power mode %s." % ("ON: waterfall off, simpler pop-up windows (after a restart), fewer screen "
                                            "updates, flrig asked less often. Everything on the air works "
                                            "normally. For even less load: Settings > Channels > Slower computer"
                                            if self.cfg["low_power"] else "OFF"), "sys")
        self._lp_t = time.monotonic()        # counted from when this click was dealt with

    def toggle_net(self):
        self.cfg["network"] = not bool(self.cfg.get("network", False))
        save_cfg(self.cfg)
        self._net_look()
        self.write("Network relay %s: other stations %s use this station to pass searches and messages."
                   % (("ON", "can") if self.cfg["network"] else ("OFF", "can NOT")), "sys")

    def find(self):
        c = valid_call(self.call_e.get())
        if not c:
            self.write("Type the callsign to find in the Call box.", "err")
            return
        self.cmd("find", c, time.monotonic())

    def send_net(self):
        c = valid_call(self.call_e.get())
        t = self.msg_e.get().strip()
        if not c or not t:
            self.write("Put the destination in the Call box and type a message.", "err")
            return
        self.msg_e.delete(0, "end")
        self.cmd("send_net", c, "T", t, None, time.monotonic())
        self.write("%s > %s (via network): %s" % (self.cfg["call"], c, t), "me")

    def send_file_net(self):
        from tkinter import filedialog
        c = valid_call(self.call_e.get())
        if not c:
            self.write("Put the destination in the Call box first.", "err")
            return
        p = filedialog.askopenfilename()
        if not p:
            return
        data = open(p, "rb").read()
        if len(data) > 500_000:
            self.write("File too large to relay (limit 500 kB).", "err")
            return
        self.cmd("send_net", c, "F", p, data, time.monotonic())
        self.write("Queued file %s for %s via network (%d bytes)" % (os.path.basename(p), c, len(data)), "me")

    def _freq_values(self):
        vals = ["%s  %s" % (fmt_mhz(f), d) if d else fmt_mhz(f) for f, d in freq_table(self.cfg)]
        self.freq_cb.configure(values=vals or ["(add frequencies)"])
        cur = self.freq_v.get().strip()
        if cur and cur not in vals:
            self.freq_v.set("")

    def _pick_freq(self):
        txt = self.freq_v.get().strip()
        mhz = parse_freq_mhz(txt.split()[0]) if txt.split() else None
        if mhz is None:
            if txt.startswith("(add"):
                self.freq_table_window()
            else:
                self.write("Can't read the frequency \"%s\". Write it like 7.1125 or 7112.5 (kHz) in the "
                           "frequency table." % txt, "err")
            return
        if self.cfg.get("audio_mode") == "lan":
            self.write("LAN test mode: no radio to tune (band %s)." % (band_of(mhz * 1e6) or "?"), "sys")
            return
        if self.driver is not None and hasattr(self.driver, "set_freq"):
            self.driver.set_freq(mhz * 1e6)
        else:
            self.write("Can't tune: the radio isn't connected yet.", "err")

    def freq_table_window(self):
        """1.9.14: the frequency table - Frequency and Description, Add / Delete / Move / Save."""
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title("Frequencies")
        win.configure(bg=BG)
        win.transient(self.root)
        fr = ttk.Frame(win, padding=10)
        fr.pack(fill="both", expand=True)
        tv = ttk.Treeview(fr, columns=("f", "d"), show="headings", height=10, selectmode="browse")
        tv.heading("f", text="Frequency (MHz)")
        tv.heading("d", text="Description")
        tv.column("f", width=130, anchor="w")
        tv.column("d", width=280, anchor="w")
        tv.grid(row=0, column=0, columnspan=4, sticky="nsew")
        for f, d in freq_table(self.cfg):
            tv.insert("", "end", values=(fmt_mhz(f), d))
        ttk.Label(fr, text="Frequency:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        fv, dv = tk.StringVar(), tk.StringVar()
        ttk.Entry(fr, textvariable=fv, width=14).grid(row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Label(fr, text="Description:").grid(row=2, column=0, sticky="w")
        ttk.Entry(fr, textvariable=dv, width=34).grid(row=2, column=1, columnspan=3, sticky="w")
        msg = ttk.Label(fr, text="7.1125, 7112.5 (kHz) and 7.112.5 all work.", style="Dim.TLabel")
        msg.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

        def picked(e=None):
            s = tv.selection()
            if s:
                f, d = tv.item(s[0], "values")
                fv.set(f)
                dv.set(d)
        tv.bind("<<TreeviewSelect>>", picked)

        def add(replace=False):
            f = parse_freq_mhz(fv.get())
            if f is None:
                msg.configure(text="Can't read \"%s\". Write it like 7.1125 or 7112.5." % fv.get().strip())
                return
            row = (fmt_mhz(f), dv.get().strip())
            s = tv.selection()
            if replace and s:
                tv.item(s[0], values=row)
            else:
                tv.insert("", "end", values=row)
            msg.configure(text="%s added." % row[0] if not (replace and s) else "%s changed." % row[0])
            fv.set("")
            dv.set("")

        def delete():
            for s in tv.selection():
                tv.delete(s)

        def move(d):
            for s in tv.selection():
                tv.move(s, "", max(0, tv.index(s) + d))

        def save():
            rows = [list(tv.item(i, "values")) for i in tv.get_children()]
            self.cfg["freq_table"] = rows
            self.cfg["freqs"] = ", ".join(("%s %s" % (a, b)).strip() for a, b in rows)
            save_cfg(self.cfg)
            self._freq_values()
            win.destroy()
        bf = ttk.Frame(fr)
        bf.grid(row=4, column=0, columnspan=4, sticky="we", pady=(8, 0))
        for txt, cmd in (("Add", add), ("Change selected", lambda: add(True)), ("Delete", delete),
                         ("Move up", lambda: move(-1)), ("Move down", lambda: move(1))):
            ttk.Button(bf, text=txt, command=cmd).pack(side="left", padx=(0, 4))
        bb = ttk.Frame(fr)
        bb.grid(row=5, column=0, columnspan=4, sticky="e", pady=(8, 0))
        ttk.Button(bb, text="Cancel", command=win.destroy).pack(side="left", padx=4)
        ttk.Button(bb, text="Save", command=save).pack(side="left")
        fr.columnconfigure(3, weight=1)
        fr.rowconfigure(0, weight=1)

    def _on_freq(self, hz, mode):
        """Dial reading from flrig (every 2 s): band for Stations heard, and after a move,
        ask whether to Call Out."""
        if self.cfg.get("send_ok") is not None and not send_ok(self.cfg, hz):
            self.cfg.pop("send_ok", None)              # 2.0.8: new frequency: the reminder may show again
        self.freq_l.configure(text="%.3f kHz  %s" % (hz / 1000, mode))
        b = band_of(hz)
        if b and self.engine is not None and b != self.engine.band:
            self.cmd("set_band", b)
            self._heard_band(b)
        last = getattr(self, "_dial_seen", None)
        if last is None:
            self._dial_seen, self._dial_moved = hz, None
            return
        if abs(hz - last) > 1000:
            self._dial_seen, self._dial_moved = hz, time.monotonic()
        elif self._dial_moved and time.monotonic() - self._dial_moved > 5:
            self._dial_moved = None
            if self.cfg.get("ask_callout_qsy", True):
                self._ask("qsy", "New frequency",
                          "You're now on %.3f MHz. Call Out here so HF Courier stations on this frequency know "
                          "you're on and who you hear?" % (hz / 1e6),
                          [("Call Out", self.callout), ("Not now", None)])

    # ---------------------------------------------------------- TX drive + Tune
    def _drive_label(self):
        self.drive_l.configure(text="%d%%" % round(self.drive_v.get()))

    def _drive_moved(self):
        v = round(self.drive_v.get()) / 100.0
        self.cfg["tx_level"] = v                       # the audio driver reads this live
        band = getattr(self, "_cur_band", None)
        if band:
            self.cfg.setdefault("tx_levels", {})[band] = v
        self._drive_label()
        if getattr(self, "_drive_save", None):
            self.root.after_cancel(self._drive_save)
        self._drive_save = self.root.after(800, lambda: save_cfg(self.cfg))

    def _drive_for_band(self, band):
        v = (self.cfg.get("tx_levels") or {}).get(band)
        if v is not None:
            self.cfg["tx_level"] = float(v)
            self.drive_v.set(round(float(v) * 100))
            self._drive_label()
            self.log("TX drive for %s: %d%%" % (band, round(float(v) * 100)))

    def tune(self):
        d = self.driver
        if d is None or not hasattr(d, "tune") or isinstance(d, NetAudioDriver):
            self.write("Tune works only with a radio (Settings > Audio goes to: Radio).", "err")
            return
        if d.tune_on:
            d.tune(False)
            return
        d.tune(True)                                   # 1.9.14: no Yes/No - the operator pressed Tune

    def _heard_band(self, band):
        """Stations heard is kept per band: swap the times/SNRs shown."""
        self._hb = getattr(self, "_hb", {})
        if getattr(self, "_cur_band", None) is not None:
            self._hb[self._cur_band] = self.heard_calls
        self.heard_calls = self._hb.get(band, {})
        self._cur_band = band
        self._drive_for_band(band)
        self._draw_roster()
        self.write("Band %s: Stations heard shows %s" % (band, band), "sys")

    def callout(self):
        if not self.engine:
            return
        self.cmd("callout", None, "")
        self._last_callout_ui = time.monotonic()
        self.write("Call Out: telling HF Courier stations you're on and who you hear%s." % (
            " (through JS8Call)" if self.engine.js8_ok() else ""), "me")

    def meet(self):
        from tkinter import simpledialog
        c = valid_call(self.call_e.get()) or self._sel_call()
        c = valid_call(simpledialog.askstring("QSY TO ?", "Callsign to ask:", initialvalue=c or "",
                                              parent=self.root) or "")
        if not c:
            return
        f = self.freq_v.get().split()[0] if self.freq_v.get().strip() else ""
        f = simpledialog.askstring("QSY TO ?", "Frequency (MHz):", initialvalue=f, parent=self.root)
        if not f:
            return
        self._qsy_asked = dict(call=c, mhz=parse_freq_mhz(f), t=time.monotonic())
        self.cmd("meet", c, f.strip())
        self.write("Asked %s to QSY to %s MHz (HC40)." % (c, f.strip()), "me")

    def _meet_request(self, call, freq, via):
        """1.9.15: 'QSY TO ?' from another station. A small pop-up that closes by itself after 10 s and then
        does nothing. Yes: the OK (HC41) goes out first on this frequency, and the radio is tuned only after
        JS8Call has sent it. The frequency never changes without the operator's Yes."""
        tk, ttk = self.tk, self.ttk
        mhz = parse_freq_mhz(freq)
        win = tk.Toplevel(self.root)
        win.title("QSY TO ?")
        win.configure(bg=BG)
        win.transient(self.root)
        fr = ttk.Frame(win, padding=12)
        fr.pack(fill="both", expand=True)
        ttk.Label(fr, text="%s asks you to QSY to %s MHz." % (self._who(call), fmt_mhz(mhz) if mhz else freq),
                  font=("Segoe UI", 11, "bold")).pack(anchor="w")
        left = ttk.Label(fr, text="", style="Dim.TLabel")
        left.pack(anchor="w", pady=(4, 8))
        state = dict(n=10, done=False)

        def close():
            state["done"] = True
            if win.winfo_exists():
                win.destroy()

        def yes():
            if state["done"]:
                return
            close()
            if mhz is None:
                self.write("Can't read the frequency %s from %s - not changing." % (freq, call), "err")
                return
            self._qsy_pending = dict(call=call, mhz=mhz)
            self.cmd("meet_ok", call)
            self.write("Sending OK to %s, then QSY to %s MHz..." % (call, fmt_mhz(mhz)), "sys")

        def tick():
            if state["done"] or not win.winfo_exists():
                return
            left.configure(text="Closes in %d s (nothing happens)" % state["n"])
            state["n"] -= 1
            if state["n"] < 0:
                close()
                return
            win.after(1000, tick)
        bf = ttk.Frame(fr)
        bf.pack(anchor="e")
        ttk.Button(bf, text="Yes", command=yes).pack(side="left", padx=4)
        ttk.Button(bf, text="No", command=close).pack(side="left")
        win.protocol("WM_DELETE_WINDOW", close)
        tick()

    def _qsy_ok(self, call):
        """1.9.17: the station we asked to QSY said OK. Ask before tuning our own radio (never automatic)."""
        q = getattr(self, "_qsy_asked", None)
        if not q or q["call"] != call or time.monotonic() - q["t"] > 600 or q["mhz"] is None:
            return
        self._qsy_asked = None
        from tkinter import messagebox
        if messagebox.askyesno("QSY TO ?", "%s said OK.\n\nQSY to %s MHz now?" % (call, fmt_mhz(q["mhz"])),
                               parent=self.root):
            if self.driver is not None and hasattr(self.driver, "set_freq") and self.cfg.get("audio_mode") != "lan":
                self.driver.set_freq(q["mhz"] * 1e6)
            self.write("QSY to %s MHz to meet %s." % (fmt_mhz(q["mhz"]), call), "ok")
        else:
            self.write("Staying on this frequency.", "sys")

    # ------------------------------------------------------------ 2.0.1: radio column + its buttons
    def _radio_ok(self, what):
        d = self.driver
        if d is None or not hasattr(d, "start_job") or isinstance(d, NetAudioDriver) or sim_locked(self.cfg):
            self.write("%s works only with a radio (Settings > Audio goes to: Radio)." % what, "err")
            return None
        return d

    def auto_alc(self):
        d = self._radio_ok("Auto ALC adjust")
        if d is not None:
            d.start_job("alc")

    def arb_send_now(self):
        d = self.driver
        if d is not None and hasattr(d, "arb_send_now"):
            d.arb_send_now()

    def _build_radio_col(self, rc):
        """2.0.1: TX/RX, frequency (click top/bottom half of a digit, scroll, arrow keys), mode, power,
        meters - beside the waterfall. Nothing here changes the radio unless the operator does it."""
        tk = self.tk
        self._rad = getattr(self, "_rad", {}) or {}
        self._arb_wait = False
        bg, mono = PANEL, ("Consolas", 17, "bold")
        L = tk.Frame(rc, bg=bg, padx=8, pady=4)
        L.pack(side="left", fill="y")
        R = tk.Frame(rc, bg=bg, padx=4, pady=6)
        R.pack(side="left", fill="both", expand=True)
        top = tk.Frame(L, bg=bg)
        top.pack(anchor="w")
        self.rc_pill = tk.Label(top, text=" RX ", bg=GREEN, fg="white", font=("Segoe UI", 10, "bold"), padx=6)
        self.rc_pill.pack(side="left")
        self.rc_mode = tk.Label(top, text="", bg=bg, fg=DIM, font=("Segoe UI", 9))
        self.rc_mode.pack(side="left", padx=6)
        dial = tk.Frame(L, bg=bg, takefocus=1, highlightthickness=0)
        dial.pack(anchor="w", pady=(3, 0))
        STEPS = [10e6, 1e6, None, 100e3, 10e3, 1e3, None, 100, 10, 1]
        S = dict(hz=None, pending=None, job=None, sel=5, hold=0.0)
        cells = []
        for st in STEPS:
            c = tk.Label(dial, text="-" if st else ".", bg=bg, fg="#e8c56a" if st else DIM, font=mono, padx=0, bd=0)
            c.pack(side="left")
            cells.append(c)

        def show(hz):
            if hz is None:
                for i, st in enumerate(STEPS):
                    if st:
                        cells[i].configure(text="-")
                return
            hz = int(round(hz))
            s = "%2d%03d%03d" % (hz // 1000000, (hz // 1000) % 1000, hz % 1000)
            j = 0
            for i, st in enumerate(STEPS):
                if st:
                    cells[i].configure(text=s[j], font=("Consolas", 17, "bold underline" if i == S["sel"] else "bold"))
                    j += 1

        def apply():
            S["job"] = None
            hz = S["pending"]
            d = self.driver
            if hz is None:
                return
            if d is not None and hasattr(d, "set_freq") and self.cfg.get("audio_mode") != "lan":
                d.set_freq(hz)
            else:
                self.write("Can't tune: the radio isn't connected.", "err")
            S["hold"] = time.monotonic() + 1.5

        def change(i, step):
            base = S["pending"] if S["pending"] is not None else S["hz"]
            if base is None or not STEPS[i]:
                return
            S["sel"] = i
            S["pending"] = max(100000.0, min(60e6, base + step * STEPS[i]))
            show(S["pending"])
            if S["job"] is not None:
                rc.after_cancel(S["job"])
            S["job"] = rc.after(350, apply)

        def click(i, ev):
            dial.focus_set()
            h = max(1, ev.widget.winfo_height())
            change(i, 1 if ev.y < h / 2 else -1)

        def wheel(i, ev):
            change(i, 1 if (getattr(ev, "delta", 0) > 0 or getattr(ev, "num", 0) == 4) else -1)
        for i, st in enumerate(STEPS):
            if st:
                cells[i].bind("<Button-1>", lambda e, i=i: click(i, e))
                cells[i].bind("<MouseWheel>", lambda e, i=i: wheel(i, e))
                cells[i].bind("<Button-4>", lambda e, i=i: wheel(i, e))
                cells[i].bind("<Button-5>", lambda e, i=i: wheel(i, e))
        dial.bind("<Up>", lambda e: change(S["sel"], 1))
        dial.bind("<Down>", lambda e: change(S["sel"], -1))
        dial.bind("<Left>", lambda e: S.update(sel=max(0, S["sel"] - (2 if STEPS[S["sel"] - 1] is None else 1))) or show(
            S["pending"] if S["pending"] is not None else S["hz"]))
        dial.bind("<Right>", lambda e: S.update(sel=min(9, S["sel"] + (2 if S["sel"] + 1 < 10 and STEPS[S["sel"] + 1] is None else 1))) or show(
            S["pending"] if S["pending"] is not None else S["hz"]))
        self.rc_desc = tk.Label(L, text="", bg=bg, fg=DIM, font=("Segoe UI", 8))
        self.rc_desc.pack(anchor="w")
        pw = tk.Frame(L, bg=bg)
        pw.pack(anchor="w", pady=(2, 0))
        tk.Label(pw, text="Power", bg=bg, fg=DIM, font=("Segoe UI", 9)).pack(side="left")
        self.rc_pwr = tk.Label(pw, text=" -- W ", bg=ENTRY, fg=FG, font=("Consolas", 11, "bold"), padx=4)
        self.rc_pwr.pack(side="left", padx=6)
        P = dict(pending=None, job=None)

        def pwr_apply():
            P["job"] = None
            w = P["pending"]
            if w is None:
                return
            import threading

            def go():
                try:
                    px = _flrig_proxy(self.cfg, timeout=2.0)
                    if "rig.set_power" not in set(px.system.listMethods()):
                        self.ui_q.put(("log", dict(text="Power: flrig can't set power on this radio")))
                    else:
                        px.rig.set_power(int(w))
                        self.ui_q.put(("log", dict(text="Power set to %d W through flrig" % w)))
                except Exception as e:
                    self.ui_q.put(("log", dict(text="Power: flrig didn't answer (%s)" % e)))
                self._rad["pwr_hold"] = time.monotonic() + 2.5
            threading.Thread(target=go, daemon=True).start()

        def pwr_change(dw):
            cur = P["pending"] if P["pending"] is not None else self._rad.get("power")
            if cur is None:
                self.write("Power: not read from the radio yet (flrig).", "sys")
                return
            P["pending"] = int(max(0, min(200, round(cur) + dw)))
            self.rc_pwr.configure(text=" %d W " % P["pending"])
            if P["job"] is not None:
                rc.after_cancel(P["job"])
            P["job"] = rc.after(700, pwr_apply)

        def pwr_click(ev):
            h = max(1, ev.widget.winfo_height())
            pwr_change(5 if ev.y < h / 2 else -5)

        def pwr_type(ev=None):
            from tkinter import simpledialog
            w = simpledialog.askinteger("Power", "Set the radio's power (W):", parent=self.root, minvalue=0, maxvalue=200)
            if w is not None:
                P["pending"] = w
                self.rc_pwr.configure(text=" %d W " % w)
                pwr_apply()
        self.rc_pwr.bind("<Button-1>", pwr_click)
        self.rc_pwr.bind("<Double-Button-1>", pwr_type)
        self.rc_pwr.bind("<MouseWheel>", lambda e: pwr_change(1 if e.delta > 0 else -1))
        self.rc_pwr.bind("<Button-4>", lambda e: pwr_change(1))
        self.rc_pwr.bind("<Button-5>", lambda e: pwr_change(-1))
        jb = tk.Frame(L, bg=bg)                          # 2.0.2: radio jobs live with the radio readout
        jb.pack(anchor="w", pady=(4, 0))
        for attr, text, cmd in (("alc_b", "Auto ALC adjust", self.auto_alc),):   # 2.0.2: no tuner buttons
            b = tk.Button(jb, text=text, command=cmd, relief="flat", bd=0, padx=5, pady=1,
                          font=("Segoe UI", 8, "bold"), bg=_cur_pal["HOVER"], fg=FG,
                          activebackground=ACC, activeforeground=FG)
            b.pack(side="left", padx=(0, 4))
            setattr(self, attr, b)
        self.rc_send = tk.Button(L, text="Send now", command=self.arb_send_now, relief="flat", bd=0, padx=8,
                                 font=("Segoe UI", 9, "bold"), bg="#e2b04a", fg="#2a1d00")
        bars = {}
        for r, (k, lab) in enumerate((("s", "S"), ("pwr", "PWR"), ("swr", "SWR"), ("alc", "ALC"))):
            tk.Label(R, text=lab, bg=bg, fg=DIM, font=("Segoe UI", 8), width=4, anchor="w").grid(row=r, column=0, sticky="w")
            c = tk.Canvas(R, width=70, height=7, bg=ENTRY, highlightthickness=0)
            c.grid(row=r, column=1, padx=3, pady=4)
            v = tk.Label(R, text="", bg=bg, fg=FG, font=("Segoe UI", 8), width=6, anchor="w")
            v.grid(row=r, column=2, sticky="w")
            bars[k] = (c, v)
        self._rc = dict(S=S, show=show, bars=bars, P=P)
        self._tip_bind(dial, "Radio frequency")
        for c in cells:
            self._tip_bind(c, "Radio frequency")
        self._tip_bind(self.rc_pwr, "Radio power")
        self._tip_bind(self.rc_pill, "Radio TX/RX")
        self._tip_bind(R, "Radio meters")
        self._tip_bind(self.rc_send, "Send now")
        self._radio_poll_start()
        if not getattr(self, "_rc_ticking", False):      # a theme change rebuilds the window: one tick loop
            self._rc_ticking = True
            self.root.after(800, self._radio_col_tick)

    def _radio_poll_start(self):
        """One background reader for the radio column: meters and power from flrig. Never
        writes anything to the radio. Off in Low power, the LAN test and the Virtual Net."""
        if getattr(self, "_rad_thread", None) is not None:
            return
        import threading

        def run():
            px, meths, last_slow, rd_alc = None, None, 0.0, None
            while True:
                try:
                    if self.cfg.get("low_power") or self.cfg.get("audio_mode") == "lan" or sim_locked(self.cfg):
                        self._rad.update(ok=False, m={})
                        time.sleep(2.0)
                        continue
                    if px is None:
                        px = _flrig_proxy(self.cfg, timeout=3.0)
                        meths = set(px.system.listMethods())
                        rd_alc = alc_reader(px, meths) if "rig.get_alc" in meths else None
                        self._rad["alc_ok"] = rd_alc is not None
                    tx = bool(getattr(self, "_tx_on", False))
                    m = {"tx": tx}
                    want = (("pwr", "rig.get_pwrmeter"), ("swr", "rig.get_SWR"), ("swrm", "rig.get_swrmeter"),
                            ) if tx else (("s", "rig.get_smeter"),)
                    for k, meth in want:
                        if (k == "swrm" and "swr" in m) or meth not in meths:
                            continue
                        a, b = meth.split(".", 1)
                        try:
                            m[k] = float(getattr(getattr(px, a), b)())
                        except Exception:
                            pass
                    if tx and rd_alc is not None:
                        try:
                            v = rd_alc()
                            if v is not None:
                                m["alc"] = v
                        except Exception:
                            pass
                    if "rig.get_ptt" in meths:
                        try:
                            m["rig_ptt"] = bool(int(px.rig.get_ptt()))
                        except Exception:
                            pass
                    now = time.monotonic()
                    if now - last_slow > 3.0 and not tx:
                        last_slow = now
                        if "rig.get_power" in meths and now > self._rad.get("pwr_hold", 0):
                            try:
                                self._rad["power"] = float(px.rig.get_power())
                            except Exception:
                                pass
                    self._rad.update(ok=True, m=m)
                    time.sleep(1.0)
                except Exception:
                    px = None
                    self._rad.update(ok=False, m={"err": True})
                    time.sleep(5.0)
        self._rad_thread = threading.Thread(target=run, daemon=True)
        self._rad_thread.start()

    def _radio_col_tick(self, once=False):
        rc = getattr(self, "_rc", None)
        if rc is None:
            return
        try:
            S, show, bars = rc["S"], rc["show"], rc["bars"]
            d = self.driver
            hz = getattr(d, "dial", None) if d is not None else None
            if hz and S["job"] is None and time.monotonic() > S["hold"]:
                if S["pending"] is not None and abs(hz - S["pending"]) < 2:
                    S["pending"] = None
                if S["pending"] is None and hz != S["hz"]:
                    S["hz"] = hz
                    show(hz)
            elif S["hz"] is None and not hz:
                show(None)
            mode = getattr(d, "mode", "") if d is not None else ""
            band = band_of(hz) if hz else ""
            set_changed(self.rc_mode, text=("%s  %s" % (mode or "mode ?", band or "")).strip(),
                                   fg="#e2b04a" if (mode and not is_data_mode(mode)) else DIM)
            desc = next((dd for f, dd in freq_table(self.cfg) if hz and abs(f * 1e6 - hz) < 50), "")
            set_changed(self.rc_desc, text=desc[:28])
            m = self._rad.get("m") or {}
            # TX/RX
            j = getattr(d, "job", None) if d is not None else None
            e = self.engine
            if getattr(self, "_arb_wait", False):
                txt, col = " WAIT ", "#c9952e"
                if not self.rc_send.winfo_ismapped():
                    self.rc_send.pack(anchor="w", pady=(3, 0))
            else:
                if self.rc_send.winfo_ismapped():
                    self.rc_send.pack_forget()
                if d is not None and getattr(d, "tune_on", False):
                    txt, col = " TX · Tune ", RED
                elif j == "alc":
                    txt, col = " TX · Auto ALC ", RED
                elif getattr(self, "_tx_on", False):
                    peer = getattr(e, "peer", None) if e is not None else None
                    txt, col = (" TX · %s " % peer) if peer else " TX ", RED
                elif getattr(self, "js8", None) is not None and getattr(self.js8, "ptt", False):
                    txt, col = " TX · JS8Call ", RED
                elif m.get("rig_ptt"):
                    txt, col = " TX · other program ", RED
                else:
                    txt, col = " RX ", GREEN
            set_changed(self.rc_pill, text=txt, bg=col)
            # power setting
            if rc["P"]["job"] is None and self._rad.get("power") is not None and                     time.monotonic() > self._rad.get("pwr_hold", 0):
                rc["P"]["pending"] = None
                set_changed(self.rc_pwr, text=" %d W " % round(self._rad["power"]))
            # meters
            tx = m.get("tx")
            for k, (c, v) in bars.items():
                frac, col, txt = None, GREEN, ""
                if self.cfg.get("low_power"):
                    txt = "off"
                elif m.get("err") or not self._rad.get("ok"):
                    txt = "--"
                elif (k == "s") == bool(tx):
                    txt = ""
                elif k == "swr" and k not in m and "swrm" in m:
                    frac, txt = m["swrm"] / 100.0, "%.0f" % m["swrm"]
                elif k not in m:
                    txt = "n/a"
                else:
                    x = m[k]
                    if k == "swr":
                        frac = (x - 1.0) / 2.0
                        col = RED if x > 3.0 else "#e2b04a" if x > 2.0 else GREEN
                        txt = "%.1f:1" % x
                    elif k == "alc":
                        frac, col, txt = x / 100.0, ("#e2b04a" if x > ALC_STEP_THR else GREEN), "%.0f" % x
                    elif k == "s":
                        frac, col, txt = x / 100.0, GREEN, "%.0f" % x
                    else:
                        frac, col, txt = x / 100.0, BLUE, "%.0f" % x
                px = None if frac is None else int(70 * max(0.0, min(1.0, frac)))
                if getattr(c, "_hfc_bar", 0) != (px, col):       # 2.0.10: redraw a bar only when it moved
                    c._hfc_bar = (px, col)
                    c.delete("all")
                    if px is not None:
                        c.create_rectangle(0, 0, px, 7, fill=col, outline="")
                set_changed(v, text=txt)
        except Exception:
            pass
        if not once:
            self.root.after(1000 if self.cfg.get("low_power") else 500, self._radio_col_tick)

    def radio_window(self):
        """1.9.17: radio panel like flrig's - big frequency readout (scroll over a digit to tune, click a
        digit to pick it, arrow keys), typed frequency, band buttons from the frequency table, mode, and
        meters if the radio reports them through flrig. The frequency only changes on the operator's action."""
        old = getattr(self, "_radio_win", None)
        if old is not None and old.winfo_exists():
            old.lift()
            return
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        self._radio_win = win
        win.title("Radio")
        win.configure(bg=BG)
        win.resizable(False, False)
        S = dict(hz=None, pending=None, job=None, sel=4, meters={}, stop=False, methods=None)
        STEPS = [10e6, 1e6, None, 100e3, 10e3, 1e3, None, 100, 10, 1]
        top = tk.Frame(win, bg=BG, padx=12, pady=10)
        top.pack(fill="x")
        disp = tk.Frame(top, bg="#0f140c", highlightthickness=1, highlightbackground=DIM, padx=10, pady=4)
        disp.pack(side="left")
        cells = []
        for i, st in enumerate(STEPS):
            l = tk.Label(disp, text="0" if st else ".", bg="#0f140c", fg="#e8c56a" if st else DIM,
                         font=("Consolas", 30, "bold"), padx=1)
            l.pack(side="left")
            cells.append(l)
        side = tk.Frame(top, bg=BG, padx=12)
        side.pack(side="left", fill="y")
        mode_l = tk.Label(side, text="", bg=PANEL, fg=FG, font=("Segoe UI", 11, "bold"), padx=8, pady=2)
        mode_l.pack(anchor="w")
        desc_l = tk.Label(side, text="", bg=BG, fg=DIM, font=("Segoe UI", 9))
        desc_l.pack(anchor="w", pady=(4, 0))
        warn_l = tk.Label(side, text="", bg=BG, fg="#e2b04a", font=("Segoe UI", 9))
        warn_l.pack(anchor="w")
        tk.Label(win, text="Scroll over a digit to tune it. Click a digit to pick it, then use the arrow keys "
                 "or the wheel.", bg=BG, fg=DIM, font=("Segoe UI", 9)).pack(anchor="w", padx=12)

        def show(hz):
            if hz is None:
                for i, st in enumerate(STEPS):
                    if st:
                        cells[i].configure(text="-")
                return
            hz = int(round(hz))
            s = "%2d%03d%03d" % (hz // 1000000, (hz // 1000) % 1000, hz % 1000)
            j = 0
            for i, st in enumerate(STEPS):
                if st:
                    ch = s[j]
                    j += 1
                    cells[i].configure(text=ch if ch != " " else " ",
                                       font=("Consolas", 30, "bold underline" if i == S["sel"] else "bold"))
            desc = next((d for f, d in freq_table(self.cfg) if abs(f * 1e6 - hz) < 50), "")
            desc_l.configure(text=desc)

        def apply():
            S["job"] = None
            hz = S["pending"]
            if hz is None:
                return
            if self.driver is not None and hasattr(self.driver, "set_freq") and self.cfg.get("audio_mode") != "lan":
                self.driver.set_freq(hz)
            else:
                self.write("Can't tune: the radio isn't connected.", "err")
            S["hold"] = time.monotonic() + 1.5          # let flrig catch up before reading it again

        def change(step, d):
            base = S["pending"] if S["pending"] is not None else S["hz"]
            if base is None:
                return
            hz = max(100000.0, min(60e6, base + d * step))
            S["pending"] = hz
            show(hz)
            if S["job"] is not None:
                win.after_cancel(S["job"])
            S["job"] = win.after(350, apply)

        def wheel(i, ev):
            d = 1 if (getattr(ev, "delta", 0) > 0 or getattr(ev, "num", 0) == 4) else -1
            S["sel"] = i
            change(STEPS[i], d)

        def pick(i):
            S["sel"] = i
            show(S["pending"] if S["pending"] is not None else S["hz"])
        for i, st in enumerate(STEPS):
            if st:
                cells[i].bind("<MouseWheel>", lambda e, i=i: wheel(i, e))
                cells[i].bind("<Button-4>", lambda e, i=i: wheel(i, e))
                cells[i].bind("<Button-5>", lambda e, i=i: wheel(i, e))
                cells[i].bind("<Button-1>", lambda e, i=i: pick(i))
        win.bind("<Up>", lambda e: change(STEPS[S["sel"]], 1))
        win.bind("<Down>", lambda e: change(STEPS[S["sel"]], -1))

        row = tk.Frame(win, bg=BG, padx=12, pady=8)
        row.pack(fill="x")
        for name in ("80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"):
            first = next((f for f, d in freq_table(self.cfg) if band_of(f * 1e6) == name), None)

            def go(f=first, n=name):
                if f is None:
                    self.write("No %s frequency in your frequency table yet (Edit)." % n, "sys")
                    return
                S["pending"] = f * 1e6
                show(S["pending"])
                apply()
            ttk.Button(row, text=name, command=go, width=5).pack(side="left", padx=(0, 3))
        ev_ = tk.StringVar()
        ent = ttk.Entry(row, textvariable=ev_, width=11)
        ent.pack(side="right")

        def typed(*_):
            f = parse_freq_mhz(ev_.get())
            if f is None:
                self.write("Can't read \"%s\". Write it like 7.1125 or 7112.5." % ev_.get().strip(), "err")
                return
            S["pending"] = f * 1e6
            show(S["pending"])
            apply()
            ev_.set("")
        ent.bind("<Return>", typed)
        tk.Label(row, text="Type:", bg=BG, fg=DIM).pack(side="right", padx=(8, 4))

        mf = tk.Frame(win, bg=BG, padx=12, pady=6)
        mf.pack(fill="x")
        bars = {}
        for r, (k, lab) in enumerate((("s", "S-meter"), ("pwr", "Power"), ("swr", "SWR"), ("alc", "ALC"))):
            tk.Label(mf, text=lab, bg=BG, fg=DIM, width=8, anchor="w").grid(row=r, column=0, sticky="w")
            c = tk.Canvas(mf, width=260, height=10, bg=PANEL, highlightthickness=0)
            c.grid(row=r, column=1, padx=6, pady=2)
            v = tk.Label(mf, text="", bg=BG, fg=FG, width=14, anchor="w")
            v.grid(row=r, column=2, sticky="w")
            bars[k] = (c, v)

        def poll_meters():
            """Background: read the meters from flrig (only the ones this flrig offers), 1 per second."""
            import threading
            def run():
                try:
                    px = _flrig_proxy(self.cfg, timeout=2.0)
                    try:
                        S["methods"] = set(px.system.listMethods())
                    except Exception:
                        S["methods"] = set()
                    while not S["stop"]:
                        m = {}
                        tx = getattr(self, "_tx_on", False)
                        # SWR: rig.get_SWR gives the ratio (newer flrig); rig.get_swrmeter a 0-100 meter reading
                        want = (("pwr", "rig.get_pwrmeter"), ("swr", "rig.get_SWR"), ("swrm", "rig.get_swrmeter"),
                                ("alc", "rig.get_alc")) if tx else (("s", "rig.get_smeter"),)
                        for k, meth in want:
                            if k in m or (k == "swrm" and "swr" in m) or (S["methods"] and meth not in S["methods"]):
                                continue
                            a, b = meth.split(".", 1)
                            try:
                                m[k] = float(getattr(getattr(px, a), b)())
                            except Exception:
                                pass
                        m["tx"] = tx
                        S["meters"] = m
                        time.sleep(1.0)
                except Exception:
                    S["meters"] = {"err": True}
            threading.Thread(target=run, daemon=True).start()

        def draw_meters():
            m = S["meters"]
            for k, (c, v) in bars.items():
                c.delete("all")
                if self.cfg.get("low_power"):
                    v.configure(text="off (Low power)")
                    continue
                if m.get("err"):
                    v.configure(text="flrig not answering")
                    continue
                tx = m.get("tx")
                if (k == "s") == bool(tx):
                    v.configure(text="TX only" if k != "s" else "RX only")
                    continue
                if k == "swr" and k not in m and "swrm" in m:
                    x = m["swrm"]
                    c.create_rectangle(0, 0, int(260 * max(0.0, min(1.0, x / 100.0))), 10, fill="#6b9a4a", outline="")
                    v.configure(text="%.0f (meter)" % x)
                    continue
                if k not in m:
                    v.configure(text="not reported")
                    continue
                x = m[k]
                frac = max(0.0, min(1.0, (x - 1.0) / 2.0 if k == "swr" else x / 100.0))
                col = "#d9534f" if (k == "swr" and x >= 2.0) or (k == "alc" and x > 50) else "#6b9a4a"
                c.create_rectangle(0, 0, int(260 * frac), 10, fill=col, outline="")
                v.configure(text=("%.1f:1" % x) if k == "swr" else ("%.0f" % x))

        def refresh():
            if S["stop"] or not win.winfo_exists():
                return
            d = self.driver
            hz = getattr(d, "dial", None) if d is not None else None
            if hz and S["job"] is None and time.monotonic() > S.get("hold", 0):
                if S["pending"] is not None and abs(hz - S["pending"]) < 2:
                    S["pending"] = None
                if S["pending"] is None:
                    S["hz"] = hz
                    show(hz)
            elif S["hz"] is None and not hz:
                show(None)
            mode = getattr(d, "mode", "") if d is not None else ""
            mode_l.configure(text=mode or "mode ?")
            warn_l.configure(text="" if (not mode or is_data_mode(mode)) else "Not a data mode - set DATA/USB-D")
            draw_meters()
            win.after(500, refresh)

        def close():
            S["stop"] = True
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", close)
        if not self.cfg.get("low_power") and self.cfg.get("audio_mode") != "lan":
            poll_meters()
        else:
            S["meters"] = {}
        refresh()

    def _qsy_now(self, confirmed):
        """The OK went out (or JS8Call never confirmed it): tune now, or ask the operator first."""
        q = getattr(self, "_qsy_pending", None)
        self._qsy_pending = None
        if not q:
            return

        def tune():
            if self.driver is not None and hasattr(self.driver, "set_freq") and self.cfg.get("audio_mode") != "lan":
                self.driver.set_freq(q["mhz"] * 1e6)
            self.write("QSY to %s MHz to meet %s." % (fmt_mhz(q["mhz"]), q["call"]), "ok")
        if confirmed:
            tune()
            return
        from tkinter import messagebox
        if messagebox.askyesno("QSY TO ?", "JS8Call didn't confirm the OK to %s.\n\nQSY to %s MHz anyway?" % (
                q["call"], fmt_mhz(q["mhz"])), parent=self.root):
            tune()
        else:
            self.write("Staying on this frequency.", "sys")

    def _callout_timers(self):
        """Optional Call Out reminder / timer, as the operator set them (0 = off)."""
        now = time.monotonic()
        last = getattr(self, "_last_callout_ui", now)
        if not hasattr(self, "_last_callout_ui"):
            self._last_callout_ui = now
        auto = float(self.cfg.get("callout_auto_min", 0) or 0)
        rem = float(self.cfg.get("callout_remind_min", 0) or 0)
        if auto > 0 and now - last > auto * 60 and self.cfg.get("network"):
            self.callout()
        elif (rem > 0 and now - last > rem * 60) or (auto > 0 and now - last > auto * 60):
            # (Network OFF: the automatic Call Out becomes a reminder - nothing goes out by itself)
            self._last_callout_ui = now
            try:
                self.root.bell()
            except Exception:
                pass
            self._ask("remind", "Call Out?", "Time for a Call Out, so HF Courier stations know you're on and who you "
                                             "hear.", [("Call Out now", self.callout), ("Skip", None)])

    def rollcall(self):
        if not self.engine or self.engine.state != "idle":
            self.write("Roll call is only available when not connected.", "err")
            return
        text = self.msg_e.get().strip() or self.cfg.get("rollcall_text", "")
        self.msg_e.delete(0, "end")
        for c in list(self.heard_calls):
            t, s, m = self.heard_calls[c]
            self.heard_calls[c] = (t, s, "")
        self._draw_roster()
        lst = self.current_list()
        self.cmd("rollcall", text, lst)
        self.write("Roll call%s" % (": " + text if text and text != RC_TEXT else ""), "me")

    # ---------------------------------------------------------- event pump
    def _poll(self):
        try:
            self._poll_once()
        except Exception as e:           # 2.0.10: one bad event no longer stops the window for good
            self._in_poll = False
            self.log("INTERNAL ERROR in the window (please report): %r" % e)
        self.root.after(200 if self.cfg.get("low_power") else 100, self._poll)

    def _poll_once(self):
        wf_dirty = False
        self._in_poll = True
        try:
            for _ in range(POLL_MAX):        # 2.0.10: a flood can't keep the window from drawing
                ev, kw = self.ui_q.get_nowait()
                if ev == "wf":
                    raw = np.asarray(kw["row"][:self.wf.shape[1]], float)
                    skip = self._wf_skip_row(raw, kw.get("tx", False))
                    row = raw if skip else self._wf_smooth_row(raw)
                    if skip:
                        self._wf_prev = None            # start smoothing fresh after a transmission
                    self.wf = np.roll(self.wf, 1, 0)
                    self.wf[0] = row
                    sk = getattr(self, "wf_skip", None)
                    if sk is None or len(sk) != self.wf.shape[0]:
                        sk = self.wf_skip = np.zeros(self.wf.shape[0], bool)
                    self.wf_skip = np.roll(sk, 1)
                    self.wf_skip[0] = skip
                    wf_dirty = True
                elif ev == "log":
                    self.log(kw["text"])
                elif ev == "heard":
                    self._tlog("RX", type=kw["type"], lvl="HF%d" % kw["lvl"], snr=float(kw["snr"]),
                               foff=float(kw["foff"]), ok="yes" if kw["ok"] else "FAILED", frm=kw.get("peer"),
                               ch=kw.get("ch"))
                    lk = getattr(self, "_tl_link", None)
                    if lk and kw.get("peer"):
                        lk["rx"] += 1
                        lk["rx_bad"] += 0 if kw["ok"] else 1
                        lk["snr"].append(float(kw["snr"]))
                    self.log("RX %-7s HF%d %+5.1f dB %+5.1f Hz %s" % (kw["type"], kw["lvl"], kw["snr"], kw["foff"],
                                                                     "" if kw["ok"] else "(payload failed)"))
                elif ev == "tx_frame":
                    self._tlog("TX", type=kw["type"], lvl="HF%d" % kw["lvl"] if kw["lvl"] else "JS8/narrow",
                               bytes=kw["plen"], to=kw.get("peer"))
                    lk = getattr(self, "_tl_link", None)
                    if lk and kw.get("peer"):
                        lk["tx"] += 1
                        if kw["type"] == "DATA":
                            lk["levels"].add(kw["lvl"])
                            lk["data_bytes"] += kw["plen"]
                        if kw["type"] == "POLL":
                            lk["polls"] += 1
                    self.log("TX %-7s HF%d %d bytes" % (kw["type"], kw["lvl"], kw["plen"]))
                elif ev == "station":
                    self._heard(kw["call"], kw["snr"], "(%s)" % kw.get("src", "HFC"))
                elif ev == "roster":
                    self.cfg["roster"] = kw["roster"]
                    save_cfg(self.cfg)
                    self._draw_roster()
                elif ev == "rollcall":
                    self._heard(kw["ncs"], kw["snr"], "NCS")
                    self.write("ROLL CALL from %s: %s" % (kw["ncs"], kw["text"]), "peer")
                elif ev == "checkin":
                    self._heard(kw["call"], kw["snr"], "in" if kw["logged"] else "")
                    self.write("check-in: %-24s %-8s %+4.0f dB  %4.0f Hz" % (self._who(kw["call"]), kw["text"], kw["snr"],
                                                                           kw.get("freq", 0)),
                               "ok" if kw["logged"] else "sys")
                elif ev == "rollcall_done":
                    h, miss = kw["heard"], kw["missing"]
                    # 2.0.9: a short "not heard" only (most of a roster isn't on at any one time)
                    miss = miss if len(miss) <= 5 and not kw.get("js8") else []
                    self.write("%s: %d checked in%s%s%s" % (
                        "Roll call finished" if not kw.get("final") else "Roll call with JS8 finished",
                        len(h), (": " + ", ".join(h)) if h else "",
                        ("   not heard: " + ", ".join(miss)) if miss else "",
                        "   (now asking through JS8Call too)" if kw.get("js8") else ""), "ok")
                elif ev == "rollcall_late":
                    self.write("%s checked in%s: %d on now: %s" % (
                        self._who(kw["call"]), " through JS8" if kw["how"] == "JS8" else "",
                        len(kw["heard"]), ", ".join(kw["heard"])), "ok")
                elif ev == "net_list":
                    self.write("On the network now, from %s: %s" % (kw["ncs"], ", ".join(kw["calls"])), "sys")
                elif ev == "netnow":
                    self._netnow = kw["rows"]
                    self._netnow_t = time.monotonic()
                    if self.list_v.get() == NETNOW_LIST:
                        self._draw_roster()
                elif ev == "rollack":
                    if kw["logged"]:
                        self.write("%s logged your check-in." % kw["ncs"], "ok")
                    else:
                        self.write("%s did NOT log your check-in. Try again or call them." % kw["ncs"], "err")
                elif ev == "unproto":
                    self._heard(kw["src"], kw["snr"])
                    self.write("%s>%s (broadcast): %s" % (kw["src"], kw["dst"], kw["text"]),
                               "peer" if kw["tome"] else "sys")
                elif ev == "connected":
                    self._tl_link = dict(peer=kw["peer"], t0=time.monotonic(), tx=0, rx=0, rx_bad=0, polls=0,
                                         levels=set(), data_bytes=0, snr=[])
                    self._tlog("LINK-UP", peer=kw["peer"])
                    self.write("*** Connected to %s" % kw["peer"], "ok")
                    self.call_e.delete(0, "end")
                    self.call_e.insert(0, kw["peer"])
                elif ev == "disconnected":
                    lk = getattr(self, "_tl_link", None)
                    if lk:
                        s = lk["snr"]
                        self._tlog("LINK-DOWN", peer=lk["peer"], secs=int(time.monotonic() - lk["t0"]),
                                   frames_tx=lk["tx"], frames_rx=lk["rx"], rx_failed=lk["rx_bad"],
                                   are_you_there=lk["polls"],
                                   levels="/".join("HF%d" % v for v in sorted(lk["levels"])) or "-",
                                   data_bytes_tx=lk["data_bytes"],
                                   snr_avg=(sum(s) / len(s)) if s else None, snr_min=min(s) if s else None,
                                   why=str(kw.get("why", "")).replace("\t", " "))
                    self._tl_link = None
                    self.write("*** %s" % kw["why"], "err")
                elif ev == "chat":
                    via = kw.get("via") or []
                    self.write("%s%s: %s" % (self._who(kw["src"]), (" via " + " > ".join(via)) if via else "",
                                             kw["text"]), "peer")
                elif ev == "suggest":
                    if kw["known"]:
                        self.write("Suggested path to %s (from recent SNRs): %s   ~%.0f bps. Verifying..."
                                   % (kw["target"], kw["text"], kw["bps"]), "sys")
                    else:
                        self.write("No known path to %s yet. Searching the network..." % kw["target"], "sys")
                elif ev == "route":
                    self.write("Path to %s: %s   ~%.0f bps (%d answer%s)" % (
                        kw["target"], kw["text"], kw["bps"], kw["n"], "" if kw["n"] == 1 else "s"), "ok")
                elif ev == "route_fail":
                    self.write("Could not find %s on the network%s." % (
                        kw["target"], ("; %d message(s) kept in the Outbox" % kw["kept"]) if kw.get("kept") else ""), "err")
                elif ev == "outbox":
                    self._fill_outbox(kw["rows"])
                elif ev == "outbox_fail":
                    self.write("HELD: %s (%s). It waits in the Outbox; your next Call Out tells the net "
                               "you hold it." % (kw["desc"], kw["why"]), "err")
                elif ev == "forward":
                    self._fill_forward(kw)
                elif ev == "partials":
                    self._fill_partials(kw["rows"])
                elif ev == "fldigi":
                    self.write("fldigi %s" % ("connected (receive only)" if kw["connected"] else
                                              "not reachable - is it running with XML-RPC on?"), "sys")
                elif ev == "partial_waiting":
                    self.write("Part of %s is still missing. Partial files > Get missing blocks when you're "
                               "ready (Network is OFF, so HF Courier won't ask by itself)." % kw["name"], "sys")
                elif ev == "upd_found":
                    self._upd_found(kw)
                elif ev == "upd_ready":
                    self._upd_ready(kw)
                elif ev == "tx_blocked":
                    # 2.0.8: a friendly reminder. The operator decides, and EMERGENCY isn't needed to send.
                    why = kw["why"]
                    go = ("Send anyway", lambda kw=dict(kw): self._send_anyway(kw))
                    if tx_block_is_band(why):
                        self._ask("blocked", "Friendly reminder",
                                  "This frequency is outside your band privileges.%s" % plain_where(why),
                                  [go, ("Cancel", None)])
                    else:
                        self._ask("blocked", "Friendly reminder", why[:1].upper() + why[1:] + ".",
                                  [go, ("Open Settings", self.settings), ("Cancel", None)])
                elif ev == "busy_wait":
                    self._ask("busy", "Frequency busy",
                              "%s%s.%s\n\nTransmit anyway?" % (
                                  kw["why"][:1].upper() + kw["why"][1:],
                                  (" (for %d seconds)" % kw["secs"]) if kw["secs"] >= 5 else "",
                                  "" if "something" not in kw["why"] else " HF Courier can't tell interference from "
                                  "someone using the frequency - you can, by listening."),
                              [("Transmit anyway", lambda: self.cmd("force_tx", 0)), ("Keep waiting", None)])
                elif ev == "busy_clear":               # it cleared by itself: the question is moot
                    w = getattr(self, "_asks", {}).pop("busy", None)
                    if w is not None and w.winfo_exists():
                        w.destroy()
                elif ev == "rc_hold":
                    self.write("Roll call in progress: your traffic is queued and goes out when it ends.", "sys")
                elif ev == "relay_sent":
                    if kw["desc"].endswith(" to " + kw["hop"]):
                        self.write("Delivered: %s" % kw["desc"], "ok")
                    else:
                        self.write("Handed to relay %s: %s" % (kw["hop"], kw["desc"]), "ok")
                elif ev == "message":
                    self._got_message(kw)
                elif ev == "txpolicy":
                    if kw["policy"] == "block":
                        self.write("Transmit blocked: " + kw["why"], "err")
                elif ev == "relay_fail":
                    self.write("Gave up delivering %s (next hop %s did not answer)" % (kw["desc"], kw["hop"]), "err")
                elif ev == "file":
                    lk = getattr(self, "_tl_link", None)
                    self._tlog("FILE-IN", frm=str(kw.get("src", "")).split(" ")[0], bytes=len(kw.get("data") or b""),
                               hops=len(kw.get("via") or []),
                               link_secs=int(time.monotonic() - lk["t0"]) if lk else None)
                    self._save_file(kw)
                elif ev == "fill":
                    self._on_fill(kw)
                elif ev == "sent":
                    lk = getattr(self, "_tl_link", None)
                    self._tlog("DELIVERED", to=lk["peer"] if lk else None,
                               link_secs=int(time.monotonic() - lk["t0"]) if lk else None)
                    self.write("delivered (%s)" % kw["msg"], "sys")
                    self.prog["value"] = 0
                elif ev == "tx_progress":
                    self.prog["maximum"] = max(1, kw["total"])
                    self.prog["value"] = kw["sent"]
                    self._link_prog = "Sending %d %%" % round(100.0 * kw["sent"] / max(1, kw["total"])) \
                        if kw["sent"] < kw["total"] else ""
                elif ev == "tune":
                    on = kw["on"]
                    self.tune_b.configure(text="STOP TUNE" if on else "Tune", bg=RED if on else PANEL,
                                          fg="white" if on else FG)
                    self._ptt_set(on)
                elif ev == "ptt":
                    self._ptt_set(kw["on"])
                elif ev == "standby":                     # 2.0.1
                    self._standby = (kw["call"], time.monotonic() + kw["secs"])
                    self._link_look()
                elif ev == "busy_peer":
                    self.write("%s is busy%s. Your traffic waits in the Outbox and goes later by itself." % (
                        kw["call"], (" (in a link with %s)" % kw["other"]) if kw.get("other") else ""), "sys")
                elif ev == "arb_wait":
                    self._arb_wait = kw["on"]
                    if kw["on"]:
                        self.write("Waiting for the Arbiter's go... (Send now transmits right away)", "sys")
                    self._radio_col_tick(once=True)
                elif ev == "alc":
                    self.alc_b.configure(text="STOP ALC adjust" if kw["on"] else "Auto ALC adjust")
                elif ev == "drive":
                    self.drive_v.set(round(float(kw["v"]) * 100))
                    self._drive_label()
                    if kw.get("keep"):
                        self._drive_moved()
                elif ev == "status":
                    s = "%s" % kw["state"]
                    if kw["peer"]:
                        s += " %s" % kw["peer"]
                    s += "   %s" % LEVELS[max(1, min(NLEVELS, kw["level"]))]["name"]
                    if kw["snr"] is not None:
                        s += "   SNR %+.1f dB" % kw["snr"]
                    if kw["queued"]:
                        s += "   queued %d" % kw["queued"]
                    if kw.get("network"):
                        s += "   [relay ON]"
                    self.status_l.configure(text=s)
                    self._link_look(kw)
                elif ev == "freq":
                    self._on_freq(kw["hz"], kw.get("mode", ""))
                elif ev == "callout":
                    self._heard(kw["call"], kw["snr"], "CO")
                    self.write("Call Out from %s (%+.0f dB)" % (self._who(kw["call"]), kw["snr"]), "peer")
                elif ev == "report":
                    if kw.get("text"):
                        self.write("%s hears: %s" % (kw["call"], kw["text"]), "sys")
                elif ev == "meet_request":
                    self._meet_request(kw["call"], kw["freq"], kw.get("via", ""))
                elif ev == "qsy_sent":
                    self._qsy_now(kw.get("confirmed", True))
                elif ev == "meet_ok":
                    self.write("%s said OK to the QSY (HC41)." % kw["call"], "ok")
                    self._qsy_ok(kw["call"])
                elif ev == "ask_send":
                    self._ask_send(kw)
                elif ev == "ask_done":
                    w = getattr(self, "_send_asks", {}).pop(kw["key"], None)
                    if w is not None and w.winfo_exists():
                        w.destroy()
                elif ev == "have_skip":
                    self._have_skip(kw)
                elif ev == "limit_wait":
                    self._lim_wait = dict(n=kw["n"], until=time.monotonic() + kw["secs"], why=kw["why"])
                    key = kw["why"].split(" (")[0]
                    if kw["n"] and kw["why"] and (key != getattr(self, "_lim_said", ("", 0))[0]
                                                  or time.monotonic() - self._lim_said[1] >= 120):
                        self._lim_said = (key, time.monotonic())      # 2.0.6: once, then every 2 min
                        self.log("%s waits: %s (Settings > Limits)" % (kw.get("what") or "File traffic", kw["why"]))
                elif ev == "limit_refused":
                    self.write(kw["text"], "err")
        except queue.Empty:
            pass
        if int(time.monotonic()) != getattr(self, "_op_tick", 0):
            self._op_tick = int(time.monotonic())
            self._emg_look()
            self._callout_timers()
            self._limit_look()
            j = getattr(self, "js8", None)
            if hasattr(self, "tlog_l"):
                set_changed(self.tlog_l, text="TEST LOG" if self.cfg.get("test_log") else "")
            set_changed(self.js8_l, text="JS8Call: connected" if j and j.connected
                        else "JS8Call: turning us away" if j and j.refusing
                        else ("JS8Call: not running" if j else ""))
        if wf_dirty and not self.cfg.get("low_power") and time.monotonic() - self._last_wf > 0.25:
            self._last_wf = time.monotonic()
            self._draw_wf()
        self._in_poll = False
        lf = getattr(self, "_lf", None)
        if lf and lf["skip"] and time.monotonic() - lf["t"] >= 60:
            self._log_minute(time.monotonic())
        self._log_flush()

    def _got_message(self, kw):
        via = kw.get("via") or []
        head = "MESSAGE from %s%s" % (self._who(kw["src"]), (" via " + " > ".join(via)) if via else "")
        if kw.get("subject"):
            head += "  -  " + kw["subject"]
        self.write(head, "peer")
        if kw.get("text"):
            for line in kw["text"].splitlines() or [""]:
                self.write("    " + line, "peer")
        for name, was in kw.get("had") or []:
            self.write("    attachment: %s - you already have it%s" % (name, "" if was == name else " (as %s)" % was), "ok")
        for name, data in kw.get("files", []):
            p = self._store(name, data)
            self.write("    attachment: %s (%s) saved to %s" % (name, _size(len(data)), p), "ok")
            if is_flmsg(name, data):
                self._flmsg_received(p, name, data)

    def _store(self, name, data):
        d = self.cfg["rx_dir"]
        os.makedirs(d, exist_ok=True)
        name = "".join(c for c in os.path.basename(name) if c.isalnum() or c in "._- ") or "file.bin"
        p = os.path.join(d, name)
        base, ext = os.path.splitext(p)
        i = 1
        while os.path.exists(p):
            p = "%s_%d%s" % (base, i, ext)
            i += 1
        with open(p, "wb") as f:
            f.write(data)
        return p

    def _save_file(self, kw):
        d = self.cfg["rx_dir"]
        os.makedirs(d, exist_ok=True)
        name = "".join(c for c in os.path.basename(kw["name"]) if c.isalnum() or c in "._- ") or "file.bin"
        p = os.path.join(d, name)
        base, ext = os.path.splitext(p)
        i = 1
        while os.path.exists(p):
            p = "%s_%d%s" % (base, i, ext)
            i += 1
        with open(p, "wb") as f:
            f.write(kw["data"])
        via = kw.get("via") or []
        self.write("Received file from %s%s saved to %s (%d bytes)" % (
            self._who(kw["src"]), (" via " + " > ".join(via)) if via else "", p, len(kw["data"])), "ok")
        if kw.get("flmsg") or is_flmsg(kw["name"], kw["data"]):
            self._flmsg_received(p, kw["name"], kw["data"])

    WF_SMOOTH = {"Off": 0, "Low": 1, "Medium": 2, "High": 3}

    def _wf_skip_row(self, raw, tx):
        """2.0.2: rows taken while we're keyed (and just after), or while the radio has muted its
        receive audio (another program transmitting), don't count toward the waterfall's colours.
        They're drawn as a dark band, so the colours don't jump to yellow and slowly fade back."""
        med = float(np.median(raw))
        ref = getattr(self, "_wf_med", None)
        if tx:
            return True
        if ref is not None and med < ref - 15.0:
            return True                          # radio went quiet: it's transmitting for something else
        self._wf_med = med if ref is None else 0.95 * ref + 0.05 * med
        return False

    def _wf_level(self):
        return self.WF_SMOOTH.get(str(self.cfg.get("wf_smooth", "Medium")).title(), 2)

    def _wf_smooth_row(self, row):
        """1.9.9 waterfall smoothing: average a few FFT bins and the last few rows, so the picture
        doesn't shimmer. Off = raw, as before."""
        lvl = self._wf_level()
        if not lvl:
            self._wf_prev = None
            return row
        k = (1, 3, 3, 5)[lvl]
        a = (0.0, 0.35, 0.55, 0.75)[lvl]
        if k > 1:
            row = np.convolve(row, np.ones(k) / k, mode="same")
        prev = getattr(self, "_wf_prev", None)
        if prev is not None and len(prev) == len(row):
            row = a * prev + (1 - a) * row
        self._wf_prev = row
        return row

    def _draw_wf(self):
        """2.0.10: one picture item stays on the canvas and only its image is swapped. Removing and re-creating
        it at every redraw made each redraw on Linux (Xorg) a little slower than the last, for hours."""
        c = self.wf_c
        w = max(256, c.winfo_width())
        img = self._wf_image(w)
        h, ww = img.shape[:2]
        ppm = b"P6 %d %d 255\n" % (ww, h) + img.tobytes()
        new = self.tk.PhotoImage(data=ppm, format="PPM")
        if c.find_withtag("wf_img"):
            c.itemconfigure("wf_img", image=new)
            c.delete("!wf_img")
        else:
            c.delete("all")
            c.create_image(0, 0, anchor="nw", image=new, tags="wf_img")
        self.wf_img = new
        if self.cfg.get("wf_marks", True):
            try:
                self._wf_marks(ww, h)
            except Exception:
                pass

    def _wf_marks(self, w, h):
        """1.9.14: frequency scale, channel labels, callsign tags (HF Courier and JS8), TX arrow."""
        c, e = self.wf_c, self.engine
        x = lambda hz: (hz - WF_LO) / float(WF_HI - WF_LO) * w
        font = ("Segoe UI", 8)
        for hz in range((WF_LO // 25 + 1) * 25, WF_HI, 25):    # 2.0.3 scale: 25 Hz, 100 Hz, 500 Hz with numbers
            if hz % 500 == 0:
                c.create_line(x(hz), 0, x(hz), 7, fill="#c4c9b0")
                c.create_text(x(hz), 8, text=str(hz), anchor="n", fill="#a9ae98", font=font)
            elif hz % 100 == 0:
                c.create_line(x(hz), 0, x(hz), 5, fill="#a9ae98")
            else:
                c.create_line(x(hz), 0, x(hz), 2, fill="#7d8270")
        main = e.main_hz() if e is not None else MAIN_HZ
        for ch, off in CH_OFF.items():                          # channel labels
            if ch in (3, 4) and not self.cfg.get("js8_channels"):
                continue
            hz = main + off
            if WF_LO <= hz < WF_HI:
                c.create_text(x(hz), 18, text="Ch %d%s" % (ch, " main" if ch == 2 else ""),
                              fill="#f0c040" if ch == 2 else "#e2d9b0", font=font)
        if e is None:
            return
        now = time.monotonic()
        row = 0
        for k, m in sorted(list(getattr(e, "marks", {}).items()), key=lambda kv: -kv[1][2]):
            if m is None or now - m[2] > 120:
                continue
            src, snr, hz = m[0], m[1], m[3]
            if hz is None or not (WF_LO <= hz < WF_HI):
                continue
            call = m[4] if len(m) > 4 else k
            label = ("JS8 %s %+.0f" if src == "JS8" else "%s %+.0f dB") % (call, snr)
            y = 34 + (row % 4) * 16
            row += 1
            t_ = c.create_text(x(hz) + 6, y, text=label, anchor="w", font=font,
                               fill="#c9d6f0" if src == "JS8" else "#e6e9da")
            bb = c.bbox(t_)
            if bb:
                r_ = c.create_rectangle(bb[0] - 4, bb[1] - 1, bb[2] + 4, bb[3] + 1, outline="",
                                        fill="#22304a" if src == "JS8" else "#2a3022")
                c.tag_lower(r_, t_)
        ch = getattr(e, "sess_ch", None) if e.state != "idle" else 2       # TX arrow
        hz = main + CH_OFF.get(ch or 2, 0)
        if WF_LO <= hz < WF_HI:
            c.create_polygon(x(hz) - 6, h - 1, x(hz) + 6, h - 1, x(hz), h - 9, fill="#d9534f", outline="")

    def _wf_image(self, w):
        a = self.wf
        lvl = self._wf_level()
        sk = getattr(self, "wf_skip", None)
        rx = a[~sk] if sk is not None and len(sk) == a.shape[0] and not sk.all() else a
        lo = np.percentile(rx[rx != 0], 20) if np.any(rx) else 0
        if lvl:                                   # slow-moving colour scale: no flicker of the whole picture
            old = getattr(self, "_wf_lo", None)
            k = (1.0, 0.3, 0.12, 0.06)[lvl]
            lo = lo if old is None else old + k * (lo - old)
            self._wf_lo = lo
        v = np.clip((a - lo) / 30.0, 0, 1)
        if sk is not None and len(sk) == v.shape[0]:
            v[sk] = 0.0                           # transmit rows: a plain dark band
        nb = v.shape[1]
        if lvl:                                   # smooth scaling to the window width
            x = np.linspace(0, nb - 1, w)
            i0 = np.floor(x).astype(int)
            i1 = np.minimum(i0 + 1, nb - 1)
            fr = (x - i0)[None, :]
            v = v[:, i0] * (1 - fr) + v[:, i1] * fr
        else:
            v = v[:, (np.arange(w) * nb) // w]
        r = (np.clip(v * 2 - 0.6, 0, 1) * 230).astype(np.uint8)
        g = (np.clip(v * 1.6 - 0.3, 0, 1) * 180).astype(np.uint8)
        b = (np.clip(v * 1.5, 0, 0.6) * 160).astype(np.uint8)
        img = np.stack([r, g, b], -1)
        # channel edges: orange = main channel 2, blue = channel 1, green = channels 3-4 (when on)
        e = self.engine
        main = e.main_hz() if e is not None else MAIN_HZ
        for c, off in CH_OFF.items():
            if c in (3, 4) and not self.cfg.get("js8_channels"):
                continue
            col = (208, 138, 46) if c == 2 else (70, 140, 230) if c == 1 else (70, 170, 90)
            for f in (main + off - BW / 2, main + off + BW / 2):
                if WF_LO <= f < WF_HI:
                    img[:, min(w - 1, int((f - WF_LO) / (WF_HI - WF_LO) * w))] = col
        return img

    # ---------------------------------------------------------- settings dialog
    def _stop_driver(self):
        if getattr(self, "js8", None) is not None:
            self.js8.close()
            self.js8 = None
        if self.driver:
            self.driver.running = False
            self.driver.join(timeout=3)
            self.driver = None

    def settings(self):
        tk, ttk = self.tk, self.ttk
        # Stop audio while the dialog is open so the device list can be refreshed
        # (shows devices plugged in after the program started).
        self._stop_driver()
        win = tk.Toplevel(self.root)
        win.title("Settings")
        self._settings_win = win
        win.configure(bg=BG)
        win.transient(self.root)
        rate = int(self.cfg.get("rate", 48000))
        dev = {"in": [], "out": []}

        def load_devices():
            for k in ("in", "out"):
                try:
                    dev[k] = list_audio_devices(k, rate)
                except Exception as e:
                    dev[k] = []
                    self.log("Could not list audio devices: %s" % e)

        load_devices()
        yesno = ["yes", "no"]
        rowdef = {
            "call": ("My callsign", "entry", None),
            "country": ("Country rules", "combo", [v["name"] for v in COUNTRIES.values()]),
            "license_class": ("Licence class / qualification", "combo", COUNTRIES[country(self.cfg)]["classes"]),
            "audio_mode": ("Audio goes to", "combo", ["Radio (sound card)", "LAN test (no radio)"]),
            "in_dev": ("Audio input (from radio)", "dev", "in"),
            "out_dev": ("Audio output (to radio)", "dev", "out"),
            "rate": ("Sound card rate", "combo", ["48000", "16000", "8000"]),
            "ptt": ("PTT method", "combo", ["auto (flrig + match my other programs)", "flrig (only)",
                                            "VOX (advanced)", "RTS (advanced)", "DTR (advanced)"]),
            "low_power": ("Low power mode (slow PCs)", "combo", yesno),
            "freq_unknown": ("If the dial frequency is unknown", "combo",
                             ["Don't transmit (recommended)", "Allow - I check the frequency myself"]),
            "freqs": ("Home frequencies for the main-window dropdown (MHz, comma separated; "
                      "a label may follow, e.g. 7.105 40m home, 14.105 20m)", "entry", None),
            "js8_channels": ("Use channels 3-4 (1800 / 2400 Hz, the JS8 area)", "combo", yesno),
            "slow_pc": ("Slower computer: listen on the main channel only", "combo", yesno),
            "theme": ("Theme (colors)", "combo", list(THEMES)),
            "retries": ("Retries before giving up (1-5)", "combo", ["1", "2", "3", "4", "5"]),
            "partial_hours": ("Keep partial files (hours)", "entry", None),
            "fldigi_on": ("Listen to fldigi (receive only - FLMSG forms)", "combo", yesno),
            "fldigi_host": ("fldigi host", "entry", None),
            "fldigi_port": ("fldigi XML-RPC port", "entry", None),
            "flmsg_path": ("FLMSG program (blank = find it)", "entry", None),
            "flmsg_copy": ("Also copy received forms to FLMSG's folder (NBEMS.files/WRAP/recv)", "combo", yesno),
            "js8_enabled": ("Send through JS8Call too (HF Courier always listens to it)", "combo", yesno),
            "js8_port": ("JS8Call TCP API port", "entry", None),
            "auto_hfl": ("Answer HFC? automatically (Network ON only)", "combo", yesno),
            "js8_timing": ("Start announcements on JS8 periods (15 s)", "combo", yesno),
            "callout_remind_min": ("Remind me to Call Out every (min, 0=off)", "entry", None),
            "callout_auto_min": ("Call Out automatically every (min, 0=off)", "entry", None),
            "ask_callout_qsy": ("Ask to Call Out after a frequency change", "combo", yesno),
            "callout_after_missed": ("Call Out after hearing a roll call I missed", "combo", yesno),
            "id_interval_min": ("Station ID every (min, 0=off; Canada: at most 30)", "entry", None),
            "id_at_end": ("Station ID at the end of a link", "combo", yesno),
            "flrig_host": ("flrig host", "entry", None),
            "flrig_port": ("flrig port", "entry", None),
            "port": ("Serial port (RTS/DTR only)", "entry", None),
            "txdelay": ("TX delay (s)", "entry", None),
            "max_level": ("Max speed level (1-8)", "combo", [str(i) for i in range(1, NLEVELS + 1)]),
            "start_level": ("Starting speed level", "combo", [str(i) for i in range(1, NLEVELS + 1)]),
            "resp_timeout": ("Response timeout (s)", "entry", None),
            "idle_disc_min": ("Idle disconnect (min, 0=off)", "entry", None),
            "auto_checkin": ("Answer roll calls automatically (Network ON; with Network OFF HF Courier asks)", "combo", yesno),
            "checkin_text": ("My check-in status (max 8)", "entry", None),
            "rollcall_text": ("My roll call message", "entry", None),
            "max_hops": ("Max relays for Find (1-4)", "combo", ["1", "2", "3", "4"]),
            "share_files": ("Send my Received files when someone asks (Get file)", "combo", yesno),
            "wl_on": ("White list: only roster stations and the callsigns below can use my station", "check", None),
            "wl_extra": ("White list: also allow these callsigns", "entry", None),
            "hold_hours": ("Keep held traffic for (hours, 0 = until delivered)", "entry", None),
            "lim_snr": ("Minimum SNR to keep a file going", "combo", [lim_label("lim_snr", v) for v in LIM_CHOICES["lim_snr"]]),
            "lim_path_snr": ("Minimum SNR to start a file (both ways)", "combo",
                             [lim_label("lim_path_snr", v) for v in LIM_CHOICES["lim_path_snr"]]),
            "lim_time_min": ("Max time per file (per connection)", "combo",
                             [lim_label("lim_time_min", v) for v in LIM_CHOICES["lim_time_min"]]),
            "lim_size_kb": ("Max file size (sending, relaying, receiving, Get file)", "combo",
                            [lim_label("lim_size_kb", v) for v in LIM_CHOICES["lim_size_kb"]]),
            "lim_cool_min": ("Cooldown between file transfers", "combo",
                             [lim_label("lim_cool_min", v) for v in LIM_CHOICES["lim_cool_min"]]),
            "lim_duty": ("TX duty limit (time on the air in any 10 min)", "combo",
                         [lim_label("lim_duty", v) for v in LIM_CHOICES["lim_duty"]]),
            "wf_smooth": ("Waterfall smoothing", "combo", ["Off", "Low", "Medium", "High"]),
            "wf_marks": ("Waterfall markers (scale, channels, callsigns, TX)", "combo", yesno),
            "show_tips": ("Show tooltips", "check", None),
            "upd_auto": ("Check for updates every 8 hours", "check", None),
            "test_log": ("On-air test log (signal reports and timing for testing; no message contents)", "check", None),
            "courier_dir": ("HF Courier folder (your own files to share; blank = HFCourier/files)", "dir", None),
            "flamp_dir": ("FLAMP folder (where FLAMP saves the files it receives)", "dir", None),
            "flmsg_dir": ("FLMSG messages folder", "dir", None),
            "arbiter_on": ("Coordinate with the Arbiter (take turns with other programs on this radio)", "combo", yesno),
            "arbiter_port": ("Arbiter connects to this port (127.0.0.1 only)", "entry", None),
            "ask_long_min": ("Ask before sends longer than", "combo",
                             ["Off" if v <= 0 else "%g min" % v for v in ASK_LONG_CHOICES]),
            "rx_dir": ("Save received files to", "entry", None),
            "net_snr": ("LAN test: noise (SNR dB, blank = none)", "entry", None),
            "net_peers": ("LAN test: send to IPs (blank = all PCs)", "entry", None),
            "net_port": ("LAN test: UDP port", "entry", None),
        }
        tabs = [
            ("Station", ["call", "country", "license_class", "rx_dir", "wf_smooth", "wf_marks", "show_tips", "theme",
                         "test_log", "upd_auto"]),
            ("Radio & Audio", ["audio_mode", "in_dev", "out_dev", "rate", "ptt", "flrig_host", "flrig_port",
                               "port", "txdelay", "freq_unknown"]),
            ("JS8Call", ["js8_enabled", "js8_port"]),
            ("Arbiter", ["arbiter_on", "arbiter_port"]),
            ("Shared files", ["courier_dir", "flamp_dir", "flmsg_dir", "share_files"]),
            ("Roll call & Call Out", ["auto_checkin", "checkin_text", "rollcall_text",
                                      "auto_hfl", "js8_timing", "callout_remind_min", "callout_auto_min",
                                      "ask_callout_qsy", "callout_after_missed"]),
            ("Station ID", ["id_interval_min", "id_at_end"]),
            ("Speed & Links", ["max_level", "start_level", "resp_timeout", "idle_disc_min", "max_hops", "retries"]),
            ("Channels", ["js8_channels", "slow_pc"]),
            ("Network", ["wl_on", "wl_extra", "share_files", "hold_hours", "partial_hours"]),
            ("Limits", ["lim_path_snr", "lim_snr", "lim_time_min", "lim_size_kb", "lim_cool_min", "lim_duty", "ask_long_min"]),
            ("FLMSG", ["flmsg_path", "flmsg_copy"]),
            ("LAN test", ["net_snr", "net_peers", "net_port"]),
        ]
        sim = bool(self.cfg.get("sim_lock"))
        lim_note = ("Limits protect your radio from long data runs. Short texts, ACKs, Call Outs, check-ins and "
                    "EMERGENCY are never held back. Relays use their own limits. While file traffic waits, the "
                    "Forward button counts down; click it to send now anyway.")
        if sim:            # opened from the Virtual Net: nothing here can reach a radio
            tabs = [(t, [k for k in ks if k not in SIM_LOCKED_KEYS]) for t, ks in tabs]
            tabs = [(t, ks) for t, ks in tabs if ks]
        try:                                   # 2.0.4: tabs down the left side, so all of them always show
            st_ = ttk.Style(win)
            st_.configure("Side.TNotebook", tabposition="wn")
            st_.configure("Side.TNotebook.Tab", width=18, anchor="w")
            nb = ttk.Notebook(win, style="Side.TNotebook")
        except tk.TclError:
            nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        rows = []
        for title, keys in tabs:
            fr = ttk.Frame(nb, padding=10)
            nb.add(fr, text=title)
            for i, k in enumerate(keys):
                rows.append((fr, i, k) + rowdef[k])
            if title == "Network":
                ttk.Label(fr, text="Group roster").grid(row=len(keys), column=0, sticky="w", pady=(10, 3))
                rf = ttk.Frame(fr)
                rf.grid(row=len(keys), column=1, sticky="w", pady=(10, 3))
                rl = ttk.Label(rf)
                rb_ = ttk.Button(rf, text="Remove roster", command=lambda: self.remove_roster(roster_look))

                def roster_look(rl=rl, rb_=rb_):
                    n_ = len(self.cfg.get("group") or [])
                    try:
                        rl.configure(text="%d stations" % n_ if n_ else "none loaded (Import CSV on the main window)")
                        rb_.pack_forget()
                        if n_:
                            rb_.pack(side="left", padx=10)
                    except tk.TclError:
                        pass                       # Settings was closed meanwhile
                rl.pack(side="left")
                roster_look()
            if title == "Limits":
                ttk.Label(fr, text=lim_note, style="Dim.TLabel", wraplength=560, justify="left").grid(
                    row=len(keys), column=0, columnspan=2, sticky="w", pady=(10, 0))
        if sim:
            fr = ttk.Frame(nb, padding=10)
            nb.add(fr, text="Radio (locked)")
            ttk.Label(fr, text="SIMULATION - NOT ON THE AIR\n\nThis HF Courier window was opened from the Virtual Net.\n"
                      "Audio devices, PTT, flrig, serial port and JS8Call are switched off and can't be\n"
                      "changed here, so it can never key a radio.\n\n"
                      "To operate on the air, start HF Courier normally (not from the Virtual Net).",
                      justify="left").pack(anchor="w")
        vars_, combos = {}, {}

        def dev_values(k, saved):
            vals = [d for d, _ in dev[k]]
            names = [n for _, n in dev[k]]
            if saved and saved not in names:
                vals.append("(not plugged in) " + saved)
            return vals

        def dev_text(k, saved):
            for d, n in dev[k]:
                if (saved and n == saved) or (not saved and d.startswith("Default: ")):
                    return d
            if saved:
                return "(not plugged in) " + saved
            return dev[k][0][0] if dev[k] else ""

        lic_w = None
        for (win_, gr, key, label, kind, opts) in rows:
            gc = 0
            ttk.Label(win_, text=label).grid(row=gr, column=0, sticky="w", padx=(0, 8), pady=3)
            v = tk.StringVar()
            if kind == "dev":
                saved = self.cfg.get(key)
                saved = None if isinstance(saved, int) else saved
                v.set(dev_text(opts, saved))
                w = ttk.Combobox(win_, textvariable=v, values=dev_values(opts, saved), width=40, state="readonly")
                combos[key] = (w, opts)
            elif kind == "entry":
                v.set(str(self.cfg.get(key, "")))
                w = ttk.Entry(win_, textvariable=v, width=42)
            elif kind == "dir":                          # 2.0.1: a folder, with Browse
                v.set(str(self.cfg.get(key, "") or ""))
                w = ttk.Entry(win_, textvariable=v, width=42)

                def browse(v=v, label=label, win_=win_):
                    from tkinter import filedialog
                    d = filedialog.askdirectory(parent=win_, title=label.split(" (")[0],
                                                initialdir=v.get() or os.path.expanduser("~"))
                    if d:
                        v.set(d)
                ttk.Button(win_, text="Browse...", command=browse).grid(row=gr, column=2, sticky="w", padx=4)
            elif kind == "check":                        # 1.9.15: a real checkbox
                v.set("yes" if self.cfg.get(key, True) else "no")
                w = ttk.Checkbutton(win_, variable=v, onvalue="yes", offvalue="no")
            else:
                val = self.cfg.get(key, "")
                if key == "ptt":
                    val = next((o for o in opts if o.split(" ")[0] == val), opts[0])
                if key == "audio_mode":
                    val = opts[1] if val == "lan" else opts[0]
                if key == "freq_unknown":
                    val = opts[1] if val == "allow" else opts[0]
                if key == "country":
                    val = COUNTRIES[country(self.cfg)]["name"]
                if key == "license_class":
                    val = str(val).replace("Canada: ", "")
                    if val not in opts:
                        val = COUNTRIES[country(self.cfg)]["default"]
                if key in LIM_DEFAULTS:
                    val = lim_label(key, cfg_float(self.cfg, key, LIM_DEFAULTS[key]))
                if key == "ask_long_min":
                    a = cfg_float(self.cfg, key, 8)
                    val = "Off" if a <= 0 else "%g min" % a
                v.set(("yes" if val else "no") if key in YESNO_KEYS else str(val))
                w = ttk.Combobox(win_, textvariable=v, values=opts, width=40, state="readonly")
            w.grid(row=gr, column=1, sticky="w", padx=4, pady=3)
            vars_[key] = v
            if key == "license_class":
                lic_w = w

        def country_changed(*_):
            c = next((c for c, v in COUNTRIES.items() if v["name"] == vars_["country"].get()), "US")
            lic_w.configure(values=COUNTRIES[c]["classes"])
            if vars_["license_class"].get() not in COUNTRIES[c]["classes"]:
                vars_["license_class"].set(COUNTRIES[c]["default"])
        vars_["country"].trace_add("write", country_changed)

        want_wizard = [False]

        def refresh():
            load_devices()
            for key, (w, k) in combos.items():
                cur = self._dev_name(vars_[key].get())
                w.configure(values=dev_values(k, cur))
                vars_[key].set(dev_text(k, cur))

        def close(save):
            if save:
                c = valid_call(vars_["call"].get())
                if not c:
                    self.write("Enter a valid callsign in Settings.", "err")
                    return
                new = dict(self.cfg)
                try:
                    for k, v in vars_.items():
                        s_ = v.get().strip()
                        if k in ("in_dev", "out_dev"):
                            new[k] = self._dev_name(s_)
                        elif k in ("rate", "max_level", "start_level", "flrig_port", "open_slots", "max_hops",
                                   "js8_port"):
                            new[k] = int(s_)
                        elif k in ("txdelay", "tx_level", "resp_timeout", "idle_disc_min", "callout_remind_min",
                                   "callout_auto_min"):
                            new[k] = float(s_ or 0)
                        elif k in YESNO_KEYS:
                            new[k] = s_ == "yes"
                        elif k == "ask_long_min":
                            new[k] = lim_parse(s_)
                        elif k in LIM_DEFAULTS:
                            new[k] = lim_parse(s_)
                        elif k == "checkin_text":
                            new[k] = s_[:CHECKIN_TEXT_MAX]
                        elif k == "ptt":
                            new[k] = s_.split(" ")[0]
                        elif k == "audio_mode":
                            new[k] = "lan" if s_.startswith("LAN") else "card"
                        elif k == "freq_unknown":
                            new[k] = "allow" if s_.startswith("Allow") else "block"
                        elif k == "country":
                            new[k] = next(c for c, v in COUNTRIES.items() if v["name"] == s_)
                        elif k == "id_interval_min":
                            new[k] = float(s_ or 0)
                        elif k == "net_port":
                            new[k] = int(s_ or 47011)
                        else:
                            new[k] = s_
                except ValueError as e:
                    self.write("Settings: %s" % e, "err")
                    return
                new["call"] = c
                old_theme = self.cfg.get("theme")
                self.cfg.clear()
                self.cfg.update(new)
                save_cfg(self.cfg)
                if self.cfg.get("theme") != old_theme:
                    self.apply_theme()
            win.destroy()
            if want_wizard[0] and save:
                self.root.after(200, self.ptt_wizard)
                return
            if save and getattr(self, "_first_run", False) and not self.cfg.get("ptt_ok"):
                self._first_run = False
                self.root.after(200, self.ptt_wizard)      # first time: find the PTT method
                return
            self._restart()

        bf = ttk.Frame(win)
        bf.pack(fill="x", padx=8, pady=8)
        if not sim:
            ttk.Button(bf, text="Refresh audio devices", command=refresh).pack(side="left")

        def wizard():
            want_wizard[0] = True
            close(True)
        if not sim:
            ttk.Button(bf, text="Check flrig / PTT...", command=wizard).pack(side="left", padx=6)

        def copy_setup():
            for k in ("in_dev", "out_dev", "ptt_from", "ptt_line"):
                self.cfg[k] = None if k in ("in_dev", "out_dev") else ""
            msgs = []
            auto_setup(self.cfg, msgs.append)
            for m in msgs:
                self.write(m, "sys")
            if not msgs:
                self.write("No WSJT-X / JS8Call / fldigi settings or radio sound card found to copy.", "err")
            save_cfg(self.cfg)
            for key in ("in_dev", "out_dev"):
                vars_[key].set(dev_text(combos[key][1], self.cfg.get(key)))
        if not sim:
            ttk.Button(bf, text="Copy from my other programs", command=copy_setup).pack(side="left", padx=6)
        ttk.Button(bf, text="Frequencies...", command=self.freq_table_window).pack(side="left", padx=6)
        ttk.Button(bf, text="Rules...", command=lambda: self.rules_window(
            next((c for c, v in COUNTRIES.items() if v["name"] == vars_["country"].get()), "US"))
                   ).pack(side="left", padx=6)

        def update():
            win.destroy()
            self._restart()                      # Settings had stopped the radio side
            self.install_update()
        if not sim:
            ttk.Button(bf, text="Install from a zip...", command=update).pack(side="left", padx=6)
        ttk.Button(bf, text="Save", command=lambda: close(True)).pack(side="right")
        ttk.Button(bf, text="Cancel", command=lambda: close(False)).pack(side="right", padx=4)
        win.protocol("WM_DELETE_WINDOW", lambda: close(False))

    # ---------------------------------------------------------- 1.9.9: Report a problem
    REPORT_DROP_KEYS = ("roster", "group", "wl_extra", "heard_seed", "rc_list", "emergency_until", "emergency_basis", "send_ok")
    REPORT_MSG_KEEP = ("***", "check-in", "ROLL CALL", "Roll call", "Call Out", "Path to", "Could not", "HELD",
                       "Delivered", "Handed", "Not sent", "Transmit", "Channel", "Switched", "fldigi", "Suggested",
                       "No known path", "Gave up", "Problem report", "Settings")

    def report_problem(self):
        """A short description + today's log in one zip the tester saves where they like and sends
        to K7VDA on Telegram. Leaves out the roster, message contents, passwords and keys."""
        tk, ttk = self.tk, self.ttk
        win = tk.Toplevel(self.root)
        win.title("Report a problem")
        win.configure(bg=BG)
        win.transient(self.root)
        win.geometry("620x440")
        f = ttk.Frame(win, padding=12)
        f.pack(fill="both", expand=True)
        tk.Label(f, text="Report a problem", bg=BG, fg=ACC, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(f, text="What happened? What did you expect? (a few lines is plenty)", wraplength=580).pack(
            anchor="w", pady=(6, 4))
        txt = tk.Text(f, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", wrap="word", height=9,
                      font=("Segoe UI", 10))
        txt.pack(fill="both", expand=True)
        ttk.Label(f, text="The zip holds your description, HF Courier's log for today and yesterday, your version and "
                          "settings. It leaves out your roster, message contents, passwords and keys.",
                  style="Dim.TLabel", wraplength=580, justify="left").pack(anchor="w", pady=(8, 0))
        st = ttk.Label(f, text="", wraplength=580, justify="left")
        st.pack(anchor="w", pady=(6, 0))
        bf = ttk.Frame(f)
        bf.pack(fill="x", pady=(8, 0))

        def save():
            from tkinter import filedialog
            desc = txt.get("1.0", "end").strip()
            if not desc:
                st.configure(text="Please write a short description first.")
                return
            name = "HF Courier-report-%s-%s.zip" % (re.sub(r"[^A-Za-z0-9]", "", self.cfg.get("call", "N0CALL")),
                                                time.strftime("%Y%m%d-%H%M"))
            desk = os.path.join(os.path.expanduser("~"), "Desktop")
            od = os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop")
            start = od if os.path.isdir(od) else (desk if os.path.isdir(desk) else os.path.expanduser("~"))
            p = filedialog.asksaveasfilename(parent=win, title="Save the problem report", initialdir=start,
                                             initialfile=name, defaultextension=".zip",
                                             filetypes=[("Zip file", "*.zip")])
            if not p:
                return
            try:
                self._write_report(p, desc)
            except OSError as e:
                st.configure(text="Could not save it: %s" % e)
                return
            st.configure(text="Saved: %s\n\nPlease send this zip to K7VDA on Telegram. Thank you!" % p)
            self.write("Problem report saved to %s - send it to K7VDA on Telegram." % p, "ok")
            self._show_file(p)
            for w_ in bf.winfo_children():
                w_.destroy()
            ttk.Button(bf, text="Close", command=win.destroy).pack(side="right")
        ttk.Button(bf, text="Save report...", command=save).pack(side="right")
        ttk.Button(bf, text="Cancel", command=win.destroy).pack(side="right", padx=4)
        txt.focus_set()

    def _scrub_log(self, lines):
        out = []
        for ln in lines:
            parts = ln.split(" ", 2)
            if len(parts) < 3:
                continue
            kind, text = parts[1], parts[2]
            if kind == "MSG":
                if not text.startswith(self.REPORT_MSG_KEEP):        # message contents stay out
                    continue
            elif kind == "LOG":
                for tag in ("JS8Call TX:", "Sent through JS8Call:", "DELIVERED through JS8Call", "Question:"):
                    if tag in text:
                        text = text.split(tag)[0] + tag + " (text left out)"
            out.append("%s %s %s" % (parts[0], kind, text.rstrip("\n")))
        return out

    def _write_report(self, path, desc):
        import zipfile
        import platform
        logs = os.path.join(app_home(self.cfg), "logs")
        z = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED)
        head = ["HF Courier %s problem report" % VERSION, "Callsign: %s" % self.cfg.get("call"),
                "Made: %s (local), %s UTC" % (time.strftime("%Y-%m-%d %H:%M"),
                                              time.strftime("%Y-%m-%d %H:%M", time.gmtime())),
                "Computer: %s %s, Python %s" % (platform.system(), platform.release(), platform.python_version()),
                "", "Description:", desc, ""]
        z.writestr("description.txt", "\n".join(head))
        for day in (time.time(), time.time() - 86400):            # 2.0.3: on-air test logs too (UTC days)
            fn = os.path.join(logs, "testlog-%s.txt" % time.strftime("%Y-%m-%d", time.gmtime(day)))
            if os.path.exists(fn):
                z.write(fn, "logs/" + os.path.basename(fn))
        for day in (time.time(), time.time() - 86400):
            fn = os.path.join(logs, time.strftime("%Y-%m-%d", time.localtime(day)) + ".txt")
            if os.path.exists(fn):
                with open(fn, encoding="utf-8", errors="replace") as fh:
                    z.writestr("logs/" + os.path.basename(fn), "\n".join(self._scrub_log(fh.readlines())) + "\n")
        safe = {k: v for k, v in self.cfg.items()
                if k not in self.REPORT_DROP_KEYS and not any(w in k.lower() for w in ("pass", "key", "token", "secret"))}
        z.writestr("settings.json", json.dumps(safe, indent=1, default=str))
        e = self.engine
        if e is not None:
            now = e.now_feed
            z.writestr("state.json", json.dumps(dict(
                state=e.state, band=e.band, network=e.network_on,
                heard=sorted([c, round(snr, 1), int(now - t)] for c, (t, snr) in e.heard.items()),
                outbox=len(e.fwdq) + len(e.failed), forward_box=len(e.fwdbox), partial_files=len(e.partials),
                limits={k: e.lim(k) for k in LIM_DEFAULTS}, duty_pct=round(e.duty(now), 1),
                channels_rx=e.rx_channels(), pb_off=sorted(e.pb_off)),
                indent=1))
        z.close()

    def _show_file(self, p):
        import subprocess
        try:
            if sys.platform.startswith("win"):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", p])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(p)])
        except OSError:
            pass

    # ---------------------------------------------------------- updates
    UPD_EVERY_S = 8 * 3600

    def _upd_look(self):
        """The Updates button: plain, or in colour and "Update available"."""
        b = getattr(self, "upd_b", None)
        if b is None:
            return
        new = str(self.cfg.get("upd_seen") or "")
        avail = bool(new) and ver_key(new) > ver_key(VERSION)
        text = "Updating..." if getattr(self, "_upd_busy", False) else "Update available" if avail else "Updates"
        try:
            b.configure(text=text, bg=ACC if avail else PANEL, fg=BG if avail else FG)
        except Exception:
            pass

    def _upd_quiet(self):
        """True when HF Courier has nothing under way: safe to check, or to restart."""
        e = self.engine
        d = self.driver
        w = getattr(self, "_settings_win", None)
        if w is not None and w.winfo_exists():
            return False
        return e is None or (e.state == "idle" and not e.tx_busy and not e.rc_active and not e.rc_pending
                             and e.nb is None and e.fill is None and e.fill_tx is None and e.offer_tx is None
                             and e.checkin_at is None and not e.ctrlq
                             and not (d is not None and (d.tune_on or d.job)))

    def _upd_tick(self):
        """Once a minute: is the 8-hour check due? Never while linked, sending or in a roll call."""
        try:
            if (self.cfg.get("upd_auto", True) and not sim_locked(self.cfg) and not getattr(self, "_upd_busy", False)
                    and abs(time.time() - float(self.cfg.get("upd_last", 0) or 0)) >= self.UPD_EVERY_S
                    and self._upd_quiet()):
                self.check_updates(quiet=True)
        except Exception:
            pass
        self.root.after(60000, self._upd_tick)

    def check_updates(self, quiet=False):
        """2.0.8: the Updates button (or the 8-hour check, quiet=True: no window, only the button and a log
        line). The internet part runs in the background, away from the audio."""
        if sim_locked(self.cfg) or getattr(self, "_upd_busy", False):
            return
        if getattr(self, "_upd_checking", False):
            self._upd_quietly = self._upd_quietly and quiet
            return
        self._upd_checking, self._upd_quietly = True, quiet
        if not quiet:
            self.log("Checking for updates...")

        def run():
            try:
                r = dict(new=updater.latest())
            except Exception as e:
                r = dict(err=str(e) or type(e).__name__)
            self.ui_q.put(("upd_found", r))
        threading.Thread(target=run, daemon=True).start()

    def _upd_found(self, r):
        self._upd_checking = False
        quiet = self._upd_quietly
        # no internet: the automatic check tries again in an hour instead of 8
        self.cfg["upd_last"] = time.time() - (self.UPD_EVERY_S - 3600 if r.get("err") else 0)
        new = r.get("new")
        if new:
            self.cfg["upd_seen"] = new["version"]
        save_cfg(self.cfg)
        self._upd_look()
        if r.get("err"):
            if not quiet:
                self._ask("upd", "Can't check for updates", "HF Courier couldn't reach the internet or GitHub.\n\n"
                          "If you have a newer HF Courier zip, you can install it from there.",
                          [("Install from a zip...", self.install_update), ("Close", None)])
            return
        if ver_key(new["version"]) <= ver_key(VERSION):
            if not quiet:
                self._ask("upd", "Updates", "You have the latest version (%s)." % ver_num(VERSION), [("OK", None)])
            return
        if quiet:
            self.log("HF Courier %s is available. Press Update available when you're ready." % ver_num(new["version"]))
            return
        self._ask("upd", "Update available", "HF Courier %s is available. You have %s.\n\nInstall it now and restart?"
                  % (ver_num(new["version"]), ver_num(VERSION)),
                  [("Yes", lambda: self._upd_install(new=new)), ("No", None)])

    def _upd_install(self, new=None, path=None):
        """Download (or read), check and unpack in the background; then swap the files and restart as soon as
        nothing is under way."""
        if getattr(self, "_upd_busy", False):
            return
        self._upd_busy = True
        self._upd_look()
        self.write("Getting the update ready. HF Courier keeps working until it restarts.", "sys")
        here = os.path.dirname(os.path.abspath(__file__))

        def run():
            try:
                if path:
                    with open(path, "rb") as f:
                        data = f.read()
                else:
                    data = updater.download(new)
                r = dict(ready=updater.prepare(data, here))
            except Exception as e:
                r = dict(err=str(e) or type(e).__name__)
            self.ui_q.put(("upd_ready", r))
        threading.Thread(target=run, daemon=True).start()

    def _upd_ready(self, r):
        if r.get("err"):
            self._upd_busy = False
            self._upd_look()
            self.write("The update was not installed: %s. Nothing was changed." % r["err"], "err")
            return
        self._upd_swap(r["ready"])

    def _upd_swap(self, ready, said=False):
        if not self._upd_quiet():
            if not said:
                self.write("The update is ready. HF Courier restarts when it's done with the current traffic.", "sys")
            self.root.after(1000, lambda: self._upd_swap(ready, True))
            return
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            kept = updater.install(ready, here, os.path.join(app_home(self.cfg), "previous_versions"), VERSION)
        except Exception as e:
            self._upd_busy = False
            self._upd_look()
            self.write("The update was not installed: %s. Your version was put back." % e, "err")
            return
        self.write("Updated to %s. Restarting HF Courier... (the old version is kept in %s)" % (
            ready["version"], kept), "ok")
        self.root.after(300, lambda: self._relaunch(here))

    def _relaunch(self, here):
        import subprocess
        if getattr(self, "js8", None) is not None:
            self.js8.close()
        kw = {} if sys.platform.startswith("win") else dict(start_new_session=True)
        args = [sys.executable, os.path.join(here, "hfcourier.py")]
        # saves Stations heard, Outbox and partial files, and lets go of the sound card and flrig first
        try:
            self._quit()
        finally:
            subprocess.Popen(args, cwd=here, **kw)

    def install_update(self):
        """Settings > Install from a zip...: a zip you already have (USB stick, Downloads, or an older version
        from previous_versions). Settings, roster and received files are kept (they live in your user folder)."""
        from tkinter import filedialog
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        p = filedialog.askopenfilename(title="Choose the HF Courier update zip",
                                       initialdir=dl if os.path.isdir(dl) else None,
                                       filetypes=[("HF Courier zip", "*.zip"), ("All files", "*.*")])
        if not p:
            return
        try:
            newv = updater.zip_version(p)
        except Exception as e:
            self.write("Not a valid HF Courier update: %s" % e, "err")
            return
        older = ver_key(newv) < ver_key(VERSION)
        self._ask("upd", "Install update", "%sYou have %s. Install %s now and restart?\n\nYour settings, roster and "
                  "received files are kept." % ("This is an OLDER version. " if older else "", ver_num(VERSION),
                                                ver_num(newv)),
                  [("Yes", lambda: self._upd_install(path=p)), ("No", None)])

    # ---------------------------------------------------------- PTT setup wizard
    def ptt_wizard(self):
        """flrig check: like other digital-mode programs, HF Courier keys every radio through flrig.
        Finds/starts flrig, shows the radio, frequency and mode, test-keys (no audio) and
        explains the flrig setting to change if the radio didn't key."""
        tk, ttk = self.tk, self.ttk
        if sim_locked(self.cfg):
            self.write("Simulation only: no radio to check.", "err")
            return
        self._stop_driver()
        win = tk.Toplevel(self.root)
        win.title("Check flrig / PTT")
        win.configure(bg=BG)
        win.transient(self.root)
        win.geometry("660x420")
        f = ttk.Frame(win, padding=12)
        f.pack(fill="both", expand=True)
        cur = ttk.Label(f, text="", font=("Segoe UI", 11, "bold"), foreground=ACC, wraplength=620, justify="left")
        cur.pack(anchor="w", pady=(0, 10))
        msg = ttk.Label(f, text="", justify="left", wraplength=620)
        msg.pack(anchor="w")
        bf = ttk.Frame(f)
        bf.pack(anchor="w", pady=8)
        st = dict(proxy=None)

        def buttons(*specs):
            for w in bf.winfo_children():
                w.destroy()
            for i, (t, cmd) in enumerate(specs):
                ttk.Button(bf, text=t, command=cmd).pack(side="left", padx=(0 if i == 0 else 6, 0))

        def step_find():
            cur.configure(text="Looking for flrig ...")
            msg.configure(text="HF Courier keys your radio through flrig, like fldigi and other digital-mode programs.\n"
                               "Your radio, its COM port and its PTT method are set up once in flrig.")
            buttons()
            win.update()
            p, name = start_flrig(self.cfg, lambda t: None, wait=20)
            if not p:
                cur.configure(text="flrig is not running.")
                msg.configure(text=(
                    "Start flrig and connect it to your radio, then press Check again.\n\n"
                    "flrig is free: https://sourceforge.net/projects/fldigi/files/flrig/\n"
                    "flrig must have its XML-RPC server on %s port %s (flrig defaults)."
                    % (self.cfg.get("flrig_host", "127.0.0.1"), self.cfg.get("flrig_port", 12345))))
                buttons(("Check again", step_find), ("Close", done))
                return
            st["proxy"] = p
            step_show()

        def step_show():
            info = flrig_info(st["proxy"])
            warn = mode_warning(info.get("mode"))
            cur.configure(text="flrig found: %s   %s   %s" % (info.get("rig") or "?", _fmt_freq(info.get("freq")),
                                                             info.get("mode") or ""))
            text = ("Next, HF Courier will ask flrig to key the transmitter for 1.5 seconds WITHOUT audio,\n"
                    "so nothing is radiated (on SSB, no audio = no RF). Watch the radio's TX light or meter.")
            if warn:
                text = "Warning: " + warn + ".\n\n" + text
            msg.configure(text=text)
            buttons(("Key the radio through flrig", step_key), ("Close", done))

        def step_key():
            cur.configure(text="Keying through flrig ... watch the radio")
            buttons()
            win.update()
            try:
                st["proxy"].rig.set_ptt(1)
                time.sleep(1.5)
            except Exception as e:
                cur.configure(text="flrig refused the PTT command: %s" % e)
                buttons(("Check again", step_find), ("Close", done))
                return
            finally:
                try:
                    st["proxy"].rig.set_ptt(0)
                except Exception:
                    pass
            cur.configure(text="Did the radio's TX light come on (or the meter move)?")
            msg.configure(text="")
            buttons(("YES, it transmitted", step_ok), ("No, nothing happened", step_fix), ("Try again", step_key))

        def step_fix():
            cur.configure(text="flrig could not key this radio. Change flrig's PTT setting:")
            msg.configure(text=(
                "In flrig open  Config > Setup > PTT-Generic  (in older flrig: Config > Setup > PTT)\n"
                "and choose how YOUR interface keys the radio:\n\n"
                "  - Radio with CAT PTT (most modern radios, e.g. FT-991A, IC-7300): PTT via CAT\n"
                "  - Cable/interface keyed by RTS or DTR (Digirig, many CI-V/CAT cables, older radios\n"
                "    like the IC-706MKIIG): choose RTS or DTR on the interface's COM port\n"
                "    (often the same port flrig already uses for the radio)\n"
                "  - SignaLink or other VOX interface: PTT can stay on CAT; the interface keys itself\n"
                "    from the audio. (If the radio still doesn't key on SignaLink, raise its DLY/TX knobs.)\n\n"
                "Press Init in flrig after changing it, then press Test again here."))
            buttons(("Test again", step_key), ("Close", done))

        def step_ok():
            if self.cfg.get("ptt") not in ("auto", "flrig"):
                self.cfg["ptt"] = "auto"
            self.cfg["ptt_ok"] = True
            save_cfg(self.cfg)
            cur.configure(text="PTT through flrig works. HF Courier is ready to transmit.")
            msg.configure(text="Run this check again any time from Settings > Check flrig / PTT...")
            buttons(("Done", done))

        def done():
            win.destroy()
            self._restart()

        win.protocol("WM_DELETE_WINDOW", done)
        step_find()

    @staticmethod
    def _dev_name(text):
        if not text:
            return None
        for p in ("Default: ", "(not plugged in) "):
            if text.startswith(p):
                return text[len(p):]
        return text

    def _quit(self):
        if self.driver:
            self.driver.running = False
            self.driver.join(timeout=2)
        if self.engine:
            self.engine.save_state()
            self.engine.save_net(self.engine.now_feed)
            self.engine._partials_dirty = True
            self.engine.save_partials()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    App().run()


if __name__ == "__main__":
    main()
