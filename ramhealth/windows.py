"""Windows memory, through ctypes only (no packages to install).

- Every process's memory comes from the performance counters (PDH), which read protected processes and services
  too without administrator rights: "Working Set - Private" (in RAM, Task Manager's Memory column) and "Private
  Bytes" (its commit: in RAM plus what is compressed, paged out or reserved).
- Names and parents come from a Toolhelp snapshot; an app's friendly name from its file's version info
  ("Google Chrome", "Visual Studio Code"), which needs its path, so only for processes this user can open.
- System figures: the Memory counters (standby, modified, free, commit, pools, pages written to the page file)
  and GlobalMemoryStatusEx for the RAM.
- "Memory Compression" is a process whose private working set is the compressed store: it is shown as compressed
  memory, not as an app.
- The GPUs: DXGI names each graphics adapter and gives its memory sizes; the GPU counters (a query of their own,
  so a PC without them still reads the memory) give what each adapter and process holds and how busy each engine
  is. gpu.py turns them into what the page shows.

The parts that decide what the page shows (names, grouping, segments, pressure) are plain functions, tested on
any system; only Collector touches Windows.
"""
from __future__ import annotations

import re
import time

from . import gpu

PLATFORM = "windows"
SAMPLE_EVERY = 3
PAGE = 4096
COLUMNS = {"mem": "Committed", "in_ram": "In RAM", "out": "Compressed or paged out"}
SORT = "in_ram"
COMPRESSION = "memory compression"

# Programs this user cannot open (services, protected processes) have no path, so no version info: these names
# stand in. Keys are lower-case program names.
KNOWN = {
    "system": "System (Windows kernel)",
    "registry": "Registry",
    "secure system": "Secure System",
    "svchost.exe": "Windows services (svchost)",
    "msmpeng.exe": "Microsoft Defender",
    "nissrv.exe": "Microsoft Defender",
    "mpdefendercoreservice.exe": "Microsoft Defender",
    "dwm.exe": "Desktop Window Manager",
    "vmmem": "Virtual machine (Hyper-V)",
    "vmmemwsl": "WSL (Linux virtual machine)",
    "vmwp.exe": "Virtual machine worker (Hyper-V)",
    "vmcompute.exe": "Virtual machine worker (Hyper-V)",
    "searchindexer.exe": "Windows Search",
    "wmiprvse.exe": "WMI Provider Host",
    "spoolsv.exe": "Print Spooler",
    "audiodg.exe": "Windows Audio",
    "fontdrvhost.exe": "Windows core processes",
    "csrss.exe": "Windows core processes",
    "smss.exe": "Windows core processes",
    "wininit.exe": "Windows core processes",
    "winlogon.exe": "Windows core processes",
    "services.exe": "Windows core processes",
    "lsass.exe": "Windows core processes",
    "lsaiso.exe": "Windows core processes",
}
# A WebView2 process belongs to the app that opened it (Teams, Widgets, Outlook…), found up its parents.
EMBEDDED = {"msedgewebview2.exe"}
# Parents that start programs for everyone, so not the owner of an embedded process.
HOSTS = {"explorer.exe", "svchost.exe", "services.exe", "sihost.exe", "runtimebroker.exe"}


def clean_product(text: str | None) -> str:
    """'Microsoft® Windows® Operating System' -> 'Microsoft Windows Operating System'. A trailing version number
    goes ('Acrobat Synchronizer 26.3' -> 'Acrobat Synchronizer'), so an update does not split an app in two."""
    text = re.sub(r"\((?:R|TM|C)\)|[®™©]", "", text or "", flags=re.I)
    text = re.sub(r"\s+v?\d+(?:\.\d+)+$", "", text.strip())
    return re.sub(r"\s+", " ", text).strip()


