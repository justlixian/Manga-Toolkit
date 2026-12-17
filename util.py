"""Small helpers shared by several tabs."""
from __future__ import annotations

import os
import re
import subprocess
import sys


def natural_key(text: str) -> list:
    """Sort key so that "Chapter 2" comes before "Chapter 10"."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def open_path(path: str) -> None:
    """Open a file or folder with the system's default program."""
    try:
        if hasattr(os, "startfile"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:  # noqa: BLE001
        pass
