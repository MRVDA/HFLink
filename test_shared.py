# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.1 shared files: folders come from Settings (nothing is looked for on its own), only files the
operator shares are offered for Get file, IDs come from the contents, and a shared file goes to a
station that asks for it."""
import os, sys, tempfile
sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else ".")
import numpy as np
import hfcourier as H
import sim_test as S

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

home = tempfile.mkdtemp()
cfg = dict(H.DEFAULTS, call="W7AAA", rx_dir=os.path.join(home, "HFCourier", "received"))
chk("new install: no FLAMP or FLMSG folder assumed", H.share_dir(cfg, "flamp_dir") == "" and H.share_dir(cfg, "flmsg_dir") == "")
chk("HF Courier folder defaults to HFCourier/files", H.share_dir(cfg, "courier_dir") == os.path.join(home, "HFCourier", "files"))
chk("nothing shared by default", not cfg.get("shared"))
fl = os.path.join(home, "flamp")
os.makedirs(fl)
data = bytes(np.random.default_rng(3).integers(0, 256, 900, dtype=np.uint8))
pth = os.path.join(fl, "sitrep.b2s")
open(pth, "wb").write(data)
open(os.path.join(fl, "other.txt"), "wb").write(b"x")
chk("folder listing", [os.path.basename(x) for x in H.folder_files(fl)] == ["other.txt", "sitrep.b2s"])
chk("ID from the contents, same everywhere", H.file_id(data) == H.file_id(bytes(data)) and len(H.file_id(data)) == 4
    and H.file_id(data) != H.file_id(b"x"), H.file_id(data))
e = H.Engine(dict(cfg), lambda *a, **k: None)
chk("not shared: not offered", e._find_file("sitrep.b2s") is None)
e.cfg["shared"] = [pth]
chk("shared: offered", e._find_file("SITREP.B2S") == pth)

# a shared FLAMP file goes to a station that asks for it (Get file)
ms = S.MultiSim(["W7AAA", "W7BBB"], 6, cfgs={"W7AAA": dict(network=True, rx_dir=cfg["rx_dir"], shared=[pth]),
                                              "W7BBB": dict(network=True, rx_dir=os.path.join(home, "b", "received"))}, seed=4)
A, B = ms.st["W7AAA"], ms.st["W7BBB"]
B.heard["W7AAA"] = (0.0, 6.0)
A.heard["W7BBB"] = (0.0, 6.0)
B.cmd_get_file("sitrep.b2s", 0.0)
ms.run(400, stop=lambda: [k for k in ms.events("W7BBB", "fill") if k.get("what") in ("done", "failed")])
done = [k for k in ms.events("W7BBB", "fill") if k.get("what") == "done"]
files = [k for k in ms.events("W7BBB", "file") if k.get("name") == "sitrep.b2s"]
chk("shared file arrives with Get file", done and files and files[0]["data"] == data,
    [k.get("what") for k in ms.events("W7BBB", "fill")][-2:])
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
