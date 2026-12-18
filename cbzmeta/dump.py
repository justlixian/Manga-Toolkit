"""dump.py - the local Mangabaka dump (series.jsonl): index, fuzzy title match, metadata extraction.

series.jsonl is a big JSON-lines file you download yourself. Only a slim index of every entry (titles
plus the byte offset of its line) is kept in memory, and cached in series_index.cache; the full entry
is read straight from the file when a match is picked.
"""
from __future__ import annotations

import json
import os
import pickle
import re
import tarfile
import threading
import unicodedata
from functools import lru_cache

import requests

from settings import BASE_DIR, DATA_DIR
from cbzmeta.constants import *  # noqa: F401,F403  (patterns, field lists, tunables)
from cbzmeta.log import log

INDEX_CACHE_PATH = os.path.join(DATA_DIR, "series_index.cache")


def find_dump_path() -> str:
    """series.jsonl in the data folder, or next to the exe / scripts."""
    for folder in (DATA_DIR, BASE_DIR):
        path = os.path.join(folder, "series.jsonl")
        if os.path.exists(path):
            return path
    return os.path.join(DATA_DIR, "series.jsonl")


DUMP_PATH = find_dump_path()
local_dump: list = []
_loaded = False
_load_lock = threading.Lock()


def _dump_signature():
    st = os.stat(DUMP_PATH)
    return (st.st_size, int(st.st_mtime))


def _load_index_from_cache():
    try:
        with open(INDEX_CACHE_PATH, 'rb') as f:
            payload = pickle.load(f)
        if payload.get("signature") == _dump_signature() and isinstance(payload.get("index"), list):
            return payload["index"]
    except Exception:  # noqa: BLE001
        pass
    return None


def _save_index_to_cache(index):
    try:
        tmp = INDEX_CACHE_PATH + ".tmp"
        with open(tmp, 'wb') as f:
            pickle.dump({"signature": _dump_signature(), "index": index}, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, INDEX_CACHE_PATH)
    except Exception as e:  # noqa: BLE001
        log.warning(f"Could not write index cache: {e}")


def _build_index(progress=None) -> list:
    index = []
    total = os.path.getsize(DUMP_PATH)
    # binary mode so the byte offset of every line is exact
    with open(DUMP_PATH, 'rb') as f:
        offset = 0
        for number, line in enumerate(f):
            if progress and number % 2000 == 0:
                progress(offset, total, "Indexing series")
            if not line.strip():
                offset += len(line)
                continue
            raw = json.loads(line.decode('utf-8'))
            # store ONLY what the fuzzy matcher needs + the file offset
            index.append({
                "id": raw.get("id"),
                "state": raw.get("state"),
                "merged_with": raw.get("merged_with"),
                "title": raw.get("title"),
                "native_title": raw.get("native_title"),
                "romanized_title": raw.get("romanized_title"),
                "secondary_titles": raw.get("secondary_titles"),
                "_offset": offset,
            })
            offset += len(line)
    return index


def is_available() -> bool:
    global DUMP_PATH
    DUMP_PATH = find_dump_path()
    return os.path.exists(DUMP_PATH)


def ensure_loaded(progress=None) -> int:
    """Load the index once (slow the first time the dump changes). Returns how many series it holds,
    0 when series.jsonl is missing or unreadable. Safe to call from any thread."""
    global local_dump, _loaded
    with _load_lock:
        if _loaded:
            return len(local_dump)
        if not is_available():
            return 0
        cached = _load_index_from_cache()
        if cached is not None:
            local_dump = cached
            log.info(f"Loaded {len(local_dump)} series from index cache.")
        else:
            log.info("Building lightweight memory index from dump (first run or dump changed)...")
            try:
                local_dump = _build_index(progress)
            except Exception as e:  # noqa: BLE001
                log.error(f"Failed to load local dump: {e}")
                return 0
            log.info(f"Loaded {len(local_dump)} series into lightweight index.")
            _save_index_to_cache(local_dump)
        _loaded = True
        return len(local_dump)


DUMP_URL = "https://api.mangabaka.org/v1/database/series.jsonl.tar.gz"


class DownloadCancelled(Exception):
    pass


