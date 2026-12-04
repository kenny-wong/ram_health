"""GPU memory and load: what the page shows about each graphics card, worked out from plain figures. No platform
calls here, so it can be tested anywhere.

Windows (windows.py reads the figures):

- DXGI names each adapter and gives its dedicated memory (the VRAM on the card) and the shared GPU memory limit
  (the part of the RAM the GPU may borrow, usually half of it). Adapters are told apart by their LUID.
- The performance counters give, without administrator rights, what each adapter holds now ("GPU Adapter
  Memory"), what each process holds ("GPU Process Memory", one instance per process and adapter:
  `pid_1800_luid_0x00000000_0x0000FC42_phys_0`) and how busy each engine is for each process ("GPU Engine":
  `…_phys_0_eng_0_engtype_3D`). These are the figures Task Manager shows.
- An engine's load is the sum over the processes using it; the GPU's load is its busiest engine, as Task
  Manager counts it.

Temperature, power and fan (Windows): the driver's own figures through D3DKMT, the interface Task Manager uses,
for any vendor (temperature, power as a share of the card's limit, fan RPM); NVIDIA's NVML, which comes with its
driver, adds watts, the power limit, the fan's speed, the temperature at which the card slows down, and clocks.

macOS: Apple GPUs have no memory of their own; they use the RAM ("unified memory"). ioreg gives the GPU's model,
its load and the RAM its driver uses now. Per-app GPU memory isn't available there.
"""
from __future__ import annotations

import re

GiB = 1024 ** 3
MiB = 1024 ** 2
NEARLY_FULL = 0.85     # dedicated memory in use from this share: nearly full
FULL = 0.95            # from this share: full, data starts moving to shared memory in the RAM
HOT_MARGIN = 10        # degrees under the slow-down temperature: running hot
SLOWDOWN = 90          # slow-down temperature assumed when the driver doesn't say
AT_LIMIT = 95          # percent of the power limit: running at the limit
INTEGRATED = GiB       # less dedicated memory than this: an integrated GPU, which works in shared memory
APPS = 30              # apps listed per adapter
PROCS_PER_APP = 20

_INSTANCE = re.compile(r"pid_(\d+)_luid_(0x[0-9a-f]+)_(0x[0-9a-f]+)_phys_(\d+)(?:_eng_(\d+)_engtype_(.*))?$", re.I)
_ADAPTER = re.compile(r"luid_(0x[0-9a-f]+)_(0x[0-9a-f]+)_phys_(\d+)$", re.I)


def luid_key(high: int, low: int) -> str:
    """One spelling of an adapter's LUID, from DXGI's two halves or a counter's hex text."""
    return f"{high & 0xFFFFFFFF:08x}_{low & 0xFFFFFFFF:08x}"


def parse_instance(name: str) -> dict | None:
    """A process or engine counter instance -> {pid, adapter, phys, engine, type}; engine and type are None for
    a memory counter. None for a name of another shape."""
    m = _INSTANCE.match(name or "")
    if not m:
        return None
    pid, high, low, phys, eng, typ = m.groups()
    return {"pid": int(pid), "adapter": luid_key(int(high, 16), int(low, 16)), "phys": int(phys),
            "engine": int(eng) if eng is not None else None, "type": typ}


def parse_adapter(name: str) -> str | None:
    """An adapter counter instance (`luid_0x00000000_0x0000FC42_phys_0`) -> its key."""
    m = _ADAPTER.match(name or "")
    return luid_key(int(m.group(1), 16), int(m.group(2), 16)) if m else None


def engine_label(typ: str | None) -> str:
    """'3D' -> '3D', 'VideoDecode' -> 'Video decode', 'Compute_0' -> 'Compute 0', 'Cuda' -> 'CUDA'."""
    typ = (typ or "").strip()
    if not typ:
        return "Other"
    if typ.lower() == "cuda":
        return "CUDA"
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", typ.replace("_", " ")).split()
    return " ".join([words[0]] + [w if w.isupper() or w.isdigit() else w.lower() for w in words[1:]])


