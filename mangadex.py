"""
mangadex.py - MangaDex lookups and cover downloads behind the "Covers" tab (no GUI here).

scan_worker matches every folder under a manga root to a MangaDex series (saved matches are
reused); download_worker saves missing covers into each manga's "Covers" folder and never
overwrites an existing file. Both report progress by putting messages on a queue.
"""
from __future__ import annotations

import difflib
import os
import re
import time
import unicodedata

import requests

UUID_PATTERN = r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
API = "https://api.mangadex.org"
RATINGS = ["safe", "suggestive", "erotica", "pornographic"]
COVERS_DIR_NAME = "Covers"

# Cover language codes MangaDex uses. Custom codes outside this list still work.
LANGUAGES = {
    "ja": "Japanese", "en": "English", "ko": "Korean", "zh": "Chinese (Simplified)",
    "zh-hk": "Chinese (Traditional)", "ms": "Malay", "id": "Indonesian", "th": "Thai",
    "vi": "Vietnamese", "tl": "Filipino", "my": "Burmese", "hi": "Hindi", "bn": "Bengali",
    "ta": "Tamil", "es": "Spanish (Spain)", "es-la": "Spanish (Latin America)",
    "pt": "Portuguese (Portugal)", "pt-br": "Portuguese (Brazil)", "fr": "French",
    "de": "German", "it": "Italian", "ru": "Russian", "uk": "Ukrainian", "pl": "Polish",
    "nl": "Dutch", "tr": "Turkish", "ar": "Arabic", "fa": "Persian", "he": "Hebrew",
    "cs": "Czech", "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian", "bg": "Bulgarian",
    "el": "Greek", "hr": "Croatian", "sr": "Serbian", "lt": "Lithuanian", "sv": "Swedish",
    "da": "Danish", "no": "Norwegian", "fi": "Finnish", "ca": "Catalan", "mn": "Mongolian",
    "kk": "Kazakh", "ka": "Georgian", "la": "Latin",
}


def parse_locales(text):
    """'JA, en zh-hk' -> (['ja', 'en', 'zh-hk'], bad_entries)."""
    codes, bad = [], []
    for c in re.split(r"[,;\s]+", text.strip().lower()):
        if not c:
            continue
        if not re.fullmatch(r"[a-z]{2,3}(-[a-z]{2,4})?", c):
            bad.append(c)
        elif c not in codes:
            codes.append(c)
    return codes, bad


def norm(s):
    """Lowercase, keep only letters/numbers, so symbols and Windows-swapped characters don't matter."""
    s = unicodedata.normalize("NFKC", s).casefold()
    return "".join(c for c in s if c.isalnum())


def search_query(name):
    q = re.sub(r"[^\w\s]|_", " ", unicodedata.normalize("NFKC", name))
    return re.sub(r"\s+", " ", q).strip()


def is_hidden(path, name):
    if name.startswith("."):
        return True
    try:
        return bool(os.stat(path).st_file_attributes & 2)
    except (AttributeError, OSError):
        return False


def api_get(url, params=None, tries=4):
    for _ in range(tries):
        try:
            r = requests.get(url, params=params, headers={"accept": "application/json"}, timeout=15)
        except requests.exceptions.RequestException:
            time.sleep(2)
            continue
        if r.status_code == 429:
            time.sleep(3)
            continue
        return r
    return None


def pick_title(attrs):
    t = attrs.get("title") or {}
    if "en" in t:
        return t["en"]
    return next(iter(t.values()), "(untitled)")


def all_titles(attrs):
    titles = list((attrs.get("title") or {}).values())
    for alt in attrs.get("altTitles") or []:
        titles.extend(alt.values())
    return titles