def friendly_name(exe: str, product: str | None = None, description: str | None = None) -> str:
    """The name a person knows the program by: a known Windows program's name, else the product name from the
    file's version info (except Windows itself, whose parts go by their description), else the description,
    else the program name without .exe."""
    known = KNOWN.get(exe.lower())
    if known:
        return known
    product, description = clean_product(product), clean_product(description)
    if product and not re.search(r"windows.*operating system|^microsoft windows$", product, re.I):
        return product
    if description:
        return description
    return re.sub(r"\.exe$", "", exe, flags=re.I) or "unknown"


def assign_apps(procs: list[dict]) -> None:
    """Give an embedded process (WebView2) the app of its nearest ancestor that is not embedded, unless that
    ancestor is a shared host such as explorer.exe."""
    by_pid = {p["pid"]: p for p in procs}
    for p in procs:
        if p["name"].lower() not in EMBEDDED:
            continue
        parent, seen = by_pid.get(p.get("ppid")), {p["pid"]}
        while parent and parent["name"].lower() in EMBEDDED and parent["pid"] not in seen:
            seen.add(parent["pid"])
            parent = by_pid.get(parent.get("ppid"))
        if parent and parent["pid"] not in seen and parent["name"].lower() not in HOSTS:
            p["app"] = parent["app"]


def gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def pressure_level(available: int, ram: int, commit: int, limit: int) -> dict:
    """Windows has no single pressure figure, so it is judged from two: how much of the commit limit is used
    (past it, programs cannot get memory and fail) and how much RAM is available (standby cache plus free)."""
    commit_ratio = commit / limit if limit else 0
    avail_ratio = available / ram if ram else 1
    commit_detail = f"{commit_ratio:.0%} of the {gb(limit)} limit committed"
    avail_detail = f"{gb(available)} available, {avail_ratio:.0%} of the RAM"
    if commit_ratio >= 0.95:
        return {"level": "critical", "why": "commit", "detail": commit_detail}
    if avail_ratio < 0.04:
        return {"level": "critical", "why": "available", "detail": avail_detail}
    if commit_ratio >= 0.85:
        return {"level": "warning", "why": "commit", "detail": commit_detail}
    if avail_ratio < 0.10:
        return {"level": "warning", "why": "available", "detail": avail_detail}
    return {"level": "normal", "why": "available", "detail": avail_detail}


def segments(ram: int, c: dict, apps: int, compressed: int) -> list[dict]:
    """Where the physical RAM is, as Task Manager splits it (in use, modified, standby, free), with "in use"
    split further into apps' private memory, compressed memory, the kernel and drivers, and the rest (shared
    program files, GPU and driver memory). `c`: the Memory counters, in bytes."""
    free = c["free"]
    standby = c["standby"]
    modified = c["modified"]
    in_use = max(0, ram - free - standby - modified)
    kernel = c["pool_nonpaged"] + c["pool_paged"] + c["driver"] + c["code"]
    # private working sets can overlap the counters a little; never let the segments pass "in use"
    apps = min(apps, in_use)
    compressed = min(compressed, in_use - apps)
    kernel = min(kernel, in_use - apps - compressed)
    other = in_use - apps - compressed - kernel
    return [
        {"key": "apps", "label": "Apps in RAM (private)", "short": "Apps", "bytes": apps},
        {"key": "compressed", "label": "Compressed memory", "short": "Compressed", "bytes": compressed},
        {"key": "kernel", "label": "Windows kernel & drivers", "short": "Kernel", "bytes": kernel},
        {"key": "shared", "label": "Shared & other (program files, GPU)", "short": "Shared", "bytes": other},
        {"key": "modified", "label": "Modified (being written to disk)", "short": "Modified", "bytes": modified},
        {"key": "cache", "label": "Standby cache (freed on demand)", "short": "Cache", "bytes": standby},
        {"key": "free", "label": "Free", "short": "Free", "bytes": free},
    ]


