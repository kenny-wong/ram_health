"""The app's version, and a build id taken from the code itself.

- VERSION: semver, bumped by hand: x.0.0 for a major change, 1.x.0 for a feature, 1.0.x for a small fix.
- build: a short hash of the files, so two copies of the same version still tell apart.

The code has two parts that load differently:

- server: the Python in ramhealth/, loaded once at start-up, so a change needs a restart;
- page: the HTML, CSS and JavaScript in web/, read from disk on every request, so a change needs only a reload.

`view()` reports the server code the server runs with the page code on disk. `stale` is true when the server code
on disk changed since start-up, and the page compares `page.build` with the one it loaded to offer a reload.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

VERSION = "1.6.0"
ROOT = Path(__file__).resolve().parent.parent
SERVER, PAGE = "ramhealth", "web"
# per part: (the size and modification time of each file, its info)
_cache: dict[str, tuple[tuple, dict]] = {}


def _files(part: str) -> list[Path]:
    return sorted(p for p in (ROOT / part).rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")


def _part(part: str) -> dict:
    """{"build", "modified"} of one folder. Hashing runs only when a file's size or time changed."""
    files = _files(part)
    stamp = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    if part in _cache and _cache[part][0] == stamp:
        return _cache[part][1]
    h = hashlib.sha1()
    for p in files:
        h.update(p.relative_to(ROOT).as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    info = {"build": h.hexdigest()[:7], "modified": max((s[1] for s in stamp), default=0) / 1e9}
    _cache[part] = (stamp, info)
    return info


def _combine(server: dict, page: dict) -> str:
    return hashlib.sha1(f"{server['build']}\0{page['build']}".encode()).hexdigest()[:7]


def build_info() -> dict:
    """The code on disk: {"version", "build", "server": {…}, "page": {…}}."""
    server, page = _part(SERVER), _part(PAGE)
    return {"version": VERSION, "build": _combine(server, page), "server": server, "page": page}


RUNNING = {**build_info(), "started": time.time()}


def view() -> dict:
    """What is live (the server code it started with, the page code on disk), and whether the server code on
    disk has changed since it started, which needs a restart."""
    disk = build_info()
    return {"version": RUNNING["version"], "build": _combine(RUNNING["server"], disk["page"]),
            "started": RUNNING["started"], "server": RUNNING["server"], "page": disk["page"],
            "server_on_disk": disk["server"], "version_on_disk": _version_on_disk(),
            "stale": disk["server"]["build"] != RUNNING["server"]["build"]}


def _version_on_disk() -> str:
    """VERSION as written in this file now, which a newer checkout may have bumped."""
    try:
        for line in Path(__file__).read_text(encoding="utf-8").splitlines():
            if line.startswith("VERSION = "):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return VERSION
