"""safezip.py - write a .cbz without touching the original until the new file has been checked.

    with atomic_zip(path) as job:
        with zipfile.ZipFile(job.path, "w") as z:
            z.writestr(name, data)
            job.expect.add(name)           # optional: entries the new archive must contain

The new archive is built in a hidden temp file in the same folder. When the block ends it is checked
(opens, has exactly the entries in job.expect, and with full=True every CRC passes), then swapped over
the original in one step. If anything goes wrong the temp file is deleted and the original is exactly as
it was.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import time
import zipfile
from collections import Counter

REPLACE_ATTEMPTS = 6
REPLACE_DELAY = 0.5            # seconds between tries when another program has the file open
SPACE_MARGIN = 1024 * 1024


class SafeWriteError(OSError):
    """The original file was left untouched; the message says why."""


class Job:
    def __init__(self, path: str):
        self.path = path               # where to build the new archive
        self.expect: list = []         # entry names the finished archive must hold (empty: don't check)


def check_space(folder: str, needed: int) -> None:
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return                                   # can't tell, let the write try
    if free < needed + SPACE_MARGIN:
        raise SafeWriteError(f"Not enough free disk space in {folder} "
                             f"(need about {needed // (1024 * 1024) + 1} MB, "
                             f"{free // (1024 * 1024)} MB free).")


def verify(path: str, expect=None, full: bool = False) -> None:
    """Raise SafeWriteError unless `path` is a readable zip with the expected entries."""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if expect and Counter(names) != Counter(expect):
                raise SafeWriteError(f"New archive has {len(names)} entries, expected {len(expect)}.")
            if full:
                bad = z.testzip()
                if bad is not None:
                    raise SafeWriteError(f"New archive failed its CRC check at {bad}.")
    except zipfile.BadZipFile as e:
        raise SafeWriteError(f"New archive is unreadable: {e}") from e


def replace(tmp: str, final: str) -> None:
    """os.replace, retrying while another program (a reader, a sync client) holds the file open."""
    last = None
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, final)
            return
        except PermissionError as e:
            last = e
            if attempt < REPLACE_ATTEMPTS - 1:
                time.sleep(REPLACE_DELAY)
    raise SafeWriteError(f"{os.path.basename(final)} is in use by another program and could not be "
                         f"replaced. Close it and try again.") from last


@contextlib.contextmanager
def atomic_zip(final: str, needed: int | None = None, full: bool = True):
    """Yield a Job whose .path is a temp file; on a clean exit verify it and swap it over `final`.

    needed: bytes the new archive will roughly take (default: the size of the file being replaced).
    full:   also run a CRC check over every entry (slower; use it whenever data was re-written)."""
    folder = os.path.dirname(os.path.abspath(final))
    if needed is None:
        needed = os.path.getsize(final) if os.path.exists(final) else 0
    check_space(folder, needed)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix="." + os.path.basename(final) + ".", suffix=".tmp")
    os.close(fd)
    job = Job(tmp)
    try:
        yield job
        verify(tmp, job.expect or None, full)
        if os.path.exists(final):
            with contextlib.suppress(OSError):
                shutil.copymode(final, tmp)
        replace(tmp, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def backup(path: str, suffix: str = ".bak") -> None:
    """Copy `path` to `path + suffix` so a half-finished copy never replaces an older backup."""
    check_space(os.path.dirname(os.path.abspath(path)), os.path.getsize(path))
    tmp = path + suffix + ".tmp"
    try:
        shutil.copy2(path, tmp)
        replace(tmp, path + suffix)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
