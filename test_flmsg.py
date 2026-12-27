# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""FLMSG simulation (1.9.7): checksum, finding forms in fldigi text, rebuilding from damaged
copies, and sending a form over HF Courier (direct and through a relay with fading).
Usage: python test_flmsg.py"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hfcourier as F

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print("%-52s %s  %s" % (name, "OK " if ok else "FAIL", detail), flush=True)


# a made-up form in FLMSG's file layout (not anyone's real traffic)
FORM = ("<flmsg>4.0.24\r\n:hdr_ed:22 \r\nN0CALL 20261216013000\r\n<ics213>\r\n"
        ":to:9 NET CONTROL\r\n:fm:6 N0CALL\r\n:sb:15 SHELTER STATUS\r\n:d1:10 2026-12-16\r\n:t1:5 1830L\r\n"
        ":mg:198 Shelter at Lincoln school open. 42 people, 3 need medical checks. Water for 2 days, "
        "food for 3. Generator running, fuel for 18 hours. Need cots (20) and blankets. Roads north "
        "of town passable, south closed.\r\n:s1:6 N0CALL\r\n:p1:8 OPERATOR\r\n")


def damage(s, rate, rng):
    """fldigi-style copy errors: wrong, dropped or extra characters."""
    out = []
    for ch in s:
        r = rng.random()
        if r < rate / 3:
            out.append(rng.choice("etaoinshrdlu ETAOIN0123456789"))
        elif r < 2 * rate / 3:
            continue
        elif r < rate:
            out.append(ch)
            out.append(rng.choice("etaoin e"))
        else:
            out.append(ch)
    return "".join(out)


def text_tests():
    # 1) checksum agrees with FLMSG's published examples
    w = F.make_wrap("K8JTK test message.txt", "This is a test message from K8JTK.")
    check("checksum matches FLMSG's published example (EB84)", "[WRAP:chksum EB84]" in w)
    # 2) a form found in fldigi's received text among other chatter
    rx = "CQ CQ de W7XYZ\n... " + F.make_wrap("N0CALL-20261216-1830.213", FORM) + "\nK W7XYZ 73\n"
    f = F.find_wraps(rx)
    check("form found in fldigi text, checksum good", len(f) == 1 and f[0][3] and f[0][1] == FORM, f and f[0][0])
    # 3) damaged copy is caught (never saved as good)
    rng = random.Random(4)
    bad = F.find_wraps(F.make_wrap("x.213", FORM).replace("42 people", "47 people"))
    check("damaged copy is caught by the checksum", bad and not bad[0][3])
    # 4) rebuilding from several damaged copies
    print("\n   Rebuilding a %d-character form from damaged copies (100 tries each):" % len(FORM))
    print("   %-26s %10s %10s %10s %10s" % ("copy errors per 100 chars", "1 copy", "2 copies", "3 copies", "4 copies"))
    wrong = 0
    name = "N0CALL-20261216-1830.213"
    chk = F.wrap_crc("[WRAP:fn %s]" % name + FORM)
    for rate in (0.002, 0.005, 0.01, 0.02, 0.03):
        row = []
        for ncop in (1, 2, 3, 4):
            ok = 0
            for t in range(100):
                copies = [damage(FORM, rate, rng) for _ in range(ncop)]
                got = F.combine(name, chk, copies, max_tries=32)
                if got == FORM:
                    ok += 1
                elif got is not None:
                    wrong += 1
            row.append("%d%%" % ok)
        print("   %-26s %10s %10s %10s %10s" % ("%.1f" % (rate * 100), *row), flush=True)
    check("never rebuilt a wrong form", wrong == 0, "%d wrong" % wrong)


def radio_tests():
    """The same form as an attachment over HF Courier's own modem."""
    import sim_test as S
    data = FORM.encode()
    # direct, poor signal
    A, B = "W7QQQ", "W7KKK"
    # 2.0.6: -3 dB is right at the default minimum to start a file (-3 dB both ways), so a file
    # waits there; this checks the form path itself, with that minimum set lower
    ms = S.MultiSim([A, B], -3, seed=4, cfgs={A: dict(lim_path_snr=-6.0)})
    ms.st[A].cmd_send_msg(B, "ICS-213", "", [("N0CALL-20261216-1830.213", data)], 0)
    ms.run(900, stop=lambda: ms.events(B, "message"))
    got = ms.events(B, "message")
    ok = got and got[0]["files"] and got[0]["files"][0][1] == data
    check("form over HF Courier, direct at -3 dB, arrives exact", bool(ok), "%.0f s" % ms.t)
    # through a relay
    R = "W7MID"
    ms = S.MultiSim([A, R, B], 3, cfgs={R: dict(network=True)},
                    links={frozenset((A, R)), frozenset((R, B))}, seed=6)
    ms.st[A].routes[B] = ([R], 0.0)
    ms.st[A]._link(R, B, 3.0, 0.0)
    ms.st[A]._hear(R, 3.0, 0.0)
    ms.st[R]._hear(B, 3.0, 0.0)
    ms.st[A].cmd_send_msg(B, "ICS-213", "", [("N0CALL-20261216-1830.213", data)], 0)
    ms.run(1200, stop=lambda: ms.events(B, "message"))
    got = ms.events(B, "message")
    ok = got and got[0]["files"] and got[0]["files"][0][1] == data
    check("form over HF Courier through a relay, arrives exact", bool(ok), "%.0f s, via %s" % (
        ms.t, got[0].get("via") if got else None))
    w = F.make_wrap("N0CALL-20261216-1830.213", FORM)
    check("arrived form re-checks with FLMSG's checksum", F.find_wraps(w)[0][3])


if __name__ == "__main__":
    text_tests()
    if "--text" not in sys.argv:
        radio_tests()
    bad = [n for n, ok in RESULTS if not ok]
    print("ALL OK" if not bad else "FAILED: %s" % ", ".join(bad))
