"""
chapterlib.py - the chapter logic behind the "Rename & Merge" and "Find Missing" tabs.
No GUI in here: workers report progress by putting messages on a queue.

RENAME & MERGE
- Every .cbz is renamed to "<word> N.cbz" (volume numbers are ignored). The word is "Chapter" by
  default; "Issue" (comics) or any other word can be chosen, and leading zeros are dropped
  (Chapter 01 -> Issue 1).
- Optional: the <Title> inside ComicInfo.xml gets the same treatment ("Chapter 01" -> "Issue 1").
- Optional: split chapters N.1 to N.<max> are merged into one cbz first
  (only an unbroken run starting at .1). Images are renamed 001, 002, ...
  across the parts, image data and ComicInfo.xml are copied untouched.
- Run a preview first, then apply exactly that. Cancel is safe: a merge in progress is
  rolled back and the originals stay.

FIND MISSING
- Every folder that directly contains .cbz files is treated as a series. Reports the chapter
  numbers missing between the first and the highest. Decimal chapters (4.5) are ignored,
  "Oneshot" folders are skipped.
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import threading
import zipfile
from functools import lru_cache
from pathlib import Path

import safezip
from util import natural_key

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".jxl", ".tif", ".tiff"}
DEFAULT_MAX_PART = 4          # merge .1 up to .4 by default
MAX_PART_LIMIT = 20
IGNORED_FOLDERS = {"covers", "comicinfo"}

VOLUME_RE = re.compile(
    r"(?<![A-Za-z])(?:volumes?|vol|v)\.?[\s_.-]*\d+(?:\.\d+)?(?![A-Za-z])",
    re.IGNORECASE,
)
DEFAULT_WORD = "Chapter"
KNOWN_WORDS = ("Chapter", "Issue")      # label words recognised in names and titles
NUMBER = r"(\d+(?:\.\d+)?)"
CHAPTER_RES = [
    re.compile(r"(?:chapter|ch(?:apter)?|issue)[_.\s-]*" + NUMBER, re.IGNORECASE),
    re.compile(r"[_\s-](\d{2,4}(?:\.\d+)?)(?:[_\s-]|$)"),
    re.compile(r"(\d+(?:\.\d+)?)"),
]
TITLE_RE = re.compile(r"<Title>(.*?)</Title>", re.DOTALL | re.IGNORECASE)


def clean_word(word: str | None) -> str:
    """The naming word, reduced to characters that are safe in a file name."""
    w = re.sub(r"[^\w .\-]", "", (word or "").strip()).strip(" .")
    return w or DEFAULT_WORD


def word_names(word: str) -> list[str]:
    """['Chapter', 'Issue'] plus the custom word, if it is a different one."""
    names = list(KNOWN_WORDS)
    if word.lower() not in (n.lower() for n in names):
        names.append(word)
    return names


@lru_cache(maxsize=16)
def _strict_re(word: str):
    alt = "|".join(re.escape(n) for n in word_names(word))
    return re.compile(rf"(?:{alt})[\s_\-]*" + NUMBER, re.IGNORECASE)


@lru_cache(maxsize=16)
def _word_re(word: str):
    return re.compile(rf"{re.escape(word)}[_.\s-]*" + NUMBER, re.IGNORECASE)


# ---------------------------------------------------------------- reporting / control
# kinds: "folder" (header), "ok", "problem", "skipped", "progress"

_sink = None
_prog = {"done": 0, "total": 0}
CANCEL = threading.Event()        # cancels a rename/merge run
SCAN_STOP = threading.Event()     # stops a missing-chapter scan


class Cancelled(Exception):
    pass


def check_cancel() -> None:
    if CANCEL.is_set():
        raise Cancelled()


def emit(kind: str, lines) -> None:
    if _sink is not None:
        _sink(kind, lines)


def advance(n: int = 1) -> None:
    _prog["done"] += n
    emit("progress", (_prog["done"], _prog["total"]))


# ---------------------------------------------------------------- helpers

def parse_chapter(filename: str, word: str = DEFAULT_WORD):
    """(whole, fraction) with fraction = literal decimal digits or "" ; None if no number."""
    stem = VOLUME_RE.sub(" ", os.path.splitext(filename)[0])
    custom = [] if word.lower() in (n.lower() for n in KNOWN_WORDS) else [_word_re(word)]
    for rx in custom + CHAPTER_RES:
        m = rx.search(stem)
        if m:
            whole, _, frac = m.group(1).partition(".")
            if frac.strip("0") == "":
                frac = ""
            return int(whole), frac
    return None


def parse_chapter_strict(filename: str, word: str = DEFAULT_WORD):
    """Only accepts names with 'Chapter', 'Issue' (or the chosen word) followed by a number."""
    m = _strict_re(word).search(os.path.splitext(filename)[0])
    if not m:
        return None
    whole, _, frac = m.group(1).partition(".")
    if frac.strip("0") == "":
        frac = ""
    return int(whole), frac


def normalize_title(text: str, word: str) -> str:
    """'Chapter 01' -> 'Issue 1': swap the label word and drop leading zeros of its number.
    Only a label directly followed by a number is touched ('Chapter With Bob' stays)."""
    alt = "|".join(re.escape(n) for n in word_names(word))
    pat = re.compile(rf"\b(?:{alt})(\s+)0*(\d)", re.IGNORECASE)
    return pat.sub(lambda m: f"{word}{m.group(1)}{m.group(2)}", text)


def fix_title_bytes(data: bytes, word: str):
    """(new_bytes, old_title, new_title) for a ComicInfo.xml, or None if nothing changes."""
    bom = data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    m = TITLE_RE.search(text)
    if not m:
        return None
    old = m.group(1)
    new = normalize_title(old, word)
    if new == old:
        return None
    out = (text[:m.start(1)] + new + text[m.end(1):]).encode("utf-8")
    return (b"\xef\xbb\xbf" + out if bom else out), old, new


def fix_title_in_cbz(path: str, word: str, dry_run: bool):
    """Fix <Title> in the cbz's ComicInfo.xml. Returns (old, new) or None when unchanged.
    The archive is rewritten to a temp file, verified, then swapped in (originals are safe)."""
    tmp = path + ".tmp"
    with zipfile.ZipFile(path) as zin:
        info = find_comicinfo(zin)
        if info is None:
            return None
        result = fix_title_bytes(zin.read(info), word)
        if result is None:
            return None
        new_bytes, old, new = result
        if dry_run:
            return old, new
        try:
            with zipfile.ZipFile(tmp, "w") as zout:
                for item in zin.infolist():
                    if item.filename == info.filename:
                        zout.writestr(item.filename, new_bytes, compress_type=zipfile.ZIP_DEFLATED)
                    else:
                        zout.writestr(item, zin.read(item.filename), compress_type=item.compress_type)
        except Exception:
            remove_quiet(tmp)
            raise
    with zipfile.ZipFile(tmp) as z:
        if z.testzip() is not None:
            remove_quiet(tmp)
            raise RuntimeError("new archive failed verification")
    safezip.replace(tmp, path)
    return old, new


def label(ch) -> str:
    whole, frac = ch
    return f"{whole}.{frac}" if frac else str(whole)


def list_images(zf: zipfile.ZipFile):
    images = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = info.filename.replace("\\", "/").split("/")
        base = parts[-1]
        if parts[0] == "__MACOSX" or base.startswith("._"):
            continue
        if os.path.splitext(base)[1].lower() in IMAGE_EXTS:
            images.append(info)
    images.sort(key=lambda i: natural_key(i.filename))
    return images


def find_comicinfo(zf: zipfile.ZipFile):
    for info in zf.infolist():
        if not info.is_dir() and info.filename.replace("\\", "/").split("/")[-1].lower() == "comicinfo.xml":
            return info
    return None


def occupied(path: str, source: str | None = None) -> bool:
    if not os.path.exists(path):
        return False
    if source is not None:
        try:
            if os.path.samefile(path, source):
                return False
        except OSError:
            pass
    return True


def remove_quiet(path: str) -> None:
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def format_ranges(numbers: list[int]) -> str:
    """[2, 5, 6, 7, 12] -> '2, 5-7, 12'"""
    parts = []
    start = prev = numbers[0]
    for n in numbers[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    parts.append(str(start) if start == prev else f"{start}-{prev}")
    return ", ".join(parts)


# ---------------------------------------------------------------- merging

def merge_parts(folder: str, part_names: list[str], out_name: str,
                dry_run: bool, keep: bool, word: str = DEFAULT_WORD, fix_title: bool = False) -> bool:
    paths = [os.path.join(folder, n) for n in part_names]
    counts: list[int] = []
    sizes: list[int] = []
    comicinfo_src: str | None = None

    try:
        for p in paths:
            with zipfile.ZipFile(p) as zf:
                imgs = list_images(zf)
                counts.append(len(imgs))
                sizes.append(sum(i.file_size for i in imgs))
                if comicinfo_src is None and find_comicinfo(zf) is not None:
                    comicinfo_src = p
    except (zipfile.BadZipFile, OSError) as e:
        emit("problem", [f"Could not read parts, nothing changed (-> {out_name})",
                         *part_names, f"Reason: {e}"])
        return False

    total = sum(counts)
    if total == 0:
        emit("problem", [f"No images found in the parts, not merged (-> {out_name})", *part_names])
        return False

    head = f"{'WOULD MERGE' if dry_run else 'MERGED'} {total} images -> {out_name}"
    detail = [f"{n}  ({c} images)" for n, c in zip(part_names, counts)]
    ci_bytes = None
    if comicinfo_src:
        detail.append(f"ComicInfo.xml from {os.path.basename(comicinfo_src)}")
        with zipfile.ZipFile(comicinfo_src) as zf:
            ci_info = find_comicinfo(zf)
            ci_bytes = zf.read(ci_info)
        if fix_title:
            fixed = fix_title_bytes(ci_bytes, word)
            if fixed:
                ci_bytes = fixed[0]
                detail.append(f"title: {fixed[1]}  ->  {fixed[2]}")

    if dry_run:
        emit("ok", [head, *detail])
        return True

    width = max(3, len(str(total)))
    out_path = os.path.join(folder, out_name)
    tmp_path = out_path + ".part"

    try:
        n = 0
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as zout:
            for p in paths:
                with zipfile.ZipFile(p) as zf:
                    for info in list_images(zf):
                        check_cancel()
                        n += 1
                        ext = os.path.splitext(info.filename)[1]
                        zi = zipfile.ZipInfo(f"{n:0{width}d}{ext}", date_time=info.date_time)
                        zi.compress_type = zipfile.ZIP_STORED
                        zi.external_attr = 0o644 << 16
                        zi.file_size = info.file_size
                        with zf.open(info) as src, zout.open(zi, "w") as dst:
                            shutil.copyfileobj(src, dst, 1024 * 1024)

            if comicinfo_src:
                with zipfile.ZipFile(comicinfo_src) as zf:
                    ci = find_comicinfo(zf)
                    zi = zipfile.ZipInfo(
                        ci.filename.replace("\\", "/").split("/")[-1],
                        date_time=ci.date_time,
                    )
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    zout.writestr(zi, ci_bytes)

        with zipfile.ZipFile(tmp_path) as zv:
            bad = zv.testzip()
            merged_imgs = [i for i in zv.infolist()
                           if os.path.splitext(i.filename)[1].lower() in IMAGE_EXTS]
            ok = (
                bad is None
                and len(merged_imgs) == total
                and sum(i.file_size for i in merged_imgs) == sum(sizes)
            )
            if comicinfo_src:
                ok = ok and find_comicinfo(zv) is not None
        if not ok:
            raise RuntimeError("verification failed (image count/size mismatch)")

        safezip.replace(tmp_path, out_path)
    except Cancelled:
        remove_quiet(tmp_path)
        emit("skipped", [f"Cancelled during merge, originals untouched (-> {out_name})", *part_names])
        raise
    except Exception as e:  # noqa: BLE001
        emit("problem", [f"Merge failed, originals left untouched (-> {out_name})",
                         *part_names, f"Reason: {e}"])
        remove_quiet(tmp_path)
        return False

    if keep:
        detail.append("Originals kept")
    else:
        for p in paths:
            try:
                os.remove(p)
            except OSError as e:
                emit("problem", [f"Merged OK but could not delete {os.path.basename(p)}", f"Reason: {e}"])
    emit("ok", [head, *detail])
    return True


# ---------------------------------------------------------------- per folder

def process_folder(root: str, names: list[str], dry_run: bool, merge: bool,
                   keep: bool, max_part: int, stats: dict, word: str = DEFAULT_WORD,
                   fix_title: bool = False) -> None:
    found: dict = {}
    for name in names:
        ch = parse_chapter(name, word)
        if ch is None:
            emit("skipped", [f"No chapter number found: {name}"])
            stats["skipped"] += 1
            advance(1)
            continue
        found.setdefault(ch, []).append(name)

    unique: dict = {}
    for ch, files in found.items():
        if len(files) > 1:
            emit("problem", [f"Several files are chapter {label(ch)}, all skipped", *files])
            stats["problems"] += len(files)
            advance(len(files))
        else:
            unique[ch] = files[0]

    wholes = {w for (w, f) in found if f == ""}
    consumed: set = set()
    merge_fracs = tuple(str(i) for i in range(1, max_part + 1))

    # ---- merges
    for whole in (sorted({w for (w, _) in unique}) if merge else []):
        chain = []
        for frac in merge_fracs:
            if (whole, frac) in unique:
                chain.append((whole, frac))
            else:
                break
        if len(chain) < 2:
            continue

        check_cancel()
        consumed.update(chain)
        part_names = [unique[c] for c in chain]

        plain = f"{word} {whole}.cbz"
        if whole not in wholes and not os.path.exists(os.path.join(root, plain)):
            out_name = plain
        else:
            out_name = f"{word} {whole}-merged.cbz"
        if os.path.exists(os.path.join(root, out_name)):
            emit("problem", [f"{out_name} already exists, chapter {whole} not merged", *part_names])
            stats["problems"] += len(part_names)
            advance(len(part_names))
            continue

        if merge_parts(root, part_names, out_name, dry_run, keep, word, fix_title):
            stats["merged_groups"] += 1
            stats["merged_files"] += len(part_names)
        else:
            stats["problems"] += 1
        advance(len(part_names))

    # ---- plain renames
    for ch in sorted(unique):
        if ch in consumed:
            continue
        check_cancel()
        advance(1)
        name = unique[ch]
        new_name = f"{word} {label(ch)}.cbz"
        old_path = os.path.join(root, name)
        new_path = os.path.join(root, new_name)
        rename_needed = name != new_name

        if rename_needed and occupied(new_path, old_path):
            emit("problem", ["Target already exists, not renamed", f"from: {name}", f"to:   {new_name}"])
            stats["problems"] += 1
            continue

        title = None
        if fix_title:
            try:
                title = fix_title_in_cbz(old_path, word, dry_run)
            except Exception as e:  # noqa: BLE001
                emit("problem", [f"Could not update the title in {name}", f"Reason: {e}"])
                stats["problems"] += 1
                continue

        if not rename_needed and not title:
            emit("skipped", [f"Already correct: {name}"])
            stats["skipped"] += 1
            continue

        extra = [f"title: {title[0]}  ->  {title[1]}"] if title else []
        if title:
            stats["titles"] += 1
        if not rename_needed:
            emit("ok", [f"{'WOULD UPDATE TITLE' if dry_run else 'UPDATED TITLE'}  {name}", *extra])
            continue

        if dry_run:
            emit("ok", [f"WOULD RENAME  {name}  ->  {new_name}", *extra])
            stats["renamed"] += 1
        else:
            try:
                os.rename(old_path, new_path)
                emit("ok", [f"RENAMED  {name}  ->  {new_name}", *extra])
                stats["renamed"] += 1
            except OSError as e:
                emit("problem", [f"Could not rename {name}", f"Reason: {e}"])
                stats["problems"] += 1


def run(parent: str, dry_run: bool, merge: bool, keep: bool, max_part: int,
        word: str = DEFAULT_WORD, fix_title: bool = False) -> dict:
    stats = {"merged_groups": 0, "merged_files": 0, "renamed": 0, "titles": 0,
             "skipped": 0, "problems": 0, "cancelled": False}

    folders = []
    for root, dirs, files in os.walk(parent):
        dirs.sort()
        cbz = sorted(f for f in files if f.lower().endswith(".cbz"))
        if cbz:
            folders.append((root, cbz))

    _prog["done"] = 0
    _prog["total"] = sum(len(c) for _, c in folders)
    emit("progress", (0, _prog["total"]))

    try:
        for root, cbz in folders:
            check_cancel()
            emit("folder", os.path.relpath(root, parent))
            process_folder(root, cbz, dry_run, merge, keep, max_part, stats, word, fix_title)
    except Cancelled:
        stats["cancelled"] = True
        emit("skipped", ["Run cancelled - the remaining files were not processed"])
    return stats


def worker(folder: str, dry_run: bool, merge: bool, keep: bool, max_part: int,
           q: queue.Queue, word: str = DEFAULT_WORD, fix_title: bool = False) -> None:
    global _sink
    _sink = lambda kind, lines: q.put((kind, lines))  # noqa: E731
    try:
        stats = run(folder, dry_run, merge, keep, max_part, clean_word(word), fix_title)
        q.put(("summary", stats))
    except Exception as e:  # noqa: BLE001
        q.put(("problem", [f"Unexpected error: {e}"]))
    finally:
        _sink = None
        q.put(None)  # finished marker


# ---------------------------------------------------------------- missing-chapter scan

def scan_missing(root: str, from_lowest: bool, lenient: bool, out_q: queue.Queue,
                 stop: threading.Event, word: str = DEFAULT_WORD) -> None:
    """Every folder that directly contains .cbz files is a series."""
    missing_rows = []   # (parent, series, missing_text, count, full_path)
    problem_rows = []   # (folder, reason, full_path)
    counts = {"series": 0}
    word = clean_word(word)
    parse = (lambda n: parse_chapter(n, word)) if lenient else (lambda n: parse_chapter_strict(n, word))
    shapes = ", ".join(f"'{n} N'" for n in word_names(word))

    def rel(p):
        try:
            r = os.path.relpath(p, root)
        except ValueError:
            return str(p)
        return os.path.basename(root) if r == "." else r

    def walk(folder):
        if stop.is_set():
            return
        if os.path.basename(folder).lower() in IGNORED_FOLDERS and folder != root:
            return
        try:
            entries = list(os.scandir(folder))
        except OSError as e:
            problem_rows.append((rel(folder), f"Cannot read folder ({e.strerror})", folder))
            return

        files = [e for e in entries if e.is_file()]
        subdirs = [e for e in entries if e.is_dir()]
        cbz = [e for e in files if Path(e.name).suffix.lower() == ".cbz"]

        # Oneshot: exactly one file in the folder, named "Oneshot" -> skipped
        if len(files) == 1 and Path(files[0].name).stem.strip().lower() == "oneshot":
            return

        if cbz:
            counts["series"] += 1
            found = set()
            unrecognized = []
            for e in cbz:
                ch = parse(e.name)
                if ch is None:
                    unrecognized.append(e.name)
                    continue
                if ch[1]:  # decimal chapter (4.5) ignored
                    continue
                found.add(ch[0])

            if not found and not unrecognized:
                pass  # only decimal chapters; nothing to check
            elif not found:
                problem_rows.append((rel(folder), f"No file name matches {shapes}", folder))
            else:
                start = min(found) if from_lowest else 1
                missing = [n for n in range(start, max(found) + 1) if n not in found]
                if missing:
                    parent = "" if folder == root else rel(os.path.dirname(folder))
                    missing_rows.append((parent, os.path.basename(folder), format_ranges(missing),
                                         len(missing), folder))
                if unrecognized:
                    sample = ", ".join(unrecognized[:3]) + ("..." if len(unrecognized) > 3 else "")
                    problem_rows.append((rel(folder), f"{len(unrecognized)} file(s) not recognized: {sample}", folder))
        elif not subdirs:
            reason = "Empty folder" if not files else "No .cbz files"
            problem_rows.append((rel(folder), reason, folder))

        for d in sorted(subdirs, key=lambda e: e.name.lower()):
            walk(d.path)

    try:
        walk(root)
    finally:
        out_q.put(("done", missing_rows, problem_rows, counts["series"], stop.is_set()))
