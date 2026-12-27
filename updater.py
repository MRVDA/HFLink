# HF Courier - Copyright (C) 2026 MRVDA and contributors (github.com/MRVDA/HFCourier)
#
# This program is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU General Public License (LICENSE file) for details.
"""
2.0.8: finds, checks and installs HF Courier updates. No window and no radio here: hfcourier.py asks the
operator first and calls these, in this order:

    latest()    newest zip in the project's downloads folder on GitHub: {version, url, size, sha}
    download()  the zip's bytes, checked against the size and fingerprint GitHub gives for it
    prepare()   unpack to a temporary folder and prove that the new version loads on this computer
    install()   keep a zip of the version you have, then swap the files; on any error, put it all back

Nothing about the station is sent: only a web request for the list and one for the zip.
"""
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

LIST_URL = "https://api.github.com/repos/MRVDA/HFLink/contents/downloads"
MAX_ZIP = 30 * 1024 * 1024
KEEP = 3                      # how many older versions stay in previous_versions
CHECK = ("import sys; sys.path.insert(0, sys.argv[1]); import hfcourier, sounddevice, reedsolo, serial, "
         "customtkinter, scipy.signal, tkinter; print(hfcourier.VERSION)")
PROGRAM_EXT = (".py", ".sh", ".command", ".bat", ".ps1", ".md", ".ico", ".png")
PROGRAM_NAMES = ("LICENSE", "CHANGELOG.txt", "requirements.txt")


def key(v):
    return [int(x) for x in re.findall(r"\d+", str(v))]


def _contexts():
    yield ssl.create_default_context()
    try:                                  # Python from python.org on a Mac has no certificates of its own
        from pip._vendor import certifi
        yield ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass


def _get(url, limit, timeout):
    if not url.startswith("https://"):
        raise ValueError("not a secure address")
    err = None
    for ctx in _contexts():
        try:
            rq = urllib.request.Request(url, headers={"User-Agent": "HFCourier"})
            with urllib.request.urlopen(rq, timeout=timeout, context=ctx) as r:
                data = r.read(limit + 1)
            if len(data) > limit:
                raise ValueError("the download is too big")
            return data
        except urllib.error.URLError as e:
            err = e
            if not isinstance(getattr(e, "reason", None), ssl.SSLError):
                break
    raise err


def latest():
    best = None
    for f in json.loads(_get(LIST_URL, 1024 * 1024, 8).decode("utf-8")):
        m = re.fullmatch(r"HFCourier-(\d+(?:\.\d+)+(?:-\w+)?)\.zip", f.get("name", ""))
        if m and f.get("download_url") and (best is None or key(m.group(1)) > key(best["version"])):
            best = dict(version=m.group(1), url=f["download_url"], size=int(f["size"]), sha=f["sha"])
    if best is None:
        raise ValueError("no HF Courier zip on GitHub")
    return best


def download(new):
    data = _get(new["url"], MAX_ZIP, 30)
    sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()        # how git names a file's contents
    if len(data) != new["size"] or sha != new["sha"]:
        raise ValueError("the download arrived damaged")
    return data


def _version(z):
    main = [n for n in z.namelist() if n.split("/")[-1] == "hfcourier.py"]
    if not main:
        raise ValueError("this zip doesn't contain hfcourier.py")
    m = re.search(r'^VERSION = "([^"]+)"', z.read(main[0]).decode("utf-8", "replace"), re.M)
    if not m:
        raise ValueError("this zip doesn't say which version it is")
    return m.group(1), main[0][:-len("hfcourier.py")]


def zip_version(path):
    with zipfile.ZipFile(path) as z:
        return _version(z)[0]


def _run(args, timeout):
    kw = dict(creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) if sys.platform.startswith("win") else {}
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout, **kw)


def _loads(folder):
    """'' if the new version loads here, else the last line of what went wrong."""
    r = _run([sys.executable, "-c", CHECK, folder], 180)
    if r.returncode == 0:
        return ""
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    return out[-1] if out else "Python stopped with code %s" % r.returncode


