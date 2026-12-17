"""matching.py - match a file's title against the saved series (names, aliases, localized titles)."""
from __future__ import annotations

from difflib import SequenceMatcher

from cbzmeta.constants import (BRACKET_CONTENT_PATTERN, CHAPTER_PATTERN, PAREN_CONTENT_PATTERN,
                               SPECIAL_CHARS_REMOVAL, VOLUME_PATTERN, WHITESPACE_PATTERN)
from cbzmeta.log import log

FUZZY_THRESHOLD = 0.8      # minimum similarity for the last-resort fuzzy match


def clean_title_for_matching(title: str) -> str:
    """Clean a title, keeping ordinal numbers like '7th Time Loop'."""
    cleaned = BRACKET_CONTENT_PATTERN.sub('', title)
    cleaned = PAREN_CONTENT_PATTERN.sub('', cleaned)
    cleaned = VOLUME_PATTERN.sub('', cleaned)
    cleaned = CHAPTER_PATTERN.sub('', cleaned)
    return WHITESPACE_PATTERN.sub(' ', cleaned).strip()


def normalize_for_comparison(title: str) -> str:
    normalized = SPECIAL_CHARS_REMOVAL.sub('', title.lower())
    return ' '.join(normalized.split())


def build_variants(db, all_series) -> list:
    """[(series_name, [{'raw', 'normalized'}, ...])] with every title pre-normalized, so matching a
    whole folder does no database work per file."""
    out = []
    for item in all_series:
        if len(item) == 3:
            series_name, _updated, aliases = item
        else:
            series_name = item[0] if isinstance(item, tuple) else item
            aliases = []

        meta = db.load_series_metadata(series_name)
        if not isinstance(meta, dict):
            meta = {'Series': series_name}

        titles = [series_name]
        if aliases:
            if isinstance(aliases, list):
                titles.extend(aliases)
            elif isinstance(aliases, str):
                titles.extend(a.strip() for a in aliases.split(',') if a.strip())
        if meta.get('LocalizedSeries'):
            titles.extend(t.strip() for t in meta['LocalizedSeries'].split(',') if t.strip())
        for field in ('Native', 'Romaji', 'Secondary'):
            alt = (meta.get(field) or '').strip()
            if alt:
                titles.append(alt)

        variants = []
        for t in dict.fromkeys(titles):          # de-duplicate, keep order
            if not t:
                continue
            variants.append({'raw': t,
                             'normalized': normalize_for_comparison(clean_title_for_matching(t))})
        out.append((series_name, variants))
    return out


def find_best_match(extracted_title: str, variants: list):
    """Series name that best matches the title: exact, then substring either way, then fuzzy."""
    if not extracted_title or not variants:
        return None
    wanted = normalize_for_comparison(clean_title_for_matching(extracted_title))

    for series_name, vs in variants:                         # 1. exact
        for v in vs:
            if v['normalized'] == wanted:
                return series_name

    candidates = []                                          # 2. substring (both ways)
    for series_name, vs in variants:
        for v in vs:
            norm = v['normalized']
            if wanted in norm:
                candidates.append((series_name, len(norm) - len(wanted), 'contains'))
            elif norm in wanted:
                candidates.append((series_name, len(wanted) - len(norm), 'contained'))
    if candidates:
        candidates.sort(key=lambda x: (x[1], x[2]))
        return candidates[0][0]

    try:                                                     # 3. fuzzy
        best, best_ratio = None, 0.0
        for series_name, vs in variants:
            for v in vs:
                ratio = SequenceMatcher(None, wanted, v['normalized']).ratio()
                if ratio > best_ratio and ratio >= FUZZY_THRESHOLD:
                    best_ratio, best = ratio, series_name
        return best
    except Exception as e:  # noqa: BLE001
        log.error(f"Error in fuzzy matching: {e}")
        return None
