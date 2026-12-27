# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""2.0.8: updates. Finding the newest version, refusing damaged or broken ones, putting everything back when
something goes wrong. No internet: the web part is replaced."""
import sys, os, io, json, hashlib, tempfile, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import updater as U

ok = True
def chk(name, c, info=""):
    global ok; ok &= bool(c); print(("OK   " if c else "FAIL ") + name + (("   " + str(info)) if info else ""))

def fails(fn, *a):
    try:
        fn(*a)
    except Exception as e:
        return str(e) or type(e).__name__
    return ""

def mkzip(files, prefix="HFCourier/"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items():
            z.writestr(prefix + n, d)
    return b.getvalue()

def entry(name, data):
    return dict(name=name, size=len(data), sha=hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest(),
                download_url="https://example.invalid/" + name)

def tree(d):
    out = {}
    for r, _, fs in os.walk(d):
        for f in fs:
            p = os.path.join(r, f)
            out[os.path.relpath(p, d)] = open(p, "rb").read()
    return out

new = {"hfcourier.py": 'VERSION = "2.0.10-dev"\n', "helper.py": "X = 2\n", "start.sh": "#!/bin/sh\n", "README.md": "same\n"}
z10, z9 = mkzip(new), mkzip(dict(new, **{"hfcourier.py": 'VERSION = "2.0.9-dev"\n'}))
web = {"list": [entry("HFCourier-2.0.9-dev.zip", z9), entry("HFCourier-2.0.10-dev.zip", z10), entry("notes.txt", b"x")],
       "HFCourier-2.0.9-dev.zip": z9, "HFCourier-2.0.10-dev.zip": z10}
real_get = U._get
U._get = lambda url, limit, timeout: (json.dumps(web["list"]).encode() if url == U.LIST_URL else web[url.split("/")[-1]])
U.CHECK = "import sys; sys.path.insert(0, sys.argv[1]); import hfcourier"

n = U.latest()
chk("newest is found by number (2.0.10 is newer than 2.0.9)", n["version"] == "2.0.10-dev", n["version"])
chk("good download accepted", U.download(n) == z10)
web["HFCourier-2.0.10-dev.zip"] = z10[:-1] + b"?"
chk("damaged download refused", "damaged" in fails(U.download, n))
web["HFCourier-2.0.10-dev.zip"] = z10
chk("only secure addresses", "secure" in fails(real_get, "http://example.invalid/x", 10, 1))

with tempfile.TemporaryDirectory() as d:
    here, keep = os.path.join(d, "prog"), os.path.join(d, "keep")
    os.makedirs(os.path.join(here, "received")); os.makedirs(os.path.join(here, ".venv"))
    for f, t in {"hfcourier.py": 'VERSION = "2.0.8-dev"\n', "helper.py": "X = 1\n", "README.md": "same\n", "roster.csv": "private",
                 "received/a.txt": "mine", ".venv/x": "v", ".python.txt": "py -3.11"}.items():
        open(os.path.join(here, f), "w").write(t)
    before = tree(here)
    for name, data in (("no hfcourier.py", mkzip({"other.py": ""})),
                       ("program that doesn't start", mkzip(dict(new, **{"hfcourier.py": 'VERSION = "2.0.10-dev"\nimport no_such_thing_x\n'}))),
                       ("path outside the folder", mkzip(dict(new, **{"../evil.py": "x"}))),
                       ("not a zip", b"hello")):
        why = fails(U.prepare, data, here)
        chk("refused: %s" % name, why and tree(here) == before, why)
    r = U.prepare(z10, here)
    chk("checking changes nothing", tree(here) == before)
    # the disk fails half way: everything back as it was
    put, cnt = U._put, [0]
    def bad(path, data, mode):
        cnt[0] += 1
        if cnt[0] == 2:
            raise OSError("disk full")
        put(path, data, mode)
    U._put = bad
    why = fails(U.install, r, here, keep, "2.0.8-dev")
    U._put = put
    chk("error half way: old version put back", "disk full" in why and tree(here) == before, why)
    r = U.prepare(z10, here)
    m0 = os.path.getmtime(os.path.join(here, "README.md"))
    kept = U.install(r, here, keep, "2.0.8-dev")
    now = tree(here)
    chk("installed", b"2.0.10" in now["hfcourier.py"] and now["helper.py"] == b"X = 2\n" and "start.sh" in now)
    chk("your own files untouched", all(now[k] == before[k] for k in ("roster.csv", os.path.join("received", "a.txt"),
                                                                     os.path.join(".venv", "x"), ".python.txt")))
    if os.name == "posix":
        chk("scripts can be started", os.access(os.path.join(here, "start.sh"), os.X_OK))
    chk("temporary files cleaned up", not os.path.exists(r["tmp"]) and not any(k.endswith(".new") for k in now))
    names = zipfile.ZipFile(kept).namelist()
    chk("old version kept, without private files", "HFCourier/hfcourier.py" in names and
        not any(x in n_ for n_ in names for x in ("roster", "received", ".venv", "python.txt")), names)
    chk("and it can go back", U.zip_version(kept) == "2.0.8-dev")
    U.install(U.prepare(open(kept, "rb").read(), here), here, keep, "2.0.10-dev")
    chk("went back", b"2.0.8" in tree(here)["hfcourier.py"])

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
