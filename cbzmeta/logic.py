"""logic.py - the rules for combining fetched / saved series metadata with what a file already has."""
from __future__ import annotations

from cbzmeta.constants import FILE_FIELDS, WEBCOMIC_COUNT_KEYWORDS
from cbzmeta.filenames import extract_volume_from_filename

import os

_MANGA_FORMATS = {"MANGA", "ONE_SHOT", "OEL", "MANHWA", "MANHUA", "DOUJINSHI"}
_NOVEL_FORMATS = {"NOVEL", "LIGHT_NOVEL"}


def sort_options(options: list) -> list:
    """Manga before other formats before novels. The sort is stable, so the best title match stays
    first inside each group."""
    def priority(meta):
        fmt = str(meta.get("type", "")).upper()
        return 0 if fmt in _MANGA_FORMATS else 2 if fmt in _NOVEL_FORMATS else 1
    options.sort(key=priority)
    return options


def option_label(meta: dict) -> str:
    """Text for one match in the drop-down: 'Title (Manga) [2019] [Safe]'."""
    parts = [meta.get('Series') or meta.get('Title') or 'Unknown']
    if meta.get('type'):
        parts.append(f"({meta['type'].title()})")
    if meta.get('Year'):
        parts.append(f"[{meta['Year']}]")
    if meta.get('content_rating'):
        parts.append(f"[{meta['content_rating'].title()}]")
    return " ".join(parts)


def apply_count(meta: dict, path: str) -> None:
    """Pick Count from the volume / chapter totals, then drop those helper keys.

    Webcomics (manhwa, manhua, OEL in a folder named like one) count chapters; everything else
    counts volumes. Either one falls back to the other when missing."""
    vol, chap = meta.get("_final_volume"), meta.get("_total_chapters")
    if str(meta.get("type", "")).upper() in ("MANHWA", "MANHUA", "OEL") and \
            any(k.lower() in path.lower() for k in WEBCOMIC_COUNT_KEYWORDS):
        meta["Count"] = chap or vol or ""
    else:
        meta["Count"] = vol or chap or ""
    meta.pop("_total_chapters", None)
    meta.pop("_final_volume", None)


def combine(current: dict, new: dict, path: str, fields, fill_volume: bool = False) -> dict:
    """`new` metadata on top of `current`, but the file's own Title / Number / Volume / PageCount stay."""
    keep = {f: current.get(f) for f in FILE_FIELDS if current.get(f)}
    meta = {f: "" for f in fields}
    meta.update(current)
    meta.update(new)
    meta.update(keep)
    apply_count(meta, path)
    if fill_volume and not meta.get("Volume"):
        vol = extract_volume_from_filename(os.path.basename(path))
        if vol:
            meta["Volume"] = vol
    return meta


def series_template(meta: dict) -> dict:
    """What gets saved for a series: its metadata without the per-file fields."""
    out = dict(meta)
    for field in FILE_FIELDS:
        if field in out:
            out[field] = ""
    return out


def apply_series(existing: dict, series_meta: dict, filename: str) -> dict:
    """Saved series metadata for a file: file-specific Volume / Number / PageCount are kept, and a
    missing Volume is read from the file name."""
    meta = dict(series_meta)
    keep = {k: existing.get(k, '') for k in ('Volume', 'Number', 'PageCount')}
    meta.update(keep)
    if not keep['Volume']:
        vol = extract_volume_from_filename(filename)
        if vol:
            meta['Volume'] = vol
    return meta