def vendor_name(vendor_id: int) -> str:
    return {0x10DE: "NVIDIA", 0x1002: "AMD", 0x8086: "Intel", 0x1414: "Microsoft", 0x5143: "Qualcomm",
            0x106B: "Apple"}.get(vendor_id, "")


def adapters_view(adapters: list[dict], proc_mem: list[tuple[str, int]], proc_shared: list[tuple[str, int]],
                  adapter_mem: list[tuple[str, int]], adapter_shared: list[tuple[str, int]],
                  engines: list[tuple[str, float]], owners: dict[int, tuple],
                  sensors: dict[str, dict] | None = None) -> list[dict]:
    """Windows: each adapter with what it holds, how busy it is and the apps using it.

    `adapters`: [{key, name, vendor, dedicated_total, shared_total, software}] from DXGI (may be empty).
    `proc_mem` / `proc_shared`: [(instance, bytes)] of GPU Process Memory. `adapter_mem` / `adapter_shared`:
    [(instance, bytes)] of GPU Adapter Memory. `engines`: [(instance, percent)] of GPU Engine.
    `owners`: pid -> (app name, program name[, path]), from the process list. `sensors`: adapter key -> the figures of
    `sensors_from()`."""
    known = {a["key"]: a for a in adapters}
    out: dict[str, dict] = {}

    def adapter(key: str) -> dict | None:
        info = known.get(key)
        if info and info.get("software"):
            return None
        if key not in out:
            info = info or {}
            out[key] = {"key": key, "name": info.get("name") or "GPU", "vendor": info.get("vendor") or "",
                        "dedicated_total": info.get("dedicated_total"), "shared_total": info.get("shared_total"),
                        "dedicated": 0, "shared": 0, "load": 0.0, "engines": [], "apps": [], "_procs": {},
                        "_eng": {}}
        return out[key]

    for a in adapters:
        adapter(a["key"])
    for inst, value in adapter_mem:
        a = adapter(parse_adapter(inst) or "")
        if a is not None:
            a["dedicated"] += max(0, value)
    for inst, value in adapter_shared:
        a = adapter(parse_adapter(inst) or "")
        if a is not None:
            a["shared"] += max(0, value)

    def proc(i: dict) -> dict | None:
        a = adapter(i["adapter"])
        if a is None:
            return None
        app, exe, *rest = owners.get(i["pid"], (f"Process {i['pid']} (ended)", ""))
        return a["_procs"].setdefault(i["pid"], {"pid": i["pid"], "name": exe, "path": rest[0] if rest else "",
                                                 "app": app, "dedicated": 0,
                                                 "shared": 0, "load": 0.0, "_eng": {}})

    for rows, field in ((proc_mem, "dedicated"), (proc_shared, "shared")):
        for inst, value in rows:
            i = parse_instance(inst)
            p = proc(i) if i else None
            if p is not None:
                p[field] += max(0, value)
    for inst, value in engines:
        i = parse_instance(inst)
        if not i or i["engine"] is None:
            continue
        a = adapter(i["adapter"])
        if a is None:
            continue
        value = min(100.0, max(0.0, float(value)))
        eng = (i["phys"], i["engine"])
        slot = a["_eng"].setdefault(eng, {"type": i["type"], "load": 0.0})
        slot["load"] += value
        if value > 0:
            p = proc(i)
            p["_eng"][eng] = p["_eng"].get(eng, 0.0) + value

    result = []
    for a in out.values():
        busiest: dict[str, float] = {}
        for slot in a["_eng"].values():
            label = engine_label(slot["type"])
            busiest[label] = max(busiest.get(label, 0.0), min(100.0, slot["load"]))
        a["engines"] = [{"label": k, "load": round(v, 1)} for k, v in
                        sorted(busiest.items(), key=lambda kv: (-kv[1], kv[0]))]
        a["load"] = round(max(busiest.values(), default=0.0), 1)
        apps: dict[str, dict] = {}
        for p in a["_procs"].values():
            g = apps.setdefault(p["app"], {"name": p["app"], "dedicated": 0, "shared": 0, "processes": 0,
                                           "procs": [], "_eng": {}})
            g["dedicated"] += p["dedicated"]
            g["shared"] += p["shared"]
            g["processes"] += 1
            for eng, v in p["_eng"].items():
                g["_eng"][eng] = g["_eng"].get(eng, 0.0) + v
            p["load"] = round(min(100.0, max(p.pop("_eng").values(), default=0.0)), 1)
            g["procs"].append(p)
        listed = []
        for g in apps.values():
            g["load"] = round(min(100.0, max(g.pop("_eng").values(), default=0.0)), 1)
            if not (g["dedicated"] or g["shared"] or g["load"]):
                continue
            g["procs"] = [{k: p[k] for k in ("pid", "name", "path", "dedicated", "shared", "load")}
                          for p in sorted(g["procs"], key=lambda p: (p["dedicated"], p["load"]), reverse=True)
                          if p["dedicated"] or p["shared"] or p["load"]][:PROCS_PER_APP]
            listed.append(g)
        listed.sort(key=lambda g: (g["dedicated"], g["load"], g["shared"]), reverse=True)
        a["app_count"] = len(listed)
        a["apps"] = listed[:APPS]
        # Memory two processes share (a window's picture, held by the app and by Desktop Window Manager) is
        # counted in both, so the apps' sum can pass what the card holds.
        a["in_apps"] = sum(g["dedicated"] for g in listed)
        del a["_procs"], a["_eng"]
        a["integrated"] = bool(a["dedicated_total"]) and a["dedicated_total"] < INTEGRATED
        a["unified"] = False
        finish(a, (sensors or {}).get(a["key"]))
        result.append(a)
    # cards with memory of their own first, the largest first
    result.sort(key=lambda a: (a["dedicated_total"] or 0, a["dedicated"]), reverse=True)
    return [a for a in result if a["dedicated_total"] or a["dedicated"] or a["shared"] or a["load"]]


