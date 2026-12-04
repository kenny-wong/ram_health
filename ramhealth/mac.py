"""macOS memory: system totals from vm_stat, sysctl and top, per-process footprints from top, and each
process's in-RAM / compressed-or-swapped split from vmmap.

Facts this relies on (checked on macOS 26):
- `ps` RSS undercounts some processes badly (a virtual machine by about 5x). `top`'s MEM column is the physical
  footprint that Activity Monitor shows, so per-process figures come from `top`.
- `vmmap --summary` prints DIRTY and SWAPPED totals that add up to the footprint. It takes about 1.7 s per
  process whatever its size and cannot read root processes.
"""
from __future__ import annotations

import re

from . import gpu
from .util import parse_size, run

PLATFORM = "mac"
VZ_PROCESS = "com.apple.Virtualization.VirtualMachine"
SAMPLE_EVERY = 6        # `top -l 1` over every process takes a second or two
COLUMNS = {"mem": "Footprint", "in_ram": "In RAM", "out": "Compressed or swapped"}
SORT = "mem"


def _sysctl(name: str) -> str:
    return run(["sysctl", "-n", name], timeout=5).out.strip()


def parse_top(text: str) -> list[dict]:
    """[{pid, mem}] from `top -l 1 -stats pid,mem`."""
    procs = []
    for line in text.splitlines():
        m = re.fullmatch(r"\s*(\d+)\s+([\d.]+[KMGT]?)[+-]?\s*", line)
        if m:
            procs.append({"pid": int(m.group(1)), "mem": parse_size(m.group(2))})
    return procs


def parse_physmem(text: str) -> dict:
    """`PhysMem: 31G used (3068M wired, 16G compressor), 88M unused.` from top."""
    m = re.search(r"PhysMem:\s*(\S+) used \((\S+) wired(?:, (\S+) compressor)?\),\s*(\S+) unused", text)
    used, wired, compressor, unused = (parse_size(g) if g else 0 for g in m.groups()) if m else (0, 0, 0, 0)
    return {"used": used, "wired": wired, "compressor": compressor, "unused": unused}


def parse_swap(text: str) -> tuple[int, int]:
    """(used, total) from `sysctl vm.swapusage`: total = 10240.00M  used = 9439.88M  free = 800.12M."""
    sw = dict(re.findall(r"(\w+) = ([\d.]+\w)", text))
    return parse_size(sw.get("used")), parse_size(sw.get("total"))


def parse_vm_stat(out: str) -> dict:
    """Exact system-wide figures from vm_stat, in bytes. Covers every process, root ones too."""
    m = re.search(r"page size of (\d+)", out)
    page = int(m.group(1)) if m else 16384

    def pages(label: str) -> int:
        found = re.search(rf"^{re.escape(label)}:\s+(\d+)", out, re.M)
        return int(found.group(1)) * page if found else 0

    return {
        "anonymous": pages("Anonymous pages"),                       # program memory in RAM, uncompressed
        "compressed_original": pages("Pages stored in compressor"),  # compressed or swapped, original size
        "compressor_ram": pages("Pages occupied by compressor"),     # RAM the compressed data takes
        "wired": pages("Pages wired down"),                           # macOS kernel, never moved out
        "file_cache": pages("File-backed pages"),                     # copies of files, dropped when needed
        "free": pages("Pages free") + pages("Pages speculative"),
        "swapouts": pages("Swapouts"),                                # written to swap since boot, a counter
        "swapins": pages("Swapins"),                                  # read back from swap since boot
    }


def app_name(path: str, cmdline: str) -> str:
    """The name a person knows the process by: the outermost .app bundle, else a named Java tool, else the
    program name."""
    if VZ_PROCESS in path:
        return "Virtual machines"
    m = re.search(r"/([^/]+)\.app/", path)
    if m:
        return m.group(1)
    if path.endswith("/java") or path == "java":
        if "GradleDaemon" in cmdline or "gradle-launcher" in cmdline:
            return "Gradle daemon"
        if "KotlinCompileDaemon" in cmdline:
            return "Kotlin daemon"
        if "idea" in cmdline.lower():
            return "IntelliJ IDEA (Java)"
        return "Java"
    return path.rsplit("/", 1)[-1] or "unknown"


def _commands() -> dict[int, tuple[str, str]]:
    """pid -> (executable path, full command line)."""
    comm = run(["ps", "-axo", "pid=,comm="], timeout=10).out
    args = run(["ps", "-axo", "pid=,args="], timeout=10).out
    paths = {int(p): c for p, c in (line.strip().split(" ", 1) for line in comm.splitlines() if " " in line.strip())}
    cmds = {int(p): a for p, a in (line.strip().split(" ", 1) for line in args.splitlines() if " " in line.strip())}
    return {pid: (paths.get(pid, ""), cmds.get(pid, "")) for pid in paths}


