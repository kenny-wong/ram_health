# RAM Health

A small local dashboard that shows what is using your computer's memory, on **Windows** and **macOS**. It works
out which system it is running on and reads that system's own figures. It needs only Python 3, with no packages
to install.

![RAM Health on Windows](docs/screenshot.png)

- **A verdict at a glance:** Memory OK, tight or critical, with the reason in plain words and the largest apps
  named.
- **Where the RAM is:** apps, compressed memory, the kernel and drivers, shared memory, cache and free space, in
  one bar.
- **What uses it:** every app, with helper processes counted under their app (Chrome's renderers, VS Code's
  helpers, WebView2 windows under the app that opened them). For each app it shows the memory in RAM, the
  memory compressed or moved to disk, and a trend line for the last hour, so a leak stands out. Click an app to
  see its processes, each with the program file it was started from (click the path to copy it), so two copies
  of a program from different folders are easy to tell apart. Sort by any column, or type in the search box to
  find an app or process by name, path or pid (press `/` to jump to it).
- **The last hour:** a chart of memory in use, compressed memory, and what programs need against the RAM.
- **Paging to disk:** whether memory is going to the page file (or swap) now, whether it soon will, and how much
  RAM is left before it does, with a chart of what was written to and read back from disk in the last hour. The
  header shows the same as a chip: *No paging*, *Paging soon*, *Reading page file* or *Paging now*. The Windows
  desktop app also shows a desktop notification when paging starts.
- **GPU tab:** how full the graphics card's own memory (VRAM) is, the shared GPU memory it borrows from the
  RAM, how busy the GPU is (and each of its engines: 3D, copy, video, compute), its temperature, power draw, fan
  and clock, charts of the last hour (memory and load; temperature and power), and every app using the GPU with
  its dedicated and shared memory and GPU load. The header shows it as a chip (click it to open the tab), amber
  when the card's memory is nearly full or the GPU runs hot, red when its memory is full and spilling into the RAM
  or it is hot enough to slow itself down.
- **Memory needed vs RAM:** what all programs together have asked for compared with the physical RAM. On Windows
  that is the commit charge, compared with both the RAM and the commit limit.

Version 1.8.0.

## Run it