def os_name(product: str, display: str, build: str) -> str:
    """Windows 11 still says "Windows 10" in the registry's ProductName; the build number tells."""
    if build.isdigit() and int(build) >= 22000:
        product = product.replace("Windows 10", "Windows 11")
    return " ".join(x for x in (product, display) if x) or "Windows"


# ---------------------------------------------------------------- Windows only from here

MEMORY_COUNTERS = {
    "available": r"\Memory\Available Bytes",
    "modified": r"\Memory\Modified Page List Bytes",
    "standby_normal": r"\Memory\Standby Cache Normal Priority Bytes",
    "standby_reserve": r"\Memory\Standby Cache Reserve Bytes",
    "standby_core": r"\Memory\Standby Cache Core Bytes",
    "free": r"\Memory\Free & Zero Page List Bytes",
    "commit": r"\Memory\Committed Bytes",
    "limit": r"\Memory\Commit Limit",
    "pool_nonpaged": r"\Memory\Pool Nonpaged Bytes",
    "pool_paged": r"\Memory\Pool Paged Resident Bytes",
    "driver": r"\Memory\System Driver Resident Bytes",
    "code": r"\Memory\System Code Resident Bytes",
}
RATE_COUNTERS = {"pages_out": r"\Memory\Pages Output/sec", "pages_in": r"\Memory\Pages Input/sec",
                 "pagefile_pct": r"\Paging File(_Total)\% Usage"}
PROCESS_COUNTERS = {"pid": r"\Process(*)\ID Process", "ws": r"\Process(*)\Working Set - Private",
                    "private": r"\Process(*)\Private Bytes"}
GPU_COUNTERS = {"gpu_proc_mem": r"\GPU Process Memory(*)\Dedicated Usage",
                "gpu_proc_shared": r"\GPU Process Memory(*)\Shared Usage",
                "gpu_mem": r"\GPU Adapter Memory(*)\Dedicated Usage",
                "gpu_shared": r"\GPU Adapter Memory(*)\Shared Usage",
                "gpu_engine": r"\GPU Engine(*)\Utilization Percentage"}
DXGI_FACTORY1 = "770aae78-f26f-4dba-a829-253c83d1b387"
DXGI_SOFTWARE = 2      # DXGI_ADAPTER_FLAG_SOFTWARE: Microsoft Basic Render Driver
KMT_ADAPTER_PERFDATA = 62   # KMTQAITYPE_ADAPTERPERFDATA: temperature, power and fan, as Task Manager reads them


