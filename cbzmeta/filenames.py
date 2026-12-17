"""filenames.py - pulling volume, chapter and series title out of file and folder names."""
from __future__ import annotations

import os
import re

from cbzmeta.constants import *  # noqa: F401,F403


def extract_volume_from_filename(filename):
    for pattern in [VOLUME_PATTERN, VOLUME_START_PATTERN, STANDALONE_V_PATTERN, REVERSED_VOLUME_PATTERN, SEASON_PATTERN]:
        match = pattern.search(filename)
        if match:
            return match.group(1)
    return None


def extract_chapter_from_filename(filename):
    for pattern in [CHAPTER_PATTERN, EPISODE_PATTERN]:
        match = pattern.search(filename)
        if match:
            return match.group(1)
    return None







def auto_extract_title(filename):
    name = os.path.splitext(os.path.basename(filename))[0]
    
    for pattern in TITLE_CLEANUP_PATTERNS:
        match = pattern.search(name)
        if match:
            title = match.group(1).strip()
            title = re.sub(r'[\s\-_]+$', '', title)
            return title
    
    cleaned = BRACKET_REMOVAL_PATTERN.sub('', name)
    cleaned = SCANLATOR_REMOVAL_PATTERN .sub('', cleaned)
    return cleaned.strip() if cleaned.strip() else None

def natural_sort_key(path):
    # Sort by full path so files in the same folder stay grouped together
    # USE SINGLE BACKSLASHES HERE
    parts = re.split(r'(\d+(?:\.\d+)?)', path.replace('\\', '/').lower())

    key = []
    for part in parts:
        if not part:
            continue
        # USE SINGLE BACKSLASHES HERE TOO
        if re.fullmatch(r'\d+(?:\.\d+)?', part):
            key.append((0, float(part) if '.' in part else int(part)))
        else:
            key.append((1, part))
    return key


def title_from_path(file_path: str, use_folder: bool):
    """Series title for a file: from its parent folder name, or from the file name itself."""
    if use_folder:
        target = os.path.basename(os.path.dirname(file_path)) or os.path.basename(file_path)
        cleaned = BRACKET_REMOVAL_PATTERN.sub('', target)
        cleaned = SCANLATOR_REMOVAL_PATTERN.sub('', cleaned)
        return cleaned.strip() if cleaned.strip() else target
    return auto_extract_title(os.path.basename(file_path))


def title_from_filename_fallback(file_path: str) -> str:
    """Title field guess: the file name up to and including the volume marker."""
    name = os.path.splitext(os.path.basename(file_path))[0]
    m = TITLE_FALLBACK_PATTERN.search(name)
    return (name[:m.end()] if m else name).strip()
