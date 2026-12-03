"""Small helpers: running a command and reading sizes."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass


@dataclass
class Result:
    code: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.code == 0


def run(cmd: list[str], timeout: float = 30) -> Result:
    """Run `cmd` and capture its output. Never raises: a missing program gives 127, a timeout 124."""
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return Result(done.returncode, done.stdout, done.stderr)
    except FileNotFoundError:
        return Result(127, "", f"{cmd[0]}: not found")
    except subprocess.TimeoutExpired:
        return Result(124, "", f"{' '.join(cmd[:3])}: no answer within {timeout:.0f}s")


# Single letters are what macOS `top` and `vmmap` print, in binary units.
_UNITS = {
    "": 1, "b": 1,
    "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4,
    "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "tb": 1000 ** 4,
    "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4,
}


def parse_size(text: str | None) -> int:
    """'1.6G' -> bytes. Unknown text gives 0."""
    if not text:
        return 0
    m = re.match(r"\s*([\d.]+)\s*([a-zA-Z]*)", text)
    if not m:
        return 0
    unit = _UNITS.get(m.group(2).lower())
    return int(float(m.group(1)) * unit) if unit else 0
