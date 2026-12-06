"""Terminal colour helpers."""
from __future__ import annotations

import os
import sys

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
if os.name == "nt" and _COLOR:
    os.system("")  # enables ANSI colours in Windows 10+ consoles


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def color_diff(diff: str) -> str:
    out = []
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            out.append(c(line, "32"))
        elif line.startswith("-") and not line.startswith("---"):
            out.append(c(line, "31"))
        elif line.startswith("@@"):
            out.append(c(line, "36"))
        else:
            out.append(line)
    return "\n".join(out)