def pressure_level(sysctl_level: str) -> dict:
    """The kernel's own memory pressure (1 normal, 2 warning, 4 critical)."""
    level = {"1": "normal", "2": "warning", "4": "critical"}.get(sysctl_level, "unknown")
    return {"level": level, "why": "kernel", "detail": f"memory pressure {level}"}


def segments(ram: int, vm: dict) -> list[dict]:
    """Where the physical RAM is. Memory vm_stat does not count (reserved at boot) goes with the kernel, so the
    segments add up to the RAM."""
    kernel = max(vm["wired"], ram - vm["anonymous"] - vm["compressor_ram"] - vm["file_cache"] - vm["free"])
    return [
        {"key": "apps", "label": "Apps in RAM", "short": "Apps", "bytes": vm["anonymous"]},
        {"key": "compressed", "label": "Compressed memory", "short": "Compressed", "bytes": vm["compressor_ram"]},
        {"key": "kernel", "label": "macOS kernel (wired)", "short": "Kernel", "bytes": kernel},
        {"key": "cache", "label": "File cache (freed on demand)", "short": "Cache", "bytes": vm["file_cache"]},
        {"key": "free", "label": "Free", "short": "Free", "bytes": vm["free"]},
    ]


def os_name() -> str:
    v = run(["sw_vers", "-productVersion"], timeout=5).out.strip()
    return f"macOS {v}" if v else "macOS"


class Collector:
    platform = PLATFORM
    columns = COLUMNS
    sort = SORT
    sample_every = SAMPLE_EVERY
    measures_split = True
    exact_reads = True       # vm_stat Swapins counts swap only

    def __init__(self):
        self.os = os_name()
        self.ram = int(_sysctl("hw.memsize") or 0)

    def sample(self) -> dict:
        top = run(["top", "-l", "1", "-o", "mem", "-stats", "pid,mem"], timeout=30).out
        procs = parse_top(top)
        phys = parse_physmem(top)
        vm = parse_vm_stat(run(["vm_stat"], timeout=10).out)
        swap_used, swap_total = parse_swap(_sysctl("vm.swapusage"))
        cmds = _commands()
        for p in procs:
            path, cmdline = cmds.get(p["pid"], ("", ""))
            p["name"] = path.rsplit("/", 1)[-1] or str(p["pid"])
            p["path"] = path if path.startswith("/") else ""
            p["app"] = app_name(path, cmdline)
            p["in_ram"] = p["out"] = None   # filled from vmmap by the server
        ram = self.ram
        try:
            gpus = gpu.parse_ioreg(run(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=10).out)
        except Exception:     # the GPU figures are extra: never lose the memory over them
            gpus = []
        # What all programs need: their memory in RAM, their compressed or swapped memory at its original size,
        # and the kernel's wired memory. File cache is left out: macOS drops it on demand.
        needed = vm["anonymous"] + vm["compressed_original"] + vm["wired"]
        return {
            "procs": procs,
            "gpus": gpus,
            "ram": ram,
            "segments": segments(ram, vm),
            "used": max(0, ram - vm["file_cache"] - vm["free"]),
            "available": vm["file_cache"] + vm["free"],
            "compressed": vm["compressor_ram"],
            "demand": {"needed": needed, "ram": ram, "limit": None, "in_ram": vm["anonymous"],
                       "wired": vm["wired"], "compressed_original": vm["compressed_original"],
                       "compressor_ram": vm["compressor_ram"], "file_cache": vm["file_cache"], "free": vm["free"]},
            "swap": {"used": swap_used, "total": swap_total},
            "swapouts": vm["swapouts"],
            "swapins": vm["swapins"],
            "pressure": pressure_level(_sysctl("kern.memorystatus_vm_pressure_level")),
            "stats": [
                {"key": "wired", "label": "Wired (kernel)", "bytes": phys["wired"] or vm["wired"]},
                {"key": "compressed", "label": "Compressed", "bytes": vm["compressor_ram"],
                 "hint": f"holding {vm['compressed_original'] // 1024 ** 2} MB of program memory"},
            ],
        }

    @staticmethod
    def split(pid: int) -> tuple[int, int] | None:
        """(in RAM, compressed or swapped) bytes of one process from `vmmap --summary`. None when vmmap cannot
        read it (root processes)."""
        done = run(["nice", "-n", "15", "vmmap", "--summary", str(pid)], timeout=40)
        return parse_vmmap(done.out)


def parse_vmmap(out: str) -> tuple[int, int] | None:
    m = re.search(r"^TOTAL\s+\S+\s+\S+\s+(\S+)\s+(\S+)", out, re.M)
    if not m:
        return None
    return parse_size(m.group(1)), parse_size(m.group(2))
