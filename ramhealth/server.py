"""The HTTP server: the dashboard page and a JSON view of this computer's memory.

It binds to 127.0.0.1 only and answers only a Host of localhost, against DNS rebinding. Its two actions (measure
now, restart) need the header `X-RAMHEALTH: 1`, which another web page cannot send without a CORS preflight that
this server never approves.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import gpu, model, version

NAME = "RAM Health"
WEB = Path(__file__).resolve().parent.parent / "web"
DEFAULT_PORT = 7789
SPLIT_EVERY = 300            # macOS: seconds between vmmap rounds
SPLIT_MIN = 80 * 1024 ** 2   # only processes at least this big are measured
SPLIT_MAX = 45
TRENDS = 100                 # apps sent with a trend line


def state_dir() -> Path:
    if os.environ.get("RAMHEALTH_STATE"):
        return Path(os.environ["RAMHEALTH_STATE"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / NAME
    return Path.home() / ".local" / "state" / "ram-health"


def make_collector():
    if sys.platform == "win32":
        from . import windows
        return windows.Collector()
    if sys.platform == "darwin":
        from . import mac
        return mac.Collector()
    raise SystemExit(f"{NAME} runs on macOS and Windows, not on {sys.platform}.")


class Sampler:
    """Collects in the background, so a page request never waits on the system."""

    def __init__(self, collector):
        self.collector = collector
        self.lock = threading.Lock()
        self.sample: dict = {}
        self.error = ""
        self.updated = 0.0
        self.swapouts: deque[tuple[float, int]] = deque(maxlen=60)
        self.swapins: deque[tuple[float, int]] = deque(maxlen=60)
        self.history = model.History()
        self.paging: dict = {}
        self.alerts = model.PagingAlerts()
        # macOS: pid -> (in RAM, compressed or swapped) from vmmap
        self.split: dict[int, tuple[int, int]] = {}
        self.split_updated = 0.0
        self._split_wake = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="sampler").start()
        if self.collector.measures_split:
            threading.Thread(target=self._split_loop, daemon=True, name="sampler-split").start()

    def _loop(self) -> None:
        while True:
            try:
                sample = self.collector.sample()
                now = time.time()
                with self.lock:
                    self.sample, self.error, self.updated = sample, "", now
                    self.swapouts.append((now, sample["swapouts"]))
                    self.swapins.append((now, sample.get("swapins", 0)))
                    procs = model.apply_split(sample["procs"], self.split)
                apps = model.group_apps(procs)
                self.history.add(now, {"used": sample["used"], "needed": sample["demand"]["needed"],
                                       "compressed": sample["compressed"], "available": sample["available"],
                                       "swapouts": sample["swapouts"], "swapins": sample.get("swapins", 0),
                                       **gpu.history_point(sample.get("gpus") or [])},
                                 apps, self.collector.sort)
                self._watch_paging(now, sample, apps)
            except Exception as e:
                traceback.print_exc()
                with self.lock:
                    self.error = str(e)
            time.sleep(self.collector.sample_every)

    def _watch_paging(self, now: float, sample: dict, apps: list[dict]) -> None:
        """The paging state of this sample, and an alert when paging starts (shown by the desktop app)."""
        c = self.collector
        with self.lock:
            written = model.swapped_recently(list(self.swapouts))
            read = model.swapped_recently(list(self.swapins))
            points = list(self.history.points)
        p = model.paging(c.platform, written, read, sample["available"], c.ram, sample["pressure"], points,
                         c.exact_reads)
        title, body = model.alert_text(c.platform, p, apps, c.sort)
        with self.lock:
            self.paging = p
            self.alerts.update(now, p["state"], title, body)

    def paging_status(self) -> dict:
        """What the desktop app polls for: the state now, the last alert, which it shows once by id, and the main
        GPU's power and temperature for its tray icon."""
        with self.lock:
            p, alert = dict(self.paging), self.alerts.last
            gpus = self.sample.get("gpus") or []
        return {"ready": bool(p), "started": version.RUNNING["started"], "state": p.get("state"),
                "title": p.get("title"), "detail": p.get("detail"), "alert": alert, "gpu": gpu.tray(gpus)}

    def measure_split_now(self) -> None:
        self._split_wake.set()

    def _split_loop(self) -> None:
        """macOS: measure the in-RAM / compressed split of the larger processes with vmmap. It takes about 1.7 s
        per process whatever its size, so this runs every few minutes, four at a time, at low priority."""
        while not self.sample.get("procs"):
            time.sleep(1)
        while True:
            try:
                with self.lock:
                    procs = list(self.sample.get("procs", []))
                big = sorted((p for p in procs if p["mem"] >= SPLIT_MIN), key=lambda p: p["mem"], reverse=True)
                pids = [p["pid"] for p in big[:SPLIT_MAX]]
                with ThreadPoolExecutor(max_workers=4) as pool:
                    found = dict(zip(pids, pool.map(self.collector.split, pids)))
                with self.lock:
                    self.split = {pid: r for pid, r in found.items() if r and sum(r)}
                    self.split_updated = time.time()
            except Exception:
                traceback.print_exc()
            self._split_wake.wait(SPLIT_EVERY)
            self._split_wake.clear()