def prepare(data, here):
    """Unpack and check. Changes nothing in the program folder."""
    if not os.access(here, os.W_OK):
        raise OSError("HF Courier can't write to its own folder (%s)" % here)
    tmp = tempfile.mkdtemp(prefix="hfcourier-update-")
    try:
        zp = os.path.join(tmp, "new.zip")
        with open(zp, "wb") as f:
            f.write(data)
        new = os.path.join(tmp, "new")
        os.makedirs(new)
        files = []
        with zipfile.ZipFile(zp) as z:
            if z.testzip():
                raise ValueError("the zip is damaged")
            version, prefix = _version(z)
            for n in z.namelist():
                rel = n[len(prefix):] if n.startswith(prefix) else ""
                if not rel or rel.endswith("/"):
                    continue
                parts = rel.split("/")
                if "\\" in rel or ":" in rel or rel.startswith("/") or ".." in parts:
                    raise ValueError("the zip contains an unsafe path")
                if parts[0] in (".venv", ".python.txt", ".git"):
                    continue
                dst = os.path.join(new, *parts)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as f:
                    f.write(z.read(n))
                files.append(rel)
        why = _loads(new)
        if why:                                   # it may need a package this computer doesn't have yet
            req = os.path.join(new, "requirements.txt")
            if os.path.exists(req):
                _run([sys.executable, "-m", "pip", "install", "-r", req], 900)
                why = _loads(new)
        if why:
            raise RuntimeError("the new version doesn't start on this computer (%s)" % why[:200])
        shutil.rmtree(os.path.join(new, "__pycache__"), ignore_errors=True)
        return dict(version=version, tmp=tmp, dir=new, files=files)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _put(path, data, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    t = path + ".new"
    with open(t, "wb") as f:
        f.write(data)
    if os.name == "posix":
        os.chmod(t, mode)
    os.replace(t, path)


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _mode(rel):
    return 0o755 if rel.endswith((".sh", ".command")) else 0o644


def backup(here, keep_dir, version, also=()):
    """Zip of the program files here (never settings, rosters, logs or received files)."""
    os.makedirs(keep_dir, exist_ok=True)
    names = {n for n in os.listdir(here) if os.path.isfile(os.path.join(here, n))
             and (n.endswith(PROGRAM_EXT) or n in PROGRAM_NAMES)}
    names |= {n for n in also if os.path.isfile(os.path.join(here, *n.split("/")))}
    p = os.path.join(keep_dir, "HFCourier-%s.zip" % version)
    with zipfile.ZipFile(p + ".new", "w", zipfile.ZIP_DEFLATED) as z:
        d = zipfile.ZipInfo("HFCourier/", time.localtime()[:6])
        d.create_system, d.external_attr = 3, (0o40755 << 16) | 0x10
        z.writestr(d, b"")
        for n in sorted(names):
            i = zipfile.ZipInfo("HFCourier/" + n, time.localtime()[:6])
            i.create_system, i.compress_type = 3, zipfile.ZIP_DEFLATED
            i.external_attr = (0o100000 | _mode(n)) << 16
            z.writestr(i, _read(os.path.join(here, *n.split("/"))))
    os.replace(p + ".new", p)
    old = sorted((f for f in os.listdir(keep_dir) if re.fullmatch(r"HFCourier-[\w.\-]+\.zip", f)),
                 key=lambda f: os.path.getmtime(os.path.join(keep_dir, f)), reverse=True)
    for f in old[KEEP:]:
        os.remove(os.path.join(keep_dir, f))
    return p


def install(ready, here, keep_dir, version):
    """Swap the files. Files that are the same are left alone. Returns where the old version is kept."""
    kept = backup(here, keep_dir, version, ready["files"])
    done = []
    try:
        for rel in ready["files"]:
            dst = os.path.join(here, *rel.split("/"))
            data, was = _read(os.path.join(ready["dir"], *rel.split("/"))), _read(dst)
            if data == was:
                continue
            done.append((rel, dst, was))
            _put(dst, data, _mode(rel))
    except Exception:
        for rel, dst, was in done:                # back to exactly what was there
            try:
                if was is None:
                    if os.path.exists(dst):
                        os.remove(dst)
                else:
                    _put(dst, was, _mode(rel))
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(ready["tmp"], ignore_errors=True)
    return kept
