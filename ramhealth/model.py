"""What the page shows, worked out from a collector's sample. No platform calls here, so it can be tested anywhere.

A sample (from mac.py or windows.py) holds, in bytes:

- procs: [{pid, name, app, mem, in_ram, out}]: mem is the process's whole memory (macOS footprint, Windows private
  commit); in_ram is the part in physical RAM; out is the rest (compressed, swapped or paged out). in_ram and out
  are None when not measured (macOS measures them with vmmap every few minutes).
- segments: where the physical RAM is now, adding up to the RAM.
- swapouts: bytes written to swap or the page file since boot, a counter.
- swapins: bytes read back from disk since boot, a counter (macOS: swap only; Windows: page file and files
  mapped into memory, such as programs being loaded).
- pressure: {"level": normal | warning | critical | unknown, "why": kernel | available | commit, "detail"}.
"""
from __future__ import annotations

from collections import deque

GiB = 1024 ** 3
MiB = 1024 ** 2
SWAP_WINDOW = 60                 # seconds over which the swap-out rate is measured
SWAPPING = 64 * MiB              # written to swap within SWAP_WINDOW: above this the machine is swapping now
LEFTOVER_SWAP = GiB              # swap in use worth a note even when the machine is not swapping
PROCS_PER_APP = 40               # processes listed under an app when it is opened
SUM_KEYS = ("mem", "processes", "in_ram", "out", "unmeasured", "estimated")


def group_apps(procs: list[dict]) -> list[dict]:
    """Processes grouped by app, largest first. Each app has mem, in_ram, out, unmeasured (mem of processes with
    no in_ram/out figure), estimated, its process count and its largest processes."""
    apps: dict[str, dict] = {}
    for p in procs:
        name = p.get("app") or p.get("name") or "unknown"
        a = apps.setdefault(name, {"name": name, "mem": 0, "processes": 0, "in_ram": 0, "out": 0,
                                   "unmeasured": 0, "procs": []})
        a["mem"] += p["mem"]
        a["processes"] += 1
        a["procs"].append(p)
        if p.get("in_ram") is None or p.get("out") is None:
            a["unmeasured"] += p["mem"]
        else:
            a["in_ram"] += p["in_ram"]
            a["out"] += p["out"]
    # An unmeasured process of an app that has measured ones gets that app's measured share: an estimate, kept
    # apart in "estimated" so the page can say so. An app with nothing measured stays unmeasured.
    for a in apps.values():
        a["estimated"] = 0
        measured = a["in_ram"] + a["out"]
        if measured and a["unmeasured"]:
            extra = int(a["unmeasured"] * a["out"] / measured)
            a["out"] += extra
            a["in_ram"] += a["unmeasured"] - extra
            a["estimated"], a["unmeasured"] = a["unmeasured"], 0
        a["procs"] = [{"pid": p["pid"], "name": p.get("name") or "", "path": p.get("path") or "", "mem": p["mem"],
                       "in_ram": p.get("in_ram"), "out": p.get("out")}
                      for p in sorted(a["procs"], key=lambda p: p["mem"], reverse=True)[:PROCS_PER_APP]]
    return sorted(apps.values(), key=lambda a: a["mem"], reverse=True)


def sum_apps(name: str, apps: list[dict]) -> dict:
    return {"name": name, **{k: sum(a[k] for a in apps) for k in SUM_KEYS}}


def apply_split(procs: list[dict], split: dict[int, tuple[int, int]]) -> list[dict]:
    """macOS: each process's last measured (in RAM, out) share applied to its current footprint."""
    out = []
    for p in procs:
        s = split.get(p["pid"])
        if s and sum(s):
            gone = int(p["mem"] * s[1] / (s[0] + s[1]))
            p = {**p, "in_ram": p["mem"] - gone, "out": gone}
        out.append(p)
    return out