def search_manga(folder_name):
    """Returns (status, picked, candidates, note).
    status: 'matched' | 'uncertain' | 'notfound'. picked = (id, title) or None.
    candidates = list of (id, title)."""
    target = norm(folder_name)
    results = None
    for query in (folder_name, search_query(folder_name)):
        if not query:
            continue
        r = api_get(f"{API}/manga", params={"title": query, "limit": 10, "contentRating[]": RATINGS})
        if r is None:
            return "notfound", None, [], "search failed (network)"
        if r.status_code != 200:
            return "notfound", None, [], f"search failed (server error {r.status_code})"
        results = r.json().get("data", [])
        if results:
            break
        time.sleep(0.25)

    if not results:
        return "notfound", None, [], ""

    all_cands = [(m["id"], pick_title(m["attributes"])) for m in results]

    exact = [m for m in results if target and target in {norm(t) for t in all_titles(m["attributes"])}]
    if len(exact) == 1:
        m = exact[0]
        return "matched", (m["id"], pick_title(m["attributes"])), all_cands, ""
    if len(exact) > 1:
        return "uncertain", None, [(m["id"], pick_title(m["attributes"])) for m in exact], "several exact matches"

    fuzzy = []
    for m in results:
        best = max((difflib.SequenceMatcher(None, target, norm(t)).ratio() for t in all_titles(m["attributes"])), default=0)
        if best >= 0.75:
            fuzzy.append((best, m))
    if fuzzy:
        fuzzy.sort(key=lambda x: -x[0])
        return "uncertain", None, [(m["id"], pick_title(m["attributes"])) for _, m in fuzzy], "close matches only"

    return "notfound", None, all_cands, ""


def fetch_manga_title(manga_id):
    r = api_get(f"{API}/manga/{manga_id}")
    if r is None or r.status_code != 200:
        return None
    return pick_title(r.json()["data"]["attributes"])


# ---------------------------------------------------------------- workers

def scan_worker(root, saved, cached, research, q, cancel):
    try:
        names = sorted(os.listdir(root), key=str.lower)
    except OSError as e:
        q.put(("scan_error", str(e)))
        return
    folders = []
    for n in names:
        p = os.path.join(root, n)
        if os.path.isdir(p) and not is_hidden(p, n):
            folders.append(n)

    q.put(("scan_total", len(folders)))

    # Folders with a saved match are filled in instantly, no searching.
    saved_folders = [n for n in folders if n in saved]
    rest = [n for n in folders if n not in saved]
    # Folders that were uncertain / not found last time are also reused, unless re-search is ticked.
    cached_folders = [] if research else [n for n in rest if n in cached]
    cached_set = set(cached_folders)
    new_folders = [n for n in rest if n not in cached_set]

    for name in saved_folders:
        s = saved[name]
        q.put(("row", name, "saved", s["id"], s["title"], [], ""))
    for name in cached_folders:
        c = cached[name]
        q.put(("row", name, c.get("status", "notfound"), None, "",
               [tuple(x) for x in c.get("cands", [])], c.get("note", "")))
    q.put(("scan_saved", len(saved_folders), len(cached_folders), len(new_folders)))

    # Only folders never seen before (or all unresolved ones, if re-search is ticked) are searched.
    for i, name in enumerate(new_folders, len(saved_folders) + len(cached_folders) + 1):
        if cancel.is_set():
            break
        q.put(("scan_progress", i, name))
        status, picked, cands, note = search_manga(name)
        pid, ptitle = picked if picked else (None, "")
        q.put(("row", name, status, pid, ptitle, cands, note))
        time.sleep(0.25)
    q.put(("scan_done",))


def write_new_file(covers_dir, name, data):
    """Write a cover without ever overwriting. Returns True if written, False if it already existed.
    Retries on PermissionError, which Windows raises when antivirus, the search indexer or Explorer
    briefly locks a just-created folder or file."""
    target = os.path.join(covers_dir, name)
    part = target + ".part"
    last = None
    for attempt in range(6):
        try:
            os.makedirs(covers_dir, exist_ok=True)
            if os.path.exists(target):
                return False
            with open(part, "wb") as f:
                f.write(data)
            if os.path.exists(target):
                os.remove(part)
                return False
            os.rename(part, target)
            return True
        except PermissionError as e:
            last = e
            time.sleep(1 + attempt)
    raise last