You need Python 3.9 or newer. On Windows, install it from [python.org](https://www.python.org/downloads/) and
tick *Add python.exe to PATH*. On a Mac, the `python3` that comes with the Command Line Tools
(`xcode-select --install`) or Homebrew's is enough.

```bash
git clone https://github.com/kenny-wong/ram_health.git
cd ram_health
```

**Windows** (Command Prompt or PowerShell, in the folder):

```bat
ram_health start        :: start in the background, without a console window
ram_health open         :: start if needed and open http://localhost:7789
ram_health install      :: also start at every sign-in (ram_health uninstall removes that)
ram_health stop | restart | status | version | log
ram_health run          :: in the foreground, for debugging
```

**macOS** (Terminal, in the folder):

```bash
./ram_health.sh start       # start in the background
./ram_health.sh open        # start if needed and open http://localhost:7789
./ram_health.sh install     # a login item (LaunchAgent): starts at login, and again if it crashes
./ram_health.sh stop | restart | status | version | log | uninstall
./ram_health.sh run         # in the foreground, for debugging
```

Or, on either system: `python -m ramhealth.server` and open http://localhost:7789.

For a window and an icon of its own, open the page in Chrome or Edge and choose **Install page as app** (Chrome:
*Cast, save and share*; Edge: *Apps*). On a Mac, Safari's **File > Add to Dock** does the same.

To update: `git pull`, then reload the page. When the server code changed too, the page shows a
**Restart server** button.

### Windows desktop app

**RAM Health** can also be installed as a desktop app with its own window, Start menu entry and desktop shortcut.
The installer carries its own small Python runtime, so the PC needs no Python of its own. To build it you need
Node.js and Python on the build PC:

```bat
npm install
npm run dist      :: dist\RAM-Health-Setup-<version>.exe
```

Run the setup file. It installs for the current user only, into `%LOCALAPPDATA%\Programs\RAM Health`, and needs no
administrator rights. The installer is not code-signed, so Windows SmartScreen may warn the first time: choose
**More info > Run anyway**. The app's server listens on port 7790, so it can run beside the scripts' copy on 7789.
Uninstall it from **Settings > Apps**.

Closing the window keeps the app running in the notification area (tray), where it goes on watching the memory.
The tray icon shows the GPU's power draw in watts, on a square that is purple normally, amber when the GPU's memory
is nearly full or it runs hot, and red when its memory is full or it is hot enough to slow down. Its tooltip gives
the paging state and the GPU's watts, temperature and load. On a PC whose GPU doesn't report watts it shows the
app's icon.
Windows 11 hides new tray icons behind the **^** next to the clock, so the app shows its icon on the taskbar the
first time it runs (unless you already chose otherwise in **Settings > Personalisation > Taskbar > Other system
tray icons**). Starting RAM Health again from the Start menu also brings the window back.
When paging to disk starts it shows a desktop notification with the largest apps, once per episode: a new one
comes only after 10 minutes without paging. Clicking it opens the window. The tray icon's menu has:

- **Paging notifications**: on or off.
- **Show GPU watts in the tray**: the watts icon, or the app's icon when off.
- **Start with Windows**: starts the app at sign-in, in the tray only.
- **Send a test notification**: shows what a notification looks like.
- **Quit RAM Health**: stops the app and its server.

`npm run app` runs the desktop app from the source, on port 7791.

### Mac app (DMG)

On a Mac, `packaging/build-dmg.sh` builds `dist/RAM-Health.dmg` with **RAM Health.app**, which starts the
server from its own copy of the code and opens the dashboard. It is signed ad hoc, not with a Developer ID, so
open it the first time with right-click > **Open**. A managed Mac whose security software allows only programs
signed with a trusted Developer ID will stop it; use `./ram_health.sh install` there instead.

## What the figures mean

Each figure tile under the RAM bars has a tooltip (hover over it, or tab to it) that explains it in plain
words with the machine's own numbers: for example what the kernel's paged and non-paged pools are, how the commit
limit is RAM plus the page file, and why a page file in use is no problem on its own.

### Windows

- **In RAM** is an app's private working set: its own memory in physical RAM. This is Task Manager's *Memory*
  column. **Committed** is its private bytes: everything it has asked Windows for. The difference is compressed,
  in the page file, or reserved and never used.
- The figures come from the performance counters, which cover services and protected processes too, without
  administrator rights. App names come from each program's version info ("Google Chrome",
  "Visual Studio Code").
- **Where the RAM is** follows Task Manager's split into in use, modified, standby and free. *In use* is split
  further into apps' private memory, compressed memory (the *Memory Compression* process), the kernel's pools
  and drivers, and *shared & other*: program files mapped by several processes, GPU memory and the like, which
  belongs to no single app.
- **Memory tight / critical** comes from the commit charge against the commit limit (past the limit, programs
  can no longer get memory), the RAM still available, and pages written to the page file in the last minute.

### macOS

- **Footprint** is Activity Monitor's *Memory* column, read from `top`. Its split into **in RAM** and
  **compressed or swapped** comes from `vmmap --summary`. `vmmap` takes about 1.7 s per process, so it runs every
  5 minutes at low priority for processes over 80 MB (at most 45). **Measure now** runs it at once. Root
  processes (WindowServer, for example) cannot be measured.
- **Where the RAM is** and **memory needed** use the exact system-wide figures from `vm_stat`. Needed means
  program memory in RAM, plus compressed or swapped memory at its original size, plus the kernel's wired memory.
  File cache is left out, because macOS drops it as soon as memory is wanted.
- **Memory tight / critical** comes from the kernel's own memory pressure level and from what was written to
  swap in the last minute.

### GPU

- On Windows the card's name and memory size come from DXGI, and its use from the same performance counters
  Task Manager reads (*GPU Adapter Memory*, *GPU Process Memory*, *GPU Engine*), without administrator rights.
  **Dedicated** is memory on the card; **Shared** is RAM the GPU borrows, which Windows allows up to half the RAM
  and which is much slower. An app's figures count memory it shares with another program (a window's picture is
  held by the app and by Desktop Window Manager) in both, so the apps can add up to more than the card holds.
- **GPU load** is the busiest engine, as in Task Manager: an engine's load is the sum over the apps using it.
- **Temperature, power and fan** come from the graphics driver through the same interface Task Manager uses
  (D3DKMT), for any make of card: temperature, power as a share of the card's limit, fan speed in RPM. On NVIDIA
  cards, NVIDIA's management library (`nvml.dll`, installed with its driver) adds watts and the power limit, the
  fan's speed in percent, the temperature at which the card slows itself down, and the core clock.