LEVELS = ("ok", "warning", "critical")


def finish(a: dict, sensors: dict | None) -> None:
    """Add the sensors, the memory state, the heat state, the worse of the two, and the tiles."""
    a["sensors"] = sensors or {}
    a["state"] = state(a)
    a["heat"] = heat(a["sensors"])
    a["level"] = max((x["level"] for x in (a["state"], a["heat"]) if x), key=LEVELS.index)
    a["tiles"] = tiles(a)


def sensors_from(nvml: dict | None, kmt: dict | None) -> dict:
    """One adapter's temperature, power, fan and clock from NVML's figures (NVIDIA) and the driver's (D3DKMT),
    NVML's first. Missing figures are None.

    `nvml`: {temp (°C), power_mw, limit_mw, fan_pct, slowdown (°C), shutdown (°C), clock, clock_max (MHz)}.
    `kmt`: {temp_dc (tenths of a °C), power_permille (of the card's limit), fan_rpm}; 0 means not reported."""
    nvml, kmt = nvml or {}, kmt or {}
    pos = lambda v: v if v else None     # noqa: E731  (0 means not reported)
    temp = nvml.get("temp")
    if temp is None and kmt.get("temp_dc"):
        temp = round(kmt["temp_dc"] / 10, 1)
    power_w = nvml["power_mw"] / 1000 if nvml.get("power_mw") is not None else None
    limit_w = nvml["limit_mw"] / 1000 if nvml.get("limit_mw") else None
    if power_w is not None and limit_w:
        power_pct = 100 * power_w / limit_w
    else:
        power_pct = kmt["power_permille"] / 10 if kmt.get("power_permille") else None
    return {"temp": temp, "slowdown": pos(nvml.get("slowdown")), "shutdown": pos(nvml.get("shutdown")),
            "power_w": power_w, "power_limit_w": limit_w,
            "power_pct": round(power_pct, 1) if power_pct is not None else None,
            "fan_pct": nvml.get("fan_pct"), "fan_rpm": pos(kmt.get("fan_rpm")),
            "clock": pos(nvml.get("clock")), "clock_max": pos(nvml.get("clock_max"))}