def swapped_recently(samples: list[tuple[float, int]], window: float = SWAP_WINDOW) -> int | None:
    """Bytes written to swap over about the last `window` seconds, from (time, counter) samples; None until two
    samples are in."""
    if len(samples) < 2:
        return None
    newest_t, newest = samples[-1]
    # the oldest earlier sample inside the window; the one before when samples are further apart than the window
    inside = [v for t, v in samples[:-1] if t >= newest_t - window]
    oldest = inside[0] if inside else samples[-2][1]
    return max(0, newest - oldest)


WORDS = {
    "mac": {"machine": "The Mac", "object": "the Mac", "swap": "swap", "swapping": "swapping"},
    "windows": {"machine": "This PC", "object": "this PC", "swap": "the page file", "swapping": "paging to disk"},
}


def verdict(platform: str, pressure: dict, swapped_out: int | None, swap_used: int,
            swap_total: int) -> tuple[str, str, int]:
    """(verdict, reason, swap left over) from what the system is doing now: its pressure level and the bytes
    written to swap over the last minute. Swap in use is no sign on its own: a page stays in swap until its
    program touches it again, so swap stays full long after the memory came back. Such swap is returned as left
    over, for a note, when all is well."""
    w = WORDS.get(platform, WORDS["mac"])
    level, why = pressure.get("level"), pressure.get("why")
    swapping = (swapped_out or 0) > SWAPPING
    swap_ratio = swap_used / swap_total if swap_total else 0
    result, reason = "ok", "Memory is fine."
    if level == "critical" or (swapping and swap_ratio > 0.9):
        result = "critical"
        if why == "commit":
            reason = (f"{w['machine']} has used almost all the memory it can hand out "
                      f"({pressure.get('detail', '')}). Programs may fail or crash: close the largest apps.")
        else:
            reason = f"{w['machine']} is out of memory and {w['swapping']}. Close the largest apps."
    elif level == "warning" or swapping:
        result = "warning"
        if level == "warning" and why == "commit":
            reason = (f"Most of the memory {w['object']} can hand out is taken "
                      f"({pressure.get('detail', '')}).")
            reason += (f" It is {w['swapping']} now, so things will be slow." if swapping else "") +                 " Close apps you don't need."
        elif swapping or why == "kernel":
            reason = f"{w['machine']} is {w['swapping']} now. Things will be slow."
        else:
            reason = f"Little memory is left ({pressure.get('detail', '')}). Close apps you don't need."
    leftover = swap_used if result == "ok" and swap_used >= LEFTOVER_SWAP else 0
    return result, reason, leftover


# ---------------------------------------------------------------- paging: now, soon, and the last hour

PAGING_AT = 0.10       # Windows starts writing memory to the page file when available RAM falls under about this share
CLOSE_AT = 0.15        # available RAM under this share: close to paging
SOON = 10 * 60         # paging expected within this many seconds at the present pace: "soon"
TREND_WINDOW = 5 * 60  # seconds of history the pace of available RAM is measured over
READING = 32 * MiB     # read back from disk within SWAP_WINDOW: above this, apps are waiting on the disk
PAGED_POINT = 8 * MiB  # written in one history point (10 s): that point counts as paging


def time_to_paging(points: list[dict], at: int, window: float = TREND_WINDOW) -> float | None:
    """Seconds until available RAM falls to `at` bytes, at the pace it fell over the last `window` seconds of
    history points ({t, available}); 0 when it is already there, None when it isn't falling."""
    if not points:
        return None
    if points[-1]["available"] <= at:
        return 0
    recent = [p for p in points if p["t"] >= points[-1]["t"] - window]
    if len(recent) < 3 or recent[-1]["t"] - recent[0]["t"] < 30:
        return None
    n = len(recent)
    mt = sum(p["t"] for p in recent) / n
    ma = sum(p["available"] for p in recent) / n
    var = sum((p["t"] - mt) ** 2 for p in recent)
    slope = sum((p["t"] - mt) * (p["available"] - ma) for p in recent) / var if var else 0
    if slope >= -MiB / 60:          # falling by less than 1 MB a minute is not falling
        return None
    return (recent[-1]["available"] - at) / -slope


