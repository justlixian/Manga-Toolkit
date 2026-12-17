"""Where things live on disk, and the one config file the whole app shares.

Everything sits next to the exe (or next to the scripts). If that folder is read-only the
app falls back to %APPDATA%\\MangaToolkit instead.
"""
from __future__ import annotations

import json
import os
import sys
import time

DEFAULT_ROOT = r"E:\E-Books\Manga"

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def resource_path(name: str) -> str:
    """Bundled read-only resource (icon.ico), inside the exe or next to the scripts."""
    return os.path.join(getattr(sys, "_MEIPASS", BASE_DIR), name)


def _data_dir() -> str:
    try:
        probe = os.path.join(BASE_DIR, ".write_test")
        with open(probe, "w") as f:
            f.write("")
        os.remove(probe)
        return BASE_DIR
    except OSError:
        d = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "MangaToolkit")
        os.makedirs(d, exist_ok=True)
        return d


DATA_DIR = _data_dir()
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
MATCHES_FILE = os.path.join(DATA_DIR, "matches.json")
UNRESOLVED_FILE = os.path.join(DATA_DIR, "unresolved.json")
ERROR_LOG = os.path.join(DATA_DIR, "error.log")


def load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save_json(path: str, data) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def load_config() -> dict:
    """config.json, topped up with the old Chapter Tool settings for anything it lacks.

    The old Cover Sync config.json is read as it is: its manga "root" becomes the shared
    parent folder, and the old %APPDATA%\\ChapterTool settings fill in the rename options.
    """
    legacy = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                          "ChapterTool", "settings.json")
    data: dict = {}
    old = load_json(legacy, {})
    if isinstance(old, dict):
        data.update(old)
    cur = load_json(CONFIG_FILE, {})
    if isinstance(cur, dict):
        if cur.get("root") and not cur.get("folder"):
            data.pop("folder", None)
        data.update(cur)
    return data


def save_config(data: dict) -> None:
    save_json(CONFIG_FILE, data)


def log_error(text: str) -> None:
    try:
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S]\n") + text + "\n")
    except OSError:
        pass
