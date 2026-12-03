"""Build build/python: a private Python runtime for the desktop app's installer, made from the Python that runs
this script, laid out as python.org's "embeddable" package is:

- python.exe, pythonw.exe, their DLLs and the C extension modules (.pyd) side by side;
- the standard library compiled into pythonXY.zip, without tests, IDLE, Tk and installed packages;
- pythonXY._pth, which makes this Python ignore PYTHONPATH, the registry and any other Python on the PC.

RAM Health uses only the standard library, so nothing else is needed. Python's licence goes with it.
Run by `npm run dist`; Windows only.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "build" / "python"
SRC = Path(sys.base_prefix)
VER = f"{sys.version_info.major}{sys.version_info.minor}"

ROOT_FILES = ["python.exe", "pythonw.exe", "python3.dll", f"python{VER}.dll", "vcruntime140.dll",
              "vcruntime140_1.dll", "LICENSE.txt"]
# C extensions and DLLs not needed: tests, Tk, and the icons and catalogue of the installer
SKIP_DLLS = ("_test", "_ctypes_test", "_tkinter", "tcl", "tk", "py.ico", "pyc.ico", "pyd.ico", "python_lib.cat")
SKIP_LIB = {"test", "idlelib", "tkinter", "turtledemo", "site-packages", "ensurepip", "venv", "__pycache__",
            "pydoc_data", "lib2to3"}


def lib_filter(path: str) -> bool:
    return not (set(Path(path).parts) & SKIP_LIB)


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("bundle_python.py builds the Windows runtime; run it on Windows.")
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    for name in ROOT_FILES:
        if (SRC / name).exists():
            shutil.copy2(SRC / name, OUT / name)
    for f in sorted((SRC / "DLLs").iterdir()):
        if f.is_file() and not f.name.lower().startswith(SKIP_DLLS):
            shutil.copy2(f, OUT / f.name)
    with zipfile.PyZipFile(OUT / f"python{VER}.zip", "w", compression=zipfile.ZIP_DEFLATED, optimize=0) as z:
        # writepy on a plain folder adds only its modules, so each package is added on its own (recursively)
        for item in sorted((SRC / "Lib").iterdir()):
            if item.name in SKIP_LIB:
                continue
            if (item.is_file() and item.suffix == ".py") or (item.is_dir() and (item / "__init__.py").exists()):
                z.writepy(str(item), filterfunc=lib_filter)
    (OUT / f"python{VER}._pth").write_text(f"python{VER}.zip\n.\n", encoding="ascii")

    # the runtime must start on its own, find RAM Health's imports, and see no other Python
    check = ("import sys, json, http.server, concurrent.futures, ctypes, socket, subprocess, winreg; "
             f"sys.path.insert(0, {str(ROOT)!r}); import ramhealth.server, ramhealth.windows; "
             "print(json.dumps(sys.path))")
    done = subprocess.run([str(OUT / "python.exe"), "-B", "-c", check], capture_output=True, text=True,
                          env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows")})
    if done.returncode != 0:
        raise SystemExit(f"The bundled Python failed its check:\n{done.stderr}")
    if str(SRC).lower() in done.stdout.lower():
        raise SystemExit(f"The bundled Python still reads {SRC}: {done.stdout}")
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"Python {sys.version.split()[0]} bundled into {OUT} ({size / 1024 ** 2:.1f} MB)")


if __name__ == "__main__":
    main()