class Collector:
    platform = PLATFORM
    columns = COLUMNS
    sort = SORT
    sample_every = SAMPLE_EVERY
    measures_split = False
    exact_reads = False      # Pages Input/sec also counts programs and files loaded from disk

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.c, self.w = ctypes, w
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.pdh = ctypes.WinDLL("pdh")
        self.ver = ctypes.WinDLL("version")
        self.k32.CreateToolhelp32Snapshot.restype = w.HANDLE
        self.k32.OpenProcess.restype = w.HANDLE
        self._define_structs()
        self.query = w.HANDLE()
        if self.pdh.PdhOpenQueryW(None, 0, self.c.byref(self.query)):
            raise OSError("PdhOpenQuery failed")
        self.counters = {}
        for key, path in {**MEMORY_COUNTERS, **RATE_COUNTERS, **PROCESS_COUNTERS}.items():
            h = w.HANDLE()
            if self.pdh.PdhAddEnglishCounterW(self.query, path, 0, self.c.byref(h)) == 0:
                self.counters[key] = h
        self.gpu_query = w.HANDLE()
        if self.pdh.PdhOpenQueryW(None, 0, self.c.byref(self.gpu_query)) == 0:
            for key, path in GPU_COUNTERS.items():
                h = w.HANDLE()
                if self.pdh.PdhAddEnglishCounterW(self.gpu_query, path, 0, self.c.byref(h)) == 0:
                    self.counters[key] = h
            self.pdh.PdhCollectQueryData(self.gpu_query)
        else:
            self.gpu_query = None
        self.adapters = self._adapters()
        self.kmt = self._kmt_open()
        self.nvml = self._nvml_open()
        self.pdh.PdhCollectQueryData(self.query)   # rates need two collections; the first one starts them
        self.last_collect = time.time()
        self.swapouts = 0          # bytes written to the page file since start-up, summed from the rate
        self.swapins = 0           # bytes read back from disk (page file and mapped files) since start-up
        self.paths: dict[tuple[int, str], str] = {}
        self.names: dict[str, tuple[str, str]] = {}
        self.ram = self._status().ullTotalPhys
        self.os = self._os()

    # ---- ctypes plumbing

    def _define_structs(self):
        c, w = self.c, self.w

        class PROCESSENTRY32W(c.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                        ("th32DefaultHeapID", c.c_size_t), ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD),
                        ("th32ParentProcessID", w.DWORD), ("pcPriClassBase", c.c_long), ("dwFlags", w.DWORD),
                        ("szExeFile", w.WCHAR * 260)]

        class MEMORYSTATUSEX(c.Structure):
            _fields_ = [("dwLength", w.DWORD), ("dwMemoryLoad", w.DWORD), ("ullTotalPhys", c.c_ulonglong),
                        ("ullAvailPhys", c.c_ulonglong), ("ullTotalPageFile", c.c_ulonglong),
                        ("ullAvailPageFile", c.c_ulonglong), ("ullTotalVirtual", c.c_ulonglong),
                        ("ullAvailVirtual", c.c_ulonglong), ("ullAvailExtendedVirtual", c.c_ulonglong)]

        class VALUE(c.Structure):
            class U(c.Union):
                _fields_ = [("longValue", c.c_long), ("doubleValue", c.c_double), ("largeValue", c.c_longlong)]
            _fields_ = [("CStatus", w.DWORD), ("u", U)]

        class ITEM(c.Structure):
            _fields_ = [("szName", w.LPWSTR), ("FmtValue", VALUE)]

        self.PROCESSENTRY32W, self.MEMORYSTATUSEX, self.VALUE, self.ITEM = PROCESSENTRY32W, MEMORYSTATUSEX, VALUE, ITEM

    def _status(self):
        s = self.MEMORYSTATUSEX()
        s.dwLength = self.c.sizeof(s)
        self.k32.GlobalMemoryStatusEx(self.c.byref(s))
        return s

    def _value(self, key: str, double: bool = False) -> float:
        h = self.counters.get(key)
        if h is None:
            return 0
        v = self.VALUE()
        if self.pdh.PdhGetFormattedCounterValue(h, 0x200 if double else 0x400, None, self.c.byref(v)) != 0:
            return 0
        return v.u.doubleValue if double else v.u.largeValue

    def _array(self, key: str, double: bool = False) -> list[tuple[str, int]]:
        """[(instance name, value)] of a wildcard counter. Names repeat (every chrome process is "chrome"), so
        the counters of one collection are matched by position. `double`: a rate read as a float, where items
        without valid data (a process that just started) count 0."""
        c, w = self.c, self.w
        h = self.counters.get(key)
        if h is None:
            return []
        fmt = 0x200 if double else 0x400
        size, count = w.DWORD(0), w.DWORD(0)
        self.pdh.PdhGetFormattedCounterArrayW(h, fmt, c.byref(size), c.byref(count), None)
        if not size.value:
            return []
        buf = (c.c_byte * size.value)()
        if self.pdh.PdhGetFormattedCounterArrayW(h, fmt, c.byref(size), c.byref(count), buf) != 0:
            return []
        items = c.cast(buf, c.POINTER(self.ITEM))
        if double:
            return [(items[i].szName, items[i].FmtValue.u.doubleValue if items[i].FmtValue.CStatus in (0, 1) else 0.0)
                    for i in range(count.value)]
        return [(items[i].szName, items[i].FmtValue.u.largeValue) for i in range(count.value)]

    def _adapters(self) -> list[dict]:
        """The graphics adapters from DXGI: [{key, name, vendor, dedicated_total, shared_total, software}].
        COM through its vtable: IDXGIFactory1::EnumAdapters1 is entry 12, IDXGIAdapter1::GetDesc1 entry 10,
        Release entry 2. Empty when DXGI can't be used."""
        c, w = self.c, self.w
        import uuid

        class GUID(c.Structure):
            _fields_ = [("a", c.c_uint32), ("b", c.c_uint16), ("c", c.c_uint16), ("d", c.c_ubyte * 8)]

        class DESC1(c.Structure):
            _fields_ = [("Description", w.WCHAR * 128), ("VendorId", w.UINT), ("DeviceId", w.UINT),
                        ("SubSysId", w.UINT), ("Revision", w.UINT), ("DedicatedVideoMemory", c.c_size_t),
                        ("DedicatedSystemMemory", c.c_size_t), ("SharedSystemMemory", c.c_size_t),
                        ("LuidLow", w.DWORD), ("LuidHigh", w.LONG), ("Flags", w.UINT)]

        def method(obj, index, *args):
            vtable = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p)))[0]
            return c.WINFUNCTYPE(c.c_long, c.c_void_p, *args)(vtable[index])

        out = []
        try:
            u = uuid.UUID(DXGI_FACTORY1)
            iid = GUID(u.fields[0], u.fields[1], u.fields[2], (c.c_ubyte * 8)(*u.bytes[8:]))
            factory = c.c_void_p()
            if c.WinDLL("dxgi").CreateDXGIFactory1(c.byref(iid), c.byref(factory)) != 0 or not factory:
                return []
            try:
                for i in range(16):
                    adapter = c.c_void_p()
                    if method(factory, 12, w.UINT, c.POINTER(c.c_void_p))(factory, i, c.byref(adapter)) != 0:
                        break
                    try:
                        d = DESC1()
                        if method(adapter, 10, c.POINTER(DESC1))(adapter, c.byref(d)) == 0:
                            out.append({"key": gpu.luid_key(d.LuidHigh, d.LuidLow), "name": d.Description.strip(),
                                        "vendor": gpu.vendor_name(d.VendorId),
                                        "pci_id": (d.DeviceId << 16) | d.VendorId, "luid": (d.LuidHigh, d.LuidLow),
                                        "dedicated_total": int(d.DedicatedVideoMemory),
                                        "shared_total": int(d.SharedSystemMemory),
                                        "software": bool(d.Flags & DXGI_SOFTWARE)})
                    finally:
                        method(adapter, 2)(adapter)
            finally:
                method(factory, 2)(factory)
        except (OSError, AttributeError, ValueError):
            return out
        return out

    def _kmt_open(self) -> dict:
        """adapter key -> (the driver's adapter handle, its perf-data query function), for each real adapter. The
        handles stay open while the server runs."""
        c, w = self.c, self.w

        class OPEN(c.Structure):
            _fields_ = [("LuidLow", w.DWORD), ("LuidHigh", w.LONG), ("hAdapter", c.c_uint)]

        class PERF(c.Structure):
            _fields_ = [("PhysicalAdapterIndex", c.c_uint32), ("MemoryFrequency", c.c_ulonglong),
                        ("MaxMemoryFrequency", c.c_ulonglong), ("MaxMemoryFrequencyOC", c.c_ulonglong),
                        ("MemoryBandwidth", c.c_ulonglong), ("PCIEBandwidth", c.c_ulonglong), ("FanRPM", c.c_ulong),
                        ("Power", c.c_ulong), ("Temperature", c.c_ulong), ("PowerStateOverride", c.c_ubyte)]

        class QUERY(c.Structure):
            _fields_ = [("hAdapter", c.c_uint), ("Type", c.c_int), ("pPrivateDriverData", c.c_void_p),
                        ("PrivateDriverDataSize", c.c_uint)]

        self.KMT_PERF, self.KMT_QUERY = PERF, QUERY
        out = {}
        try:
            gdi = c.WinDLL("gdi32")
            for a in self.adapters:
                if a["software"]:
                    continue
                o = OPEN(a["luid"][1], a["luid"][0], 0)
                if gdi.D3DKMTOpenAdapterFromLuid(c.byref(o)) == 0:
                    out[a["key"]] = (o.hAdapter, gdi.D3DKMTQueryAdapterInfo)
        except (OSError, AttributeError):
            pass
        return out

    def _kmt_read(self, key: str) -> dict | None:
        handle, query = self.kmt[key]
        perf = self.KMT_PERF()
        q = self.KMT_QUERY(handle, KMT_ADAPTER_PERFDATA, self.c.cast(self.c.byref(perf), self.c.c_void_p),
                           self.c.sizeof(perf))
        if query(self.c.byref(q)) != 0:
            return None
        return {"temp_dc": perf.Temperature, "power_permille": perf.Power, "fan_rpm": perf.FanRPM}

    def _nvml_open(self) -> dict:
        """adapter key -> NVML device handle, for NVIDIA adapters, matched by PCI device id (in order when two
        cards are the same model). Empty without NVIDIA's driver."""
        import os
        c = self.c
        nvidia = [a for a in self.adapters if a["vendor"] == "NVIDIA" and not a["software"]]
        if not nvidia:
            return {}
        try:
            lib = c.WinDLL(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"))
            if lib.nvmlInit_v2() != 0:
                return {}
            count = c.c_uint()
            lib.nvmlDeviceGetCount_v2(c.byref(count))

            class PCI(c.Structure):
                _fields_ = [("busIdLegacy", c.c_char * 16), ("domain", c.c_uint), ("bus", c.c_uint),
                            ("device", c.c_uint), ("pciDeviceId", c.c_uint), ("pciSubSystemId", c.c_uint),
                            ("busId", c.c_char * 32)]

            devices = []
            for i in range(count.value):
                h, pci = c.c_void_p(), PCI()
                if lib.nvmlDeviceGetHandleByIndex_v2(i, c.byref(h)) == 0 and \
                        lib.nvmlDeviceGetPciInfo_v3(h, c.byref(pci)) == 0:
                    devices.append((pci.pciDeviceId, h))
        except (OSError, AttributeError):
            return {}
        self.nvml_lib = lib
        out = {}
        for a in nvidia:
            match = next((d for d in devices if d[0] == a["pci_id"]), None)
            if match:
                devices.remove(match)
                out[a["key"]] = match[1]
        return out

    def _nvml_read(self, key: str) -> dict:
        lib, h, c = self.nvml_lib, self.nvml[key], self.c
        v = c.c_uint()

        def get(fn, *args):
            return v.value if getattr(lib, fn)(h, *args, c.byref(v)) == 0 else None

        # thresholds: 0 shutdown, 1 slowdown; clocks: 0 graphics
        return {"temp": get("nvmlDeviceGetTemperature", 0), "power_mw": get("nvmlDeviceGetPowerUsage"),
                "limit_mw": get("nvmlDeviceGetEnforcedPowerLimit"), "fan_pct": get("nvmlDeviceGetFanSpeed"),
                "slowdown": get("nvmlDeviceGetTemperatureThreshold", 1),
                "shutdown": get("nvmlDeviceGetTemperatureThreshold", 0),
                "clock": get("nvmlDeviceGetClockInfo", 0), "clock_max": get("nvmlDeviceGetMaxClockInfo", 0)}

    def _sensors(self) -> dict[str, dict]:
        out = {}
        for key in set(self.kmt) | set(self.nvml):
            nv = kmt = None
            try:
                nv = self._nvml_read(key) if key in self.nvml else None
            except (OSError, AttributeError):
                pass
            try:
                kmt = self._kmt_read(key) if key in self.kmt else None
            except (OSError, AttributeError):
                pass
            out[key] = gpu.sensors_from(nv, kmt)
        return out

    def _gpus(self, procs: list[dict]) -> list[dict]:
        if not self.gpu_query:
            return []
        self.pdh.PdhCollectQueryData(self.gpu_query)
        owners = {p["pid"]: (p["app"], p["name"], p.get("path", "")) for p in procs}
        return gpu.adapters_view(self.adapters, self._array("gpu_proc_mem"), self._array("gpu_proc_shared"),
                                 self._array("gpu_mem"), self._array("gpu_shared"),
                                 self._array("gpu_engine", double=True), owners, self._sensors())

    def _toolhelp(self) -> dict[int, tuple[int, str]]:
        """pid -> (parent pid, program name)."""
        c = self.c
        snap = self.k32.CreateToolhelp32Snapshot(0x2, 0)
        out = {}
        if not snap or snap == self.w.HANDLE(-1).value:
            return out
        try:
            pe = self.PROCESSENTRY32W()
            pe.dwSize = c.sizeof(pe)
            ok = self.k32.Process32FirstW(snap, c.byref(pe))
            while ok:
                out[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.szExeFile)
                ok = self.k32.Process32NextW(snap, c.byref(pe))
        finally:
            self.k32.CloseHandle(snap)
        return out

    def _path(self, pid: int, exe: str) -> str:
        key = (pid, exe)
        if key not in self.paths:
            path = ""
            h = self.k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = self.c.create_unicode_buffer(32768)
                size = self.w.DWORD(len(buf))
                if self.k32.QueryFullProcessImageNameW(h, 0, buf, self.c.byref(size)):
                    path = buf.value
                self.k32.CloseHandle(h)
            self.paths[key] = path
        return self.paths[key]

    def _version_strings(self, path: str) -> tuple[str, str]:
        """(ProductName, FileDescription) from a program's version info, cached by path."""
        if path in self.names:
            return self.names[path]
        c, w = self.c, self.w
        product = description = ""
        try:
            size = self.ver.GetFileVersionInfoSizeW(path, None)
            if size:
                data = c.create_string_buffer(size)
                if self.ver.GetFileVersionInfoW(path, 0, size, data):
                    ptr, n = c.c_void_p(), w.UINT()
                    langs = []
                    if self.ver.VerQueryValueW(data, r"\VarFileInfo\Translation", c.byref(ptr), c.byref(n)) and n.value:
                        pairs = c.cast(ptr, c.POINTER(w.WORD))
                        langs = [f"{pairs[i]:04x}{pairs[i + 1]:04x}" for i in range(0, n.value // 2, 2)]
                    for lang in langs + ["040904b0", "040904e4", "000004b0"]:
                        found = {}
                        for field in ("ProductName", "FileDescription"):
                            if self.ver.VerQueryValueW(data, rf"\StringFileInfo\{lang}\{field}",
                                                       c.byref(ptr), c.byref(n)) and n.value:
                                # cut at the first NUL: some files give a length that runs past the string
                                found[field] = c.wstring_at(ptr, n.value).split("\0", 1)[0]
                        if found:
                            product, description = found.get("ProductName", ""), found.get("FileDescription", "")
                            break
        except OSError:
            pass
        self.names[path] = (product, description)
        return product, description

    def _os(self) -> str:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                def get(name):
                    try:
                        return str(winreg.QueryValueEx(k, name)[0])
                    except OSError:
                        return ""
                return os_name(get("ProductName"), get("DisplayVersion"), get("CurrentBuildNumber"))
        except OSError:
            return "Windows"

    # ---- the sample

    def sample(self) -> dict:
        self.pdh.PdhCollectQueryData(self.query)
        now = time.time()
        pages_out = self._value("pages_out", double=True)
        pages_in = self._value("pages_in", double=True)
        self.swapouts += int(max(0.0, pages_out) * PAGE * (now - self.last_collect))
        self.swapins += int(max(0.0, pages_in) * PAGE * (now - self.last_collect))
        self.last_collect = now
        cnt = {k: int(self._value(k)) for k in MEMORY_COUNTERS}
        cnt["standby"] = cnt["standby_normal"] + cnt["standby_reserve"] + cnt["standby_core"]
        status = self._status()
        ram = status.ullTotalPhys
        pids, ws, private = self._array("pid"), self._array("ws"), self._array("private")
        if not (len(pids) == len(ws) == len(private)
                and all(a[0] == b[0] == c[0] for a, b, c in zip(pids, ws, private))):
            ws, private = [(n, 0) for n, _ in pids], [(n, 0) for n, _ in pids]   # never mix up two processes
        tool = self._toolhelp()

        procs, compressed = [], 0
        for (inst, pid), (_, ws_bytes), (_, private_bytes) in zip(pids, ws, private):
            if inst == "_Total" or pid == 0:
                continue
            in_ram = max(0, ws_bytes)
            if inst.lower().startswith(COMPRESSION):
                compressed += in_ram
                continue
            ppid, exe = tool.get(pid, (0, inst))
            path = self._path(pid, exe) if pid in tool else ""
            product, description = self._version_strings(path) if path else ("", "")
            mem = max(in_ram, private_bytes)
            procs.append({"pid": pid, "ppid": ppid, "name": exe, "app": friendly_name(exe, product, description),
                          "path": path, "mem": mem, "in_ram": in_ram, "out": mem - in_ram})
        assign_apps(procs)
        try:
            gpus = self._gpus(procs)
        except Exception as e:      # the GPU figures are extra: never lose the memory over them
            print(f"Reading the GPU failed: {e}", flush=True)
            gpus = []
        live = {(p["pid"], p["name"]) for p in procs}
        self.paths = {k: v for k, v in self.paths.items() if k in live}

        apps_ram = sum(p["in_ram"] for p in procs)
        commit, limit = cnt["commit"], cnt["limit"] or status.ullTotalPageFile
        pagefile_total = max(0, status.ullTotalPageFile - ram)
        pagefile_used = int(pagefile_total * self._value("pagefile_pct", double=True) / 100)
        available = cnt["available"] or status.ullAvailPhys
        segs = segments(ram, cnt, apps_ram, compressed)
        used = sum(s["bytes"] for s in segs if s["key"] in ("apps", "compressed", "kernel", "shared"))
        return {
            "procs": procs,
            "gpus": gpus,
            "ram": ram,
            "segments": segs,
            "used": used,
            "available": available,
            "compressed": compressed,
            "demand": {"needed": commit, "ram": ram, "limit": limit, "in_ram": apps_ram, "compressed_ram": compressed,
                       "pagefile_used": pagefile_used},
            "swap": {"used": pagefile_used, "total": pagefile_total},
            "swapouts": self.swapouts,
            "swapins": self.swapins,
            "pressure": pressure_level(available, ram, commit, limit),
            "stats": [
                {"key": "commit", "label": "Committed", "bytes": commit,
                 "hint": f"of a {gb(limit)} limit (RAM + page file)"},
                {"key": "standby", "label": "Standby cache", "bytes": cnt["standby"],
                 "hint": "files kept in RAM, freed on demand"},
                {"key": "pools", "label": "Kernel pools", "bytes": cnt["pool_paged"] + cnt["pool_nonpaged"],
                 "hint": f"paged {gb(cnt['pool_paged'])}, non-paged {gb(cnt['pool_nonpaged'])}",
                 "paged": cnt["pool_paged"], "nonpaged": cnt["pool_nonpaged"]},
            ],
        }