def heat(s: dict) -> dict | None:
    """{level, title, detail} from the temperature against the temperature at which the card slows itself down;
    None without a temperature."""
    temp = s.get("temp")
    if temp is None:
        return None
    limit = s.get("slowdown") or SLOWDOWN
    said = "" if s.get("slowdown") else "about "
    power = ""
    if (s.get("power_pct") or 0) >= AT_LIMIT:
        power = " It is also at its power limit, so it can't run any faster."
    if temp >= limit:
        return {"level": "critical", "title": "GPU too hot",
                "detail": f"The GPU is at {temp:.0f} °C, past the {said}{limit} °C where it slows itself down to cool "
                          f"off. Check that its fans turn and its air vents are free, and give it a break.{power}"}
    if temp >= limit - HOT_MARGIN:
        return {"level": "warning", "title": "GPU running hot",
                "detail": f"The GPU is at {temp:.0f} °C, close to the {said}{limit} °C where it slows itself down."
                          f"{power}"}
    return {"level": "ok", "title": "Temperature normal",
            "detail": f"The GPU is at {temp:.0f} °C, well under the {said}{limit} °C where it would slow down.{power}"}


def state(a: dict) -> dict:
    """{level, title, detail} for one adapter: how full its memory is."""
    from .model import size
    total, used, shared = a.get("dedicated_total"), a.get("dedicated") or 0, a.get("shared") or 0
    if a.get("unified"):
        return {"level": "ok", "title": "Uses the RAM",
                "detail": f"This GPU has no memory of its own: it works in the RAM, and uses {size(used)} of it "
                          "now. That memory is part of the RAM figures above."}
    if not total:
        return {"level": "ok", "title": "GPU memory", "detail": f"{size(used)} of GPU memory in use."}
    if a.get("integrated"):
        return {"level": "ok", "title": "Works in shared memory",
                "detail": f"An integrated GPU: it has only {size(total)} of its own and keeps most of its data in "
                          f"the RAM, {size(shared)} now."}
    ratio = used / total
    free = max(0, total - used)
    if ratio >= FULL:
        return {"level": "critical", "title": "GPU memory full",
                "detail": f"{size(used)} of the {size(total)} on the card is in use. When it is full, Windows moves "
                          f"GPU data into shared memory in the RAM ({size(shared)} there now), which is many "
                          "times slower: games stutter, and AI models slow down or fail to load. Close apps "
                          "that use the GPU."}
    if ratio >= NEARLY_FULL:
        return {"level": "warning", "title": "GPU memory nearly full",
                "detail": f"Only {size(free)} of the {size(total)} on the card is free. Past the end, GPU data "
                          "spills into the RAM and slows down."}
    return {"level": "ok", "title": "GPU memory has room",
            "detail": f"{size(free)} of the {size(total)} on the card is free."}


