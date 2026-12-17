"""model.py - what the editor knows about one page, and how suspect pages are flagged."""
from __future__ import annotations

import os
from statistics import median


FLAG_ORDER = ["Duplicate", "Blank", "Small", "Odd size", "Spread"]
SUSPECT_FLAGS = {"Duplicate", "Blank", "Small", "Odd size"}
IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.jfif', '.gif', '.bmp', '.tiff', '.tif', '.webp', '.avif')


class Page:
    _next = 0

    def __init__(self, name, path):
        Page._next += 1
        self.uid = Page._next
        self.name, self.path = name, path
        self.mtime, self.size = 0.0, 0
        self.w = self.h = None
        self.std = None
        self.hash = None
        self.analyzed = False
        self.flags = []
        self.selected = False
        self.refresh_stat()

    def refresh_stat(self):
        try:
            st = os.stat(self.path)
            self.mtime, self.size = st.st_mtime, st.st_size
        except OSError:
            pass


def fmt_size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1048576:.1f} MB"


def is_suspect(page) -> bool:
    return any(f in SUSPECT_FLAGS for f in page.flags)


def recompute_flags(pages) -> None:
    """Flag blank, tiny, odd-sized, spread and duplicate pages (needs analysed pages)."""
    done = [p for p in pages if p.analyzed and p.w]
    for p in pages:
        p.flags = []
    if not done:
        return
    med_size = median(p.size for p in done)
    portrait = [p.w for p in done if p.w <= p.h * 1.05]
    med_w = median(portrait or [p.w for p in done])
    seen = []
    for p in pages:
        if not (p.analyzed and p.w):
            continue
        fl = []
        blank = p.std is not None and p.std < 6
        if blank:
            fl.append("Blank")
        if p.w > p.h * 1.05:
            fl.append("Spread")
        elif med_w and abs(p.w - med_w) / med_w > 0.25:
            fl.append("Odd size")
        if len(done) >= 6 and med_size and p.size < 0.2 * med_size and not blank:
            fl.append("Small")
        if p.hash is not None and not blank:
            if any(bin(p.hash ^ h).count("1") <= 2 for h in seen):
                fl.append("Duplicate")
            seen.append(p.hash)
        p.flags = fl