def view(sampler: Sampler) -> dict:
    """Everything the page shows."""
    c = sampler.collector
    with sampler.lock:
        s, error, updated = dict(sampler.sample), sampler.error, sampler.updated
        split, split_updated = dict(sampler.split), sampler.split_updated
        swapouts = list(sampler.swapouts)
        swapins = list(sampler.swapins)
        points = list(sampler.history.points)
        paging_now = dict(sampler.paging)
    base = {"name": NAME, "platform": c.platform, "os": c.os, "ram": c.ram, "columns": c.columns, "sort": c.sort,
            "version": version.view(), "error": error, "updated": updated,
            "desktop": bool(os.environ.get("RAMHEALTH_SUPERVISED"))}
    if not s:
        return {**base, "ready": False}
    apps = model.group_apps(model.apply_split(s["procs"], split))
    for a in sorted(apps, key=lambda a: a[c.sort], reverse=True)[:TRENDS]:
        a["trend"] = sampler.history.trend(a["name"])
    swapped = model.swapped_recently(swapouts)
    verdict, reason, leftover = model.verdict(c.platform, s["pressure"], swapped, s["swap"]["used"],
                                              s["swap"]["total"])
    bars = model.paging_bars(points)
    paging = {**(paging_now or model.paging(c.platform, swapped, model.swapped_recently(swapins), s["available"],
                                            c.ram, s["pressure"], points, c.exact_reads)),
              "exact_reads": c.exact_reads, "bars": bars, "summary": model.paging_summary(bars)}
    return {
        **base,
        "ready": True,
        "segments": s["segments"],
        "used": s["used"],
        "available": s["available"],
        "compressed": s["compressed"],
        "demand": s["demand"],
        "swap": s["swap"],
        "tiles": model.tiles(c.platform, {**s, "ram": c.ram}),
        "pressure": s["pressure"],
        "verdict": verdict, "reason": reason, "swap_leftover": leftover, "swapped_recently": swapped,
        "paging": paging,
        "gpus": s.get("gpus") or [],
        "apps": apps,
        "total": model.sum_apps(f"All {len(s['procs'])} processes", apps),
        "split": {"updated": split_updated, "every": SPLIT_EVERY} if c.measures_split else None,
        "history": points,
        "history_every": sampler.history.every,
    }


SAMPLER: Sampler | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "ramhealth"

    def log_message(self, fmt, *args):  # quiet: the page polls every few seconds
        if os.environ.get("RAMHEALTH_DEBUG"):
            super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, default=str).encode(), "application/json")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("localhost", "127.0.0.1", "[::1]")

    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "Bad host"}, 403)
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/state":
                return self._json(view(SAMPLER))
            if path == "/api/version":
                return self._json(version.view())
            if path == "/api/paging":
                return self._json(SAMPLER.paging_status())
            return self._json({"error": "Not found"}, 404)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def _static(self, rel: str) -> None:
        path = (WEB / rel).resolve()
        if WEB not in path.parents or not path.is_file():
            return self._json({"error": "Not found"}, 404)
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                 ".webmanifest": "application/manifest+json"}.get(path.suffix, "application/octet-stream")
        self._send(200, path.read_bytes(), ctype)

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-RAMHEALTH") != "1":
            return self._json({"error": "Forbidden"}, 403)
        path = urlparse(self.path).path
        if path == "/api/measure":
            if not SAMPLER.collector.measures_split:
                return self._json({"error": "Nothing to measure on this system"}, 400)
            SAMPLER.measure_split_now()
            return self._json({"ok": True})
        if path == "/api/restart":
            threading.Thread(target=restart, name="restart", daemon=True).start()
            return self._json({"ok": True})
        return self._json({"error": "Not found"}, 404)


def restart() -> None:
    """Start the server again with the code on disk. Under the desktop app it exits with 3 and the app starts it
    again. Otherwise, on macOS the process replaces itself (same pid, so launchd still finds it); on Windows a new
    process starts and this one ends, and the new one waits for the port."""
    time.sleep(0.5)  # let the answer reach the page first
    print("Restarting to load the code on disk", flush=True)
    if os.environ.get("RAMHEALTH_SUPERVISED"):
        os._exit(3)   # the desktop app watches for 3 and starts the server again
    cmd = [sys.executable, *(["-B"] if sys.dont_write_bytecode else []), "-m", "ramhealth.server"]
    try:
        if sys.platform == "win32":
            subprocess.Popen(cmd, cwd=version.ROOT, close_fds=True,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            os._exit(0)
        os.chdir(version.ROOT)
        os.execv(sys.executable, cmd)
    except OSError as e:
        print(f"The restart failed, the server goes on with the old code: {e}", flush=True)


class IPv6Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def bind_ipv6(port: int) -> ThreadingHTTPServer | None:
    """The same server on ::1, so a client that tries IPv6 first for "localhost" (PowerShell does, and waits for a
    time-out) gets an answer at once. None when this machine has no IPv6 loopback."""
    try:
        return IPv6Server(("::1", port), Handler)
    except OSError:
        return None


def bind(port: int, tries: int = 40) -> ThreadingHTTPServer:
    """Listen on the port, waiting up to ~10 s for a server that is restarting to let it go."""
    for i in range(tries):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), Handler)
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(0.25)
    raise OSError("unreachable")


def main() -> None:
    global SAMPLER
    state = state_dir()
    state.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:   # pythonw (Windows, no console): log to a file
        log = open(state / "server.log", "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stderr = log
    port = int(os.environ.get("RAMHEALTH_PORT", DEFAULT_PORT))
    httpd = bind(port)
    httpd.daemon_threads = True
    httpd6 = bind_ipv6(port)
    # The sampler comes before any listener answers: setting up the Windows counters takes seconds, and a request
    # in that time found no sampler and failed. Connections made meanwhile wait in the sockets' queues.
    SAMPLER = Sampler(make_collector())
    SAMPLER.start()
    if httpd6:
        httpd6.daemon_threads = True
        threading.Thread(target=httpd6.serve_forever, daemon=True, name="http-ipv6").start()
    v = version.RUNNING
    print(f"{NAME} {v['version']} (build {v['build']}) on http://localhost:{port}  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