def download_dump(progress, cancel) -> int:
    """Download the newest dump, swap it in and re-index. The old file stays until the new one is complete.
    progress(current, total, text); cancel is a threading.Event. Returns the series count."""
    global DUMP_PATH, _loaded, local_dump, _merge_map_cache
    target = os.path.join(DATA_DIR, "series.jsonl")
    archive, partial = target + ".tar.gz.part", target + ".part"

    def check():
        if cancel.is_set():
            raise DownloadCancelled()

    def copy(src, out, total, text, size_of):
        while True:
            check()
            chunk = src.read(1 << 20)
            if not chunk:
                return
            out.write(chunk)
            done = size_of(out)
            progress(done * 1000 // max(total, 1), 1000, f"{text} {done / 1e6:,.0f} / {total / 1e6:,.0f} MB")

    try:
        with requests.get(DUMP_URL, stream=True, timeout=60) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            with open(archive, "wb") as out:
                copy(r.raw, out, total, "Downloading", lambda f: f.tell())
        # a truncated download fails here (gzip checks length and CRC)
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                if member.isfile() and member.name.endswith(".jsonl"):
                    with tar.extractfile(member) as src, open(partial, "wb") as out:
                        copy(src, out, member.size, "Unpacking", lambda f: f.tell())
                    break
            else:
                raise ValueError("The download has no .jsonl file in it.")
        check()
        with _load_lock:
            os.replace(partial, target)
            DUMP_PATH = target
            _loaded, local_dump, _merge_map_cache = False, [], None
    finally:
        for path in (archive, partial):
            if os.path.exists(path):
                os.remove(path)
    return ensure_loaded(progress)


def normalize_romaji_cached(text, cache={}):
    """Normalize romaji with caching for performance"""
    if not text or text in cache:
        return cache.get(text, "")

    original_text = text
    text = text.lower()
    text = text.translate(APOSTROPHE_MAP)
    text = unicodedata.normalize("NFKD", text)
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = text.replace("–", " ").replace("—", " ").replace("-", " ")
    text = re.sub(r"[^\w\s'.!?:;]", "", text)
    text = re.sub(r"\s+", " ", text).strip()

    cache[original_text] = text
    return text


def is_valid_source_id(source_id, source_name):
    if source_id is None or str(source_id).strip() in ['', 'null', 'None', '0']:
        return False
    
    # Numeric IDs for most sources
    if source_name in ['my_anime_list', 'anilist', 'kitsu', 'shikimori', 'anime_news_network']:
        return str(source_id).strip('"').replace('-', '').replace('_', '').isalnum()
    
    # Anime-planet, Mangaupdates uses slugs
    if source_name in ['manga_updates', 'anime_planet']:
        return bool(re.match(r'^[a-zA-Z0-9-]+$', str(source_id).strip('"')))
    
    return True



def build_merge_map(local_dump):
    """Build a map of merged entries to avoid duplicates"""
    merge_map = {}  # merged_id -> target_id
    active_ids = set()
    
    for entry in local_dump:
        entry_id = entry.get("id")
        state = entry.get("state", "").lower()
        merged_with = entry.get("merged_with")
        
        if state == "merged" and merged_with:
            merge_map[entry_id] = merged_with
        elif state == "active":
            active_ids.add(entry_id)
    
    return merge_map, active_ids

def resolve_merged_entry(entry_id, merge_map):
    """Resolve a merged entry to its final target"""
    original_id = entry_id
    visited = set()
    
    while entry_id in merge_map and entry_id not in visited:
        visited.add(entry_id)
        entry_id = merge_map[entry_id]
        
        if len(visited) > 10:
            log.warning(f"Merge chain too long for ID {original_id}, stopping at {entry_id}")
            break
    
    return entry_id


# Global cache for merge map to avoid rebuilding it every time
_merge_map_cache = None
_merge_map_cache_size = 0

def get_cached_merge_map():
    """Get cached merge map or build it if needed"""
    global _merge_map_cache, _merge_map_cache_size
    
    if not local_dump:
        return {}, set()
    
    current_size = len(local_dump)
    
    # Rebuild cache if dump size changed
    if _merge_map_cache is None or _merge_map_cache_size != current_size:
        log.info("Building merge map cache...")
        _merge_map_cache = build_merge_map(local_dump)
        _merge_map_cache_size = current_size
        merge_map, active_ids = _merge_map_cache
        log.info(f"Merge map built: {len(merge_map)} merges, {len(active_ids)} active entries")
    
    return _merge_map_cache

@lru_cache(maxsize=1000)

def find_best_match_cached_merge_aware(title):
    """IMPROVED: Version that uses cached merge map with optimized sorting and strict matching"""
    if not local_dump:
        return []
    
    search_term = title.strip()
    if not search_term:
        return []
    
    # 1. USE THE CACHED MAP FOR PERFORMANCE
    merge_map, active_ids = get_cached_merge_map()
    
    search_term_norm = normalize_romaji_cached(search_term)
    search_words = set(search_term_norm.split())
    search_len = len(search_term_norm)
    
    matches = []
    processed_final_ids = set()  # Track final IDs to avoid duplicates
    
    for entry in local_dump:
        entry_id = entry.get("id")
        state = entry.get("state", "").lower()
        
        # Completely skip merged entries early
        if state == "merged":
            continue
        
        final_id = resolve_merged_entry(entry_id, merge_map)
        
        if final_id in processed_final_ids:
            continue
        
        if final_id != entry_id:
            actual_entry = _get_id_index().get(final_id)
            if not actual_entry:
                continue
        else:
            actual_entry = entry
        
        texts_to_check = []
        
        for field in ["title", "native_title", "romanized_title"]:
            val = actual_entry.get(field)
            if val:
                texts_to_check.append(val)
        
        secondary = actual_entry.get("secondary_titles")
        if isinstance(secondary, dict):
            for lang_titles in secondary.values():
                if isinstance(lang_titles, list):
                    for t in lang_titles:
                        if isinstance(t, dict) and t.get("title"):
                            texts_to_check.append(t["title"])
        
        best_score = 0
        best_match_text = None
        
        for text in texts_to_check:
            text_norm = normalize_romaji_cached(text)
            
            # Exact match
            if text_norm == search_term_norm:
                best_score = 100
                best_match_text = text
                break
            
            # Substring matching
            elif search_term_norm in text_norm:
                ratio = search_len / len(text_norm)
                if ratio > 0.4:
                    score = min(95, int(65 + (ratio * 30)))
                    if score > best_score:
                        best_score = score
                        best_match_text = text
            
            # Reverse substring
            elif text_norm in search_term_norm and len(text_norm) >= 4:
                ratio = len(text_norm) / search_len
                if ratio > 0.4:
                    score = min(85, int(50 + (ratio * 35)))
                    if score > best_score:
                        best_score = score
                        best_match_text = text
            
            # Word overlap (Restored strict `len(overlap) >= min(2, len(search_words))` rule)
            else:
                text_words = set(text_norm.split())
                overlap = search_words & text_words
                
                # Strict overlap rule prevents false positives from single-word matches
                if overlap and len(overlap) >= min(2, len(search_words)):
                    overlap_ratio = len(overlap) / len(search_words) if search_words else 0
                    text_coverage = len(overlap) / len(text_words) if text_words else 0
                    
                    if overlap_ratio >= 0.5:
                        word_score = int(45 + (overlap_ratio * 30))
                        if word_score > best_score:
                            best_score = word_score
                            best_match_text = text
                    elif text_coverage >= 0.6 and overlap_ratio >= 0.3:
                        word_score = int(40 + (text_coverage * 25))
                        if word_score > best_score:
                            best_score = word_score
                            best_match_text = text
                
                # Character-level fuzzy matching for short terms
                if best_score < 50 and len(search_term_norm) <= 6:
                    search_chars = set(search_term_norm.replace(' ', ''))
                    text_chars = set(text_norm.replace(' ', ''))
                    char_overlap = len(search_chars & text_chars)
                    
                    if char_overlap >= max(3, len(search_chars) * 0.8):
                        char_score = int(30 + (char_overlap / len(search_chars)) * 20)
                        if char_score > best_score:
                            best_score = char_score
                            best_match_text = text
        
        if best_score >= 65:
            matches.append((actual_entry, best_score, best_match_text))
            processed_final_ids.add(final_id)
            
            # Fast break for exact matches
            if best_score == 100 and len(matches) >= 30:
                break
                
    # Sort ONCE at the very end
    matches.sort(key=lambda x: x[1], reverse=True)
    
    result_entries = [m[0] for m in matches[:30]]
    return result_entries


def get_metadata_from_dump(title):
    """Fixed version using byte-offsets for massive RAM reduction"""
    if not title or not title.strip():
        return []
    
    log.info(f"Fetching metadata for: {title}")
    
    matches = find_best_match_cached_merge_aware(title)
    if matches:
        try:
            metadata_results = []
            # Open the file once to grab the full JSON for our top matches
            with open(DUMP_PATH, 'rb') as f:
                for match in matches:
                    # Jump to the exact byte in the 3.3GB file!
                    f.seek(match["_offset"])
                    full_raw_json = json.loads(f.readline().decode('utf-8'))
                    
                    # Extract using the FULL json, not the slim match
                    metadata = extract_metadata(full_raw_json)
                    metadata_results.append(metadata)
            
            log.info(f"Found {len(metadata_results)} local matches")
            return metadata_results
            
        except Exception as e:
            log.error(f"Error processing local matches: {e}")
    
    log.info(f"No metadata found locally for: {title}")
    return []

_id_index_cache = None
_id_index_size = -1

def _get_id_index():
    """Lazily built {id: slim_entry} dict so ID lookups are O(1)."""
    global _id_index_cache, _id_index_size
    if _id_index_cache is None or _id_index_size != len(local_dump):
        _id_index_cache = {e.get("id"): e for e in local_dump}
        _id_index_size = len(local_dump)
    return _id_index_cache

def get_metadata_from_dump_by_id(entry_id):
    """Fetch exact match from local dump using the Mangabaka numeric ID and byte-offset"""
    if not local_dump:
        return None
        
    try:
        entry_id = int(entry_id)
        merge_map, _ = get_cached_merge_map()
        final_id = resolve_merged_entry(entry_id, merge_map)
        
        entry = _get_id_index().get(final_id)
        if entry is not None:
            # We found the ID, jump to the file offset and grab the full data
            with open(DUMP_PATH, 'rb') as f:
                f.seek(entry["_offset"])
                full_raw_json = json.loads(f.readline().decode('utf-8'))
                return extract_metadata(full_raw_json)
    except Exception as e:
        log.error(f"Error fetching by ID: {e}")
        
    return None


# ===============================================================================
# turning one dump entry into ComicInfo-style fields
# ===============================================================================

def extract_metadata(entry, filename=None):
    """Extract metadata from API response entry - WITH UPDATED PUBLISHER LOGIC and filename parsing"""

    def safe_list(val):
        if isinstance(val, list):
            return val
        elif isinstance(val, str):
            return [val]
        return []

    def safe_get(obj, key, default=""):
        return str(obj.get(key, default)) if obj.get(key) is not None else default

    # Handle links from new paginated Weblinks API or local dumps
    extracted_links = []
    
    # 1. Construct and append the Mangabaka direct link
    # Extract the main entry ID to build the MB link
    entry_id = entry.get("id")
    if entry_id:
        mb_url = f"https://mangabaka.org/{str(entry_id).strip()}"
        extracted_links.append(mb_url)
        
    # Extract from either the local dump key
    links_v2 = entry.get("links_v2")
    
    items_to_process = []
    
    # 1. Handle local dump format (list of objects directly under 'links_v2')
    if isinstance(links_v2, list):
        items_to_process = links_v2
        
    # Parse the collected items
    for item in items_to_process:
        if not isinstance(item, dict):
            continue
        
        l_type = item.get("type", "")
        l_lang = item.get("language", "unknown")
        l_url = item.get("url", "")
        
        if l_type in ALLOWED_WEBLINK_TYPES and l_lang in ALLOWED_WEBLINK_LANGUAGES:
            if l_url:
                extracted_links.append(l_url)

    # 2. Extract legacy source-derived links (AniList, MangaUpdates, etc.)
    source = entry.get("source", {})
    if isinstance(source, dict):
        # Use constants for URL patterns
        source_url_patterns = {
            "manga_updates": (SOURCE_URL_PATTERNS["manga_updates"], "id"),
            "my_anime_list": (SOURCE_URL_PATTERNS["my_anime_list"], "id"),
            "anilist": (SOURCE_URL_PATTERNS["anilist"], "id"),
            "anime_planet": (SOURCE_URL_PATTERNS["anime_planet"], "id"),
            "kitsu": (SOURCE_URL_PATTERNS["kitsu"], "id"),
            "shikimori": (SOURCE_URL_PATTERNS["shikimori"], "id"),
            "anime_news_network": (SOURCE_URL_PATTERNS["anime_news_network"], "id")
        }
        
        for source_name, (base_url, id_key) in source_url_patterns.items():
            source_data = source.get(source_name, {})
            if isinstance(source_data, dict):
                source_id = source_data.get(id_key)
                # Enhanced validation using helper function
                if is_valid_source_id(source_id, source_name):
                    source_id_str = str(source_id).strip().strip('"')
                    constructed_url = f"{base_url}{source_id_str}"
                    extracted_links.append(constructed_url)
    
    # Clean URLs and join them into a semi-colon separated string
    web_links = clean_links('; '.join(extracted_links))

    # NEW PUBLISHER LOGIC - Use global PREFERRED_PUBLISHER_TYPES
    publishers = entry.get("publishers", [])
    pub_text = ""
    imprint_text = ""

    if isinstance(publishers, list) and publishers:
        publisher_infos = []

        for p in publishers:
            if isinstance(p, dict) and p.get('name') and p.get('type'):
                name = p.get('name', '').strip()
                ptype = p.get('type', '').strip()
                if name:
                    publisher_infos.append((name, ptype))

        if publisher_infos:
            if len(publisher_infos) == 1:
                pub_text = publisher_infos[0][0]
                imprint_text = ""
            else:
                # Prefer types defined in config
                preferred = [p for p in publisher_infos if p[1].lower() in PREFERRED_PUBLISHER_TYPES]
                others = [p for p in publisher_infos if p not in preferred]

                selected = preferred[0] if preferred else publisher_infos[0]
                pub_text = selected[0]

                imprint_list = [f"{name} ({ptype})" for name, ptype in publisher_infos]
                imprint_text = ", ".join(imprint_list)
    
    # ── NEW titles logic (Mangabaka API v2) ─────────────────────
    titles_arr = entry.get("titles", [])
    if not isinstance(titles_arr, list):
        titles_arr = []

    def _pick_series_title(titles):
        """Pick best Series title per priority rules in config."""
        for rule in SERIES_TITLE_PRIORITY:
            for t in titles:
                if t.get("language") == rule["lang"] and t.get("is_primary") == rule["is_primary"]:
                    if rule["trait"] is None or rule["trait"] in t.get("traits", []):
                        return t.get("title", "")
        return ""

    def _get_localized_titles(titles):
        """Collect all titles from allowed languages for LocalizedSeries."""
        seen = set()
        result = []
        for t in titles:
            lang = t.get("language", "")
            title_val = t.get("title", "").strip()
            if lang in ALLOWED_LOCALIZED_LANGUAGES and title_val and title_val not in seen:
                seen.add(title_val)
                result.append(title_val)
        return ", ".join(result)

    series_title = _pick_series_title(titles_arr)
    localized = _get_localized_titles(titles_arr)

    # Fallback to legacy title field if new titles array is absent/empty
    if not series_title:
        series_title = safe_get(entry, "title")

    primary_title = series_title

    # ── Parse Year / Month / Day from published.start_date ───────
    start_year = ""
    start_month = ""
    start_day = ""
    published_field = entry.get("published", {})
    if isinstance(published_field, dict):
        start_date_str = published_field.get("start_date")
        if start_date_str and isinstance(start_date_str, str):
            date_parts = start_date_str.split("-")
            if len(date_parts) >= 1 and date_parts[0]:
                start_year = date_parts[0]
            if len(date_parts) >= 2 and date_parts[1]:
                try:
                    start_month = str(int(date_parts[1]))
                except ValueError:
                    pass
            if len(date_parts) >= 3 and date_parts[2]:
                try:
                    start_day = str(int(date_parts[2]))
                except ValueError:
                    pass

    
    # Map content_rating to AgeRating using global map
    content_rating = safe_get(entry, "content_rating")
    age_rating = ""
    if content_rating:
        age_rating = AGE_RATING_MAPPING.get(content_rating.lower(), content_rating)
    
    # Extract chapter number and title from filename if provided
    chapter_number = ""
    filename_title = ""
    if filename:
        import os
        basename = os.path.basename(filename)
        basename_no_ext = os.path.splitext(basename)[0]

        chapter_match = CHAPTER_PATTERN.search(basename_no_ext)
        episode_match = EPISODE_PATTERN.search(basename_no_ext)
        if chapter_match:
            chapter_number = chapter_match.group(1)
        elif episode_match:
            chapter_number = episode_match.group(1)

        filename_title = EXTENSION_PATTERN.sub('', basename)
        filename_title = CHAPTER_PATTERN.sub('', filename_title)
        filename_title = VOLUME_PATTERN.sub('', filename_title)
        filename_title = BRACKET_CONTENT_PATTERN.sub('', filename_title)
        filename_title = PAREN_CONTENT_PATTERN.sub('', filename_title)
        filename_title = WHITESPACE_PATTERN.sub(' ', filename_title).strip()

    final_title = primary_title if primary_title else filename_title

    return {
        "Title": "",
        "Series": final_title,
        "Number": chapter_number,
        "Volume": "",
        "Summary": clean_html_description(safe_get(entry, "description")),
        "Writer": ", ".join(safe_list(entry.get("authors", []))),
        "CoverArtist": ", ".join(safe_list(entry.get("artists", []))),
        "Publisher": pub_text,
        "Imprint": imprint_text,
        "GTIN": "",
        "Genre": ", ".join(safe_list(entry.get("genres", []))),
        "Tags": ", ".join(safe_list(entry.get("tags", []))),
        "Year": start_year,
        "Month": start_month,
        "Day": start_day,
        "LanguageISO": safe_get(entry, "lang", "en"),
        "Web": web_links,
        "Count": (safe_get(entry, "final_volume") or safe_get(entry, "total_chapters")) if safe_get(entry, "status").lower() in ["completed", "canceled", "cancelled"] else "",
        "_total_chapters": safe_get(entry, "total_chapters") if safe_get(entry, "status").lower() in ["completed", "canceled", "cancelled"] else "",
        "_final_volume": safe_get(entry, "final_volume") if safe_get(entry, "status").lower() in ["completed", "canceled", "cancelled"] else "",
        "PageCount": "",
        "Teams": "",
        "Locations": "",
        "LocalizedSeries": localized,
        "Format": "",
        "AgeRating": age_rating,
        "type": safe_get(entry, "type"),
        "content_rating": safe_get(entry, "content_rating"),
        "entry_id": safe_get(entry, "id"),
        "all_titles": {
            "primary": series_title,
            "romanized": series_title,
            "native": "",
            "secondary": localized
        }
    }



def clean_links(raw):
    """Clean and filter web links using the global blacklist"""
    if not raw:
        return ""
        
    links = [link.strip() for link in re.split(r'[;,]', raw) if link.strip()]
    cleaned = []
    seen = set()
    
    for link in links:
        # Normalize URL
        link_lower = link.lower().rstrip('/')
        if not link_lower.startswith(('http://', 'https://')):
            link = 'https://' + link
            link_lower = 'https://' + link_lower
        
        # Skip blacklisted domains from global config
        if any(bad in link_lower for bad in WEB_LINK_BLACKLIST):
            continue
            
        # Remove duplicates
        if link_lower not in seen:
            seen.add(link_lower)
            cleaned.append(link)
    
    return ', '.join(cleaned)


def clean_html_description(text):
    """Clean HTML tags from description text for XML compatibility"""
    if not text:
        return ""
    
    # Only replace tags that affect formatting/newlines
    html_replacements = {
        '<br>': '\n', '<br/>': '\n', '<br />': '\n', '</br>': '\n',
        '<p>': '\n', '</p>': '\n'
    }
    
    cleaned = text
    for tag, replacement in html_replacements.items():
        cleaned = cleaned.replace(tag, replacement)
    
    # Obliterate all remaining HTML tags (<i>, <b>, <span>, etc.)
    cleaned = HTML_TAG_PATTERN.sub('', cleaned)
    
    # Clean up excess newlines using pre-compiled global
    cleaned = NEWLINE_CLEANUP_PATTERN.sub('\n\n', cleaned)
    
    return cleaned.strip()