- **Running hot** from 10 °C under that slow-down temperature (about 90 °C when the driver doesn't say), **too
  hot** at it.
- **Nearly full** from 85% of the card's memory, **full** from 95%: past the end, Windows moves GPU data into the
  RAM and games and AI models slow down.
- On a Mac, Apple GPUs have no memory of their own and work in the RAM, so the panel shows the GPU's load and
  the RAM its driver uses (from `ioreg`); macOS doesn't report GPU memory per app, nor the GPU's temperature or
  power without administrator rights.

### Paging to disk

- **Paging now:** more than 64 MB of memory was written to the page file (or swap) in the last minute.
- **Reading page file / swap:** more than 32 MB was read back from disk in the last minute, so apps are waiting on
  the disk. On Windows this figure (*Pages Input/sec*) also counts programs and files being loaded, so it counts
  as paging only while RAM is short; the chart draws such reads lighter.
- **Paging soon:** on Windows, available RAM is under about 15% of the RAM, under the ~10% where Windows starts
  writing memory to the page file, or falling fast enough to get there within 10 minutes at its pace over the
  last 5 minutes (the panel says how many minutes). On a Mac, the kernel reports memory pressure.
- **Not paging:** none of these; on Windows the panel says how much RAM is left before paging starts.

Swap or page file in use is no sign on its own. A page stays there until its program touches it again, so it can
stay full long after memory came back. RAM Health warns only when the system is writing there *now*, and notes
leftover swap otherwise.

## Settings

Environment variables. On a Mac, the login item and the app also read them from `~/.config/ram-health/env`
(`KEY=value` lines).

| Variable | Default |
|---|---|
| `RAMHEALTH_PORT` | `7789` |
| `RAMHEALTH_STATE` | Windows: `%LOCALAPPDATA%\RAM Health`; macOS: `~/.local/state/ram-health` (the log) |
| `RAMHEALTH_DEBUG` | unset; set it to log every request |

## Safety and privacy

- It listens on the loopback address only (127.0.0.1 and ::1) and answers only a `Host` of localhost.
- It reads memory figures, process names and program paths, and changes nothing on the computer. Its two actions (**Measure
  now** on a Mac, **Restart server**) need a header that another web page cannot send.
- Nothing leaves the computer, and nothing is stored but its log.

## Version

The header shows `v1.1.0 · 3f2a9c1`: the version, then a build id that is a hash of the code, so two copies of the
same version still tell apart. Hover over it to see when the server started. The page code (`web/`) is read from
disk on every request, so a change there needs only a reload, and the page offers one. The server code
(`ramhealth/`) needs a restart, and the page offers **Restart server**.

## Layout

| Path | What it is |
|---|---|
| `ramhealth/server.py` | the HTTP server, the background sampler and the JSON view |
| `ramhealth/model.py` | grouping into apps, the verdict, the swap rate, the last hour (no system calls) |
| `ramhealth/gpu.py` | GPU memory, load, temperature, power and the apps using it, from the platform's figures (no system calls) |
| `ramhealth/windows.py` | Windows figures through ctypes: performance counters, Toolhelp, version info, DXGI, D3DKMT, NVML |
| `ramhealth/mac.py` | macOS figures from `top`, `vm_stat`, `sysctl`, `vmmap` and `ioreg` |
| `web/` | the page: plain HTML, CSS and JavaScript, no build step |
| `ram_health.cmd`, `ram_health.ps1`, `ram_health.pyw` | the Windows launcher |
| `ram_health.sh` | the macOS launcher |
| `electron/main.js`, `package.json` | the Windows desktop app: Electron starts the Python server and shows the page |
| `electron/tray-icon.js` | draws the tray icon with the GPU's watts (a stroke font made into a PNG, no Electron) |
| `scripts/bundle_python.py` | builds the installer's own Python runtime from the Python that runs it |
| `scripts/make-icon.mjs` | draws the app icon from `web/icon.svg` |
| `packaging/` | the Mac app and DMG |

## Tests

```bash
npm test     # python -m unittest, then node --test for the tray icon
```

The tests cover the parts that decide what the page shows: grouping, the verdict, the swap rate, the history,
the GPU figures, the macOS parsers and the Windows naming, segments and pressure. They run on any system.

## License

MIT, see [LICENSE](LICENSE).
