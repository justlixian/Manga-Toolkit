"""log.py - cbz_metadata.log next to the exe (same file name the standalone tool used)."""
from __future__ import annotations

import logging
import os

from settings import DATA_DIR

log = logging.getLogger("cbzmeta")
if not log.handlers:
    log.setLevel(logging.INFO)
    try:
        _h = logging.FileHandler(os.path.join(DATA_DIR, "cbz_metadata.log"), encoding="utf-8")
        _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s:%(message)s"))
        log.addHandler(_h)
    except OSError:
        log.addHandler(logging.NullHandler())
    log.propagate = False