def tiles(a: dict) -> list[dict]:
    """The figure tiles of one adapter, each with a tooltip in plain words and this GPU's own numbers."""
    from .model import size
    total, used, shared = a.get("dedicated_total"), a.get("dedicated") or 0, a.get("shared") or 0
    load, engines = a.get("load") or 0, a.get("engines") or []
    eng_text = ", ".join(f"{e['label']} {e['load']:.0f}%" for e in engines[:4]) or "none busy"
    load_tip = (f"How busy the GPU is: its busiest engine over the last few seconds, as Task Manager counts it. "
                f"A GPU has separate engines that work at the same time: 3D (drawing, and most games and "
                f"browsers), Copy (moving data to and from the RAM), Video decode / encode, and Compute or CUDA "
                f"(AI and other calculations). Now: {eng_text}.")
    if a.get("unified"):
        cores = a.get("cores")
        return [
            {"key": "gpu-used", "label": "GPU memory in use", "bytes": used, "hint": "part of the RAM",
             "tip": f"RAM the GPU's driver uses now ({size(used)}). Apple GPUs have no memory of their own: CPU "
                    "and GPU share the same RAM, so GPU memory is counted in the RAM figures above, mostly as "
                    "wired memory and in the apps that draw."},
            {"key": "gpu-load", "label": "GPU load", "pct": load, "hint": f"{cores} GPU cores" if cores else "",
             "tip": load_tip},
        ]
    out = []
    if total:
        out.append({"key": "gpu-dedicated", "label": "Dedicated in use", "bytes": used,
                    "hint": f"of {size(total)} on the card ({round(100 * used / total)}%)",
                    "tip": f"Memory on the graphics card itself (VRAM), the fastest memory the GPU has: textures, "
                           f"frames, AI models. {size(used)} of the card's {size(total)} holds data now. Task "
                           f"Manager calls this Dedicated GPU memory. When it is full, Windows moves the data used "
                           "least into shared memory in the RAM, and the GPU slows down. The apps' own figures "
                           "can add up to more than this: memory two programs share, such as a window's picture "
                           "that the app draws and Desktop Window Manager shows, counts in both."})
    else:
        out.append({"key": "gpu-dedicated", "label": "GPU memory in use", "bytes": used, "hint": "",
                    "tip": "Memory on the graphics card that holds data now."})
    st = a.get("shared_total")
    out.append({"key": "gpu-shared", "label": "Shared GPU memory", "bytes": shared,
                "hint": f"in the RAM, up to {size(st)}" if st else "in the RAM",
                "tip": f"RAM the GPU borrows, used through the PCIe bus, which is much slower than the card's own "
                       f"memory. Windows lets the GPU take up to half the RAM ({size(st)}) this way. "
                       f"{size(shared)} is used now: a little is normal (data the CPU hands over); a lot, while "
                       "the dedicated memory is full, means GPU data didn't fit on the card. This memory counts "
                       "in the RAM figures above, not here."})
    out.append({"key": "gpu-load", "label": "GPU load", "pct": load, "hint": eng_text, "tip": load_tip})
    return out + sensor_tiles(a.get("sensors") or {})


def sensor_tiles(s: dict) -> list[dict]:
    """Temperature, power, fan and clock tiles, for the figures the card reports."""
    out = []
    temp = s.get("temp")
    if temp is not None:
        limit = s.get("slowdown")
        hint = f"slows down at {limit} °C" if limit else "slows down at about 90 °C"
        shutdown = f" At {s['shutdown']} °C it switches off to protect itself." if s.get("shutdown") else ""
        out.append({"key": "gpu-temp", "label": "Temperature", "text": f"{temp:.0f} °C", "hint": hint,
                    "tip": f"The temperature of the GPU chip, {temp:.0f} °C now. Idle cards run at about 30-50 °C and "
                           f"busy ones at 60-80 °C. Near {limit or 'about 90'} °C the card lowers its clock to cool "
                           f"down (thermal throttling), so games and AI work run slower.{shutdown} A card that runs "
                           "hot when idle often has dusty fans or poor air flow in the case."})
    pw, limit_w, pct = s.get("power_w"), s.get("power_limit_w"), s.get("power_pct")
    if pw is not None:
        hint = f"of {limit_w:.0f} W limit ({pct:.0f}%)" if limit_w and pct is not None else ""
        out.append({"key": "gpu-power", "label": "Power draw", "text": f"{pw:.0f} W", "hint": hint,
                    "tip": f"Electricity the graphics card uses now, {pw:.0f} W"
                           + (f", out of the {limit_w:.0f} W its driver allows" if limit_w else "") + ". It rises with "
                           "load: a few tens of watts at the desktop, most of the limit in games or AI work. At the "
                           "limit the card lowers its clock to stay under it (power throttling)."})
    elif pct is not None:
        out.append({"key": "gpu-power", "label": "Power draw", "pct": pct, "hint": "of the card's power limit",
                    "tip": f"Electricity the graphics card uses now, as a share of the most it is allowed: {pct:.0f}%. "
                           "Its driver doesn't give watts. It rises with load; at the limit the card lowers its clock "
                           "to stay under it (power throttling)."})
    fan_pct, rpm = s.get("fan_pct"), s.get("fan_rpm")
    if fan_pct is not None or rpm:
        text = f"{fan_pct}%" if fan_pct is not None else f"{rpm} RPM"
        hint = f"{rpm} RPM" if fan_pct is not None and rpm else ("of full speed" if fan_pct is not None else "")
        out.append({"key": "gpu-fan", "label": "Fan", "text": text, "hint": hint,
                    "tip": "How fast the card's fans spin"
                           + (f": {fan_pct}% of full speed" if fan_pct is not None else "")
                           + (f", {rpm} turns a minute" if rpm else "") + ". Many cards stop their fans when "
                           "they are cool and idle (0%), and speed them up as the chip warms."})
    clock, cmax = s.get("clock"), s.get("clock_max")
    if clock:
        out.append({"key": "gpu-clock", "label": "Core clock", "text": f"{clock} MHz",
                    "hint": f"up to {cmax} MHz" if cmax else "",
                    "tip": f"How fast the GPU chip runs now, {clock} MHz"
                           + (f", out of up to {cmax} MHz" if cmax else "") + ". It drops far down when idle to save "
                           "power and rises with load; one that stays low under load is held back by heat or the "
                           "power limit."})
    return out