def paging_bars(points: list[dict]) -> list[dict]:
    """[{t, out, in}]: bytes written to and read back from disk between one history point and the next, from the
    points' running counters (swapouts, swapins). A counter that went back (restart) gives 0."""
    bars = []
    for prev, p in zip(points, points[1:]):
        bars.append({"t": p["t"],
                     "out": max(0, p.get("swapouts", 0) - prev.get("swapouts", 0)),
                     "in": max(0, p.get("swapins", 0) - prev.get("swapins", 0))})
    return bars


def paging_summary(bars: list[dict]) -> dict:
    """How often it paged over the bars: the minutes with paging out in them and the time of the last bar."""
    paged = [b["t"] for b in bars if b["out"] >= PAGED_POINT]
    return {"minutes": len({int(t // 60) for t in paged}), "last": paged[-1] if paged else None,
            "out": sum(b["out"] for b in bars), "in": sum(b["in"] for b in bars)}


def paging(platform: str, written: int | None, read: int | None, available: int, ram: int, pressure: dict,
           points: list[dict], exact_reads: bool) -> dict:
    """What the page says about paging (swapping): whether memory is going to disk now, whether it soon will,
    and how much room is left. `written` / `read`: bytes written to / read back from disk over the last minute.
    `exact_reads`: the read figure counts swap only (macOS); on Windows it also counts programs and files being
    loaded from disk, so a read alone counts as paging only when RAM is short."""
    w = WORDS.get(platform, WORDS["mac"])
    win = platform == "windows"
    written, read = written or 0, read or 0
    at = int(PAGING_AT * ram)
    if win:
        short = available < at
        close = available < CLOSE_AT * ram
    else:
        short = pressure.get("level") in ("warning", "critical")
        close = short
    eta = time_to_paging(points, at) if win else None
    out = {"written": written, "read": read, "available": available, "at": at if win else None,
           "headroom": max(0, available - at) if win else None, "eta": eta}

    if written > SWAPPING:
        state, title = "now", "Paging out now"
        detail = (f"{size(written)} of memory was written to {w['swap']} in the last minute, because the RAM is "
                  "full. Apps whose memory went there are slow the next time they use it.")
    elif read > READING and (exact_reads or short):
        state, title = "reading", f"Reading memory back from {w['swap']}"
        detail = (f"{size(read)} was read back from disk in the last minute: apps are waiting on the disk for "
                  "memory that was paged out earlier.")
    elif short:
        state, title = "soon", "Paging is about to start"
        detail = (f"Only {size(available)} of RAM is available. Windows starts writing memory to the page file "
                  f"under about {size(at)}." if win else
                  "macOS reports memory pressure: it is compressing memory and will swap if that isn't enough.")
    elif eta is not None and eta < SOON:
        state, title = "soon", "Paging may start soon"
        detail = (f"Available RAM is falling. At its pace over the last minutes it reaches {size(at)} in about "
                  f"{max(1, round(eta / 60))} min, and then Windows starts paging. Close apps you don't need.")
    elif close:
        state, title = "soon", "Close to paging"
        detail = (f"{size(available - at)} of RAM is left before Windows starts writing memory to the page file "
                  f"(under about {size(at)} available).")
    else:
        state, title = "calm", "Not paging"
        detail = (f"{size(available - at)} of RAM to spare before Windows starts writing memory to the page file "
                  f"(it does under about {size(at)} available)." if win else
                  "macOS has room. It compresses memory first and swaps only when that isn't enough.")
    return {**out, "state": state, "title": title, "detail": detail}


def size(b: int | None) -> str:
    """Bytes as the page writes them: "23.5 GB", "8.21 GB", "640 MB"."""
    b = b or 0
    if b <= 0:
        return "0 MB"
    if b >= GiB:
        text = f"{b / GiB:.{1 if b >= 10 * GiB else 2}f}"
        return (text.rstrip("0").rstrip(".") if "." in text else text) + " GB"
    return f"{round(b / MiB)} MB"


def tiles(platform: str, s: dict) -> list[dict]:
    """The figure tiles under the RAM bars: {key, label, bytes, hint, tip}. `s` is a sample with "ram" added.
    The tip explains the figure in plain words, with this machine's own numbers in it."""
    ram, swap = s["ram"], s["swap"]
    win = platform == "windows"
    out = [
        {"key": "used", "label": "In use", "bytes": s["used"],
         "hint": f"{round(100 * s['used'] / ram)}% of the RAM" if ram else ""},
        {"key": "available", "label": "Available", "bytes": s["available"],
         "hint": "standby cache + free" if win else "file cache + free"},
        {"key": "swap", "label": "Page file used" if win else "Swap used", "bytes": swap["used"],
         "hint": f"of {size(swap['total'])}" if swap["total"] else ""},
        *s["stats"],
    ]
    for t in out:
        t["tip"] = tip(platform, t, s)
    return out


def tip(platform: str, t: dict, s: dict) -> str:
    key, d, swap = t.get("key"), s.get("demand", {}), s["swap"]
    if platform == "windows":
        limit, ram = d.get("limit") or 0, s["ram"]
        pagefile = max(0, limit - ram)
        tips = {
            "used": "RAM holding data right now: apps, compressed memory, Windows itself and memory shared "
                    "between programs. Task Manager calls this In use.",
            "available": "RAM a program can have at once: free RAM plus the standby cache, which Windows empties "
                         "the moment memory is wanted. When it gets low (under about a tenth of the RAM), Windows "
                         "starts writing memory to the page file and things slow down.",
            "swap": f"The page file (pagefile.sys) is disk space Windows uses as extra memory. {size(swap['total'])} "
                    f"is set aside on disk and {size(swap['used'])} holds data now, mostly memory of apps that "
                    "haven't touched it for a while. It stays there until the app needs it again, so a used page "
                    "file is no problem on its own: what is slow is reading memory back from it. Task Manager "
                    "doesn't show this figure; it counts the page file inside Committed.",
            "commit": f"Memory programs have asked Windows for and may use. Windows promises to back every byte "
                      f"with RAM or the page file, so the limit is RAM ({size(ram)}) + page file "
                      f"({size(pagefile)}) = {size(limit)}. Programs often ask for far more than they use, so "
                      "this can be well above the RAM. Asking costs nothing until the memory is used, so a high "
                      "figure doesn't slow the PC by itself; the risk is the limit: there, programs can't get "
                      "memory and fail or crash. An app whose Committed keeps growing while its In RAM stays "
                      "small is often leaking: restart it.",
            "standby": "Files Windows has read recently, kept in RAM in case they are needed again. It is handed "
                       "to programs as soon as they need memory, so it counts as available. Task Manager shows it "
                       "(with modified pages) as Cached.",
            "pools": f"Memory used by Windows itself and its drivers, not by any app, so it isn't in the apps "
                     f"table. Paged pool ({size(t.get('paged'))} in RAM): kernel data Windows may move to the page "
                     f"file, such as the registry and file-system records. Non-paged pool "
                     f"({size(t.get('nonpaged'))}): kernel memory that must always stay in RAM, because drivers "
                     "use it when the disk can't be read: network buffers, virtual machines (WSL, Hyper-V), "
                     "antivirus, VPN and graphics drivers. A total that keeps growing over days usually means a "
                     "driver is leaking.",
        }
    else:
        tips = {
            "used": "RAM holding programs' memory, compressed memory and the kernel. File cache and free RAM are "
                    "left out.",
            "available": "File cache plus free RAM. macOS drops cached files as soon as a program wants the "
                         "memory, so all of it can be handed out.",
            "swap": f"Swap files on the startup disk that macOS uses as extra memory, {size(swap['total'])} now; "
                    f"macOS adds files as needed. {size(swap['used'])} holds data, mostly memory of apps that "
                    "haven't touched it for a while. It stays there until the app needs it again, so swap in use "
                    "is no problem on its own: what is slow is swapping right now.",
            "wired": "Memory the macOS kernel and drivers keep in RAM. It can't be compressed or swapped, and it "
                     "isn't in the apps table.",
            "compressed": f"Instead of writing memory to disk, macOS squeezes memory apps haven't used lately: "
                          f"{size(t.get('bytes'))} of RAM holds {size(d.get('compressed_original'))} of program "
                          "memory. Reading it back is quick, much quicker than swap.",
        }
    return tips.get(key, "")


PAGING_STATES = ("now", "reading")   # states in which memory is going to or coming back from disk
ALERT_QUIET = 10 * 60                 # a new alert only after this many seconds without paging


class PagingAlerts:
    """Turns the paging state of each sample into alerts: one when paging starts, none while it goes on or
    stops and starts again within ALERT_QUIET seconds. The desktop app shows each new alert once, by id."""

    def __init__(self, quiet: float = ALERT_QUIET):
        self.quiet = quiet
        self.last_paging: float | None = None   # when the last sample in a paging state was taken
        self.last: dict | None = None
        self.count = 0

    def update(self, t: float, state: str, title: str, body: str) -> dict | None:
        if state not in PAGING_STATES:
            return None
        started = self.last_paging is None or t - self.last_paging >= self.quiet
        self.last_paging = t
        if not started:
            return None
        self.count += 1
        self.last = {"id": self.count, "t": round(t), "state": state, "title": title, "body": body}
        return self.last


def alert_text(platform: str, p: dict, apps: list[dict], key: str) -> tuple[str, str]:
    """(title, body) of the notification when paging starts: what happens and the largest apps to close."""
    w = WORDS.get(platform, WORDS["mac"])
    doing = "Paging" if platform == "windows" else "Swapping"
    title = f"{doing} to disk started" if p["state"] == "now" else f"Reading memory back from {w['swap']}"
    if p["state"] == "now":
        body = f"{size(p['written'])} written to {w['swap']} in the last minute: the RAM is full."
    else:
        body = f"{size(p['read'])} read back from disk in the last minute: apps are waiting on the disk."
    big = sorted(apps, key=lambda a: a.get(key) or 0, reverse=True)[:3]
    if big:
        body += " Largest: " + ", ".join(f"{a['name']} {size(a.get(key))}" for a in big) + "."
    return title, body


class History:
    """The last hour, one point every `every` seconds: totals for the chart, and each app's memory for its
    trend line."""

    def __init__(self, every: float = 10, keep: int = 360):
        self.every = every
        self.points: deque[dict] = deque(maxlen=keep)
        self.apps: deque[dict[str, int]] = deque(maxlen=keep)

    def add(self, t: float, totals: dict, apps: list[dict], key: str) -> bool:
        """Add a point unless the last one is younger than `every`. `key`: the app figure to keep."""
        if self.points and t - self.points[-1]["t"] < self.every:
            return False
        self.points.append({"t": round(t), **totals})
        self.apps.append({a["name"]: a[key] for a in apps if a[key] >= 10 * MiB})
        return True

    def trend(self, name: str, n: int = 60) -> list[int]:
        """`name`'s figure over the kept points, cut down to at most `n` (each the most in its stretch)."""
        values = [p.get(name, 0) for p in self.apps]
        if len(values) <= n:
            return values
        step = len(values) / n
        return [max(values[int(i * step):max(int(i * step) + 1, int((i + 1) * step))]) for i in range(n)]