def availability_worker(manga_ids, q, cancel):
    """Counts which cover languages exist for these manga.
    Puts ("avail_done", {code: (covers, manga_count)}, error_text) on the queue."""
    covers, mangas, error = {}, {}, ""
    ids = list(dict.fromkeys(manga_ids))
    for start in range(0, len(ids), 20):
        offset, total = 0, 1
        while offset < total and not cancel.is_set():
            r = api_get(f"{API}/cover", params={"limit": 100, "manga[]": ids[start:start + 20],
                                                "offset": offset})
            if r is None or r.status_code != 200:
                error = "network error" if r is None else f"server error {r.status_code}"
                break
            res = r.json()
            offset = res["offset"] + res["limit"]
            total = res["total"]
            for cover in res["data"]:
                loc = (cover["attributes"].get("locale") or "unknown").lower()
                covers[loc] = covers.get(loc, 0) + 1
                mid = next((x["id"] for x in cover.get("relationships", [])
                            if x["type"] == "manga"), None)
                mangas.setdefault(loc, set()).add(mid)
            time.sleep(0.25)
        if error or cancel.is_set():
            break
        q.put(("avail_progress", min(start + 20, len(ids)), len(ids)))
    q.put(("avail_done", {k: (v, len(mangas[k])) for k, v in covers.items()}, error))


def download_covers(manga_id, folder_path, locales, q, cancel):
    covers_dir = os.path.join(folder_path, COVERS_DIR_NAME)
    try:
        existing = {n.lower() for n in os.listdir(covers_dir)}
    except OSError:
        existing = set()
    claimed = set()
    ok = skipped = err = 0
    offset, total = 0, 1

    while offset < total and not cancel.is_set():
        params = {"limit": 100, "manga[]": manga_id, "order[volume]": "asc", "offset": offset}
        if locales:
            params["locales[]"] = locales
        r = api_get(f"{API}/cover", params=params)
        if r is None:
            q.put(("err", "cover list  -  network error"))
            err += 1
            break
        if r.status_code != 200:
            q.put(("err", f"cover list  -  server error {r.status_code}"))
            err += 1
            break
        res = r.json()
        offset = res["offset"] + res["limit"]
        total = res["total"]

        for cover in res["data"]:
            if cancel.is_set():
                break
            if cover["type"] != "cover_art":
                continue
            attrs = cover["attributes"]
            loc = (attrs.get("locale") or "unknown").upper()
            ext = attrs["fileName"].split(".")[-1]
            vol_raw = attrs.get("volume")
            volume = str(vol_raw).zfill(2) if vol_raw is not None else "NA"
            name = f"Volume {volume} [{loc}].{ext}"
            if name.lower() in claimed:
                name = f"Volume {volume} [{loc}] ({cover['id'][:8]}).{ext}"
            claimed.add(name.lower())

            if name.lower() in existing:
                skipped += 1
                q.put(("skipped", name))
                continue

            q.put(("file", name))
            url = f"https://mangadex.org/covers/{manga_id}/{attrs['fileName']}"
            reason, saved = "", False
            for _ in range(3):
                try:
                    img = requests.get(url, timeout=15)
                except requests.exceptions.RequestException as e:
                    reason = str(e)
                    time.sleep(2)
                    continue
                if img.status_code != 200 or not img.content:
                    reason = f"server error {img.status_code}"
                    time.sleep(2)
                    continue
                try:
                    if write_new_file(covers_dir, name, img.content):
                        ok += 1
                    else:
                        skipped += 1
                    saved = True
                except OSError as e:
                    reason = f"could not save file: {e}"
                break
            if not saved:
                err += 1
                q.put(("err", f"{name}  -  failed ({reason})"))
            time.sleep(0.25)
    return ok, skipped, err


def download_worker(jobs, locales, q, cancel):
    """jobs: list of (folder_name, folder_path, manga_id); locales: list of codes, None = all."""
    q.put(("dl_total", len(jobs)))
    for i, (name, path, mid) in enumerate(jobs, 1):
        if cancel.is_set():
            break
        q.put(("folder_start", name, i))
        ok, skipped, err = download_covers(mid, path, locales, q, cancel)
        q.put(("folder_done", name, ok, skipped, err))
    q.put(("dl_done", cancel.is_set()))