def primary(adapters: list[dict]) -> dict | None:
    """The adapter the header and the history follow: the first, which has the most memory of its own."""
    return adapters[0] if adapters else None


def tray(adapters: list[dict]) -> dict | None:
    """What the desktop app's tray icon shows of the main adapter: its power draw, temperature, load and state."""
    a = primary(adapters)
    if not a:
        return None
    s = a.get("sensors") or {}
    parts = [f"{s['power_w']:.0f} W" if s.get("power_w") is not None else
             f"power {s['power_pct']:.0f}%" if s.get("power_pct") is not None else "",
             f"{s['temp']:.0f} °C" if s.get("temp") is not None else "", f"load {a['load']:.0f}%"]
    return {"name": a["name"], "power_w": s.get("power_w"), "power_pct": s.get("power_pct"), "temp": s.get("temp"),
            "load": a["load"], "level": a.get("level", "ok"),
            "text": f"GPU {' · '.join(p for p in parts if p)}"}


def history_point(adapters: list[dict]) -> dict:
    """What the last hour keeps of the GPU: memory in use and load of the main adapter."""
    a = primary(adapters)
    if not a:
        return {}
    s = a.get("sensors") or {}
    point = {"vram": a["dedicated"], "gpu_load": a["load"]}
    for key, value in (("gpu_temp", s.get("temp")), ("gpu_power", s.get("power_w")),
                       ("gpu_power_pct", s.get("power_pct"))):
        if value is not None:
            point[key] = round(value, 1)
    return point


# ---------------------------------------------------------------- macOS

def parse_ioreg(text: str) -> list[dict]:
    """Apple GPUs from `ioreg -r -d 1 -w 0 -c IOAccelerator`: model, cores, load and the RAM in use."""
    out = []
    for block in re.split(r"^\+-o ", text or "", flags=re.M)[1:]:
        model = re.search(r'"model"\s*=\s*"([^"]+)"', block)
        cores = re.search(r'"gpu-core-count"\s*=\s*(\d+)', block)
        stats = re.search(r'"PerformanceStatistics"\s*=\s*\{([^}]*)\}', block)
        if not stats:
            continue
        figures = {k: int(v) for k, v in re.findall(r'"([^"]+)"\s*=\s*(\d+)', stats.group(1))}
        used = figures.get("In use system memory", figures.get("Alloc system memory", 0))
        load = figures.get("Device Utilization %", 0)
        engines = [{"label": label, "load": float(figures[key])} for key, label in
                   (("Renderer Utilization %", "Renderer"), ("Tiler Utilization %", "Tiler")) if key in figures]
        a = {"key": f"mac{len(out)}", "name": model.group(1) if model else "GPU", "vendor": "Apple",
             "dedicated_total": None, "shared_total": None, "dedicated": used, "shared": 0,
             "load": float(min(100, load)), "engines": engines, "apps": [], "app_count": 0, "in_apps": 0,
             "integrated": False, "unified": True, "cores": int(cores.group(1)) if cores else None}
        finish(a, None)
        out.append(a)
    return out
