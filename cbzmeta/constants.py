"""constants.py - tunable settings, field lists and compiled patterns for the Metadata screen.

Copied unchanged from the standalone CBZ Metadata Manager so matching and parsing behave the same.
"""
from __future__ import annotations

import re

# USER CONFIGURABLE SETTINGS
# ==============================================================================

# Maximum number of threads for bulk metadata insertion. (e.g., 4, 8, 16)
# Set to None to let Python auto-calculate based on your CPU.
MAX_WORKER_THREADS = None 

# If True, a copy of each CBZ is saved as '<name>.cbz.bak' before metadata is written.
BACKUP_BEFORE_WRITE = False

WEB_LINK_BLACKLIST = ['amazon.co.jp', 'ja.wikipedia.org', 'pocket.shonenmagazine.com', 'noeve-grafx.com', 's.accessbooks.jp', 'animate-onlineshop.jp', 'bookpass.auone.jp', 'product.kyobobook.co.kr', 'ebookjapan.yahoo.co.jp', 'booksmart.jp', 'comipo.app', 'galapagosstore.com', 'dbook.docomo.ne.jp', 'comic.k-manga.jp', 'mechacomic.jp', 'books.rakuten.co.jp', 'honto.jp', 'renta.papy.co.jp', 'mangazenkan.com', 'nadeshiko-shoten.jp', 'yamadashoten.com', 'tower.jp', 'video.unext.jp', 'mechacomi.jp', 'maruzenjunkudo.co.jp', 'kinokuniya.co.jp', 'comic.iowl.jp', 'honyaclub.com', 'sp.handycomic.jp', 'galcomi.jp', 'animatebookstore.com', 'ebookstore.sony.jp', 'rakurakucomic.com', 'happycomic.jp', 'paburi.com', 'sokuyomi.jp', 'coicomi.com', 'j-pop.it', 'comic-days.com', 'x.com']

# Allowed 'type' and 'language' values for Mangabaka's Weblinks API
# Allowed Type Inputs = retailer, publisher, webplatform, info, social, news, other
ALLOWED_WEBLINK_TYPES = {"retailer", "publisher", "webplatform", "info"}
ALLOWED_WEBLINK_LANGUAGES = {"en", "fr", "zh", "ja", "ko"}
# --------------------------------------

# Allowed languages for the LocalizedSeries field
ALLOWED_LOCALIZED_LANGUAGES = {"en", "zh", "ja", "ko", "zh-Latn", "ko-Latn", "ja-Latn", "fr", "mr"}

# Title extraction priority for the main 'Series' name (Mangabaka API v2 format)
# The script will try these rules from top to bottom.
SERIES_TITLE_PRIORITY = [
    {"lang": "en", "trait": "official", "is_primary": True},
    {"lang": "en", "trait": "alternative", "is_primary": True},
    {"lang": "en", "trait": None, "is_primary": True},
    {"lang": "ja-Latn", "trait": None, "is_primary": True},
    {"lang": "ko-Latn", "trait": None, "is_primary": True},
    {"lang": "zh-Latn", "trait": None, "is_primary": True},
]

# Publisher language preference for the main Publisher field
PREFERRED_PUBLISHER_TYPES = ['english', 'en']

# Age Rating mapping from Mangabaka content_rating
AGE_RATING_MAPPING = {
    "safe": "Everyone",
    "suggestive": "Teen", 
    "erotica": "Mature 17+",
    "pornographic": "Adults Only 18+"
}

# The exact ComicInfo.xml fields supported by the GUI (Order matters for UI layout)
METADATA_FIELDS = [
    "Title", "Series", "LocalizedSeries", "AgeRating", "Number", "Count", "Volume",
    "PageCount", "Summary", "Year", "Month", "Day", "Writer", "Penciller", "Inker", "Colorist", 
    "Letterer", "CoverArtist", "Editor", "Translator", "Publisher", "Imprint", "GTIN", "Genre", 
    "Tags", "LanguageISO", "Web", "Notes", "Format", "Characters", "CommunityRating", "Review", 
    "AlternateSeries", "AlternateNumber", "AlternateCount", "Teams", "Locations", "ScanInformation", 
    "StoryArc", "StoryArcNumber", "SeriesGroup", "MainCharacterOrTeam"
]

# UI Tooltips for the metadata fields
FIELD_TOOLTIPS = {
    "Title": "The title of this specific issue or volume (e.g., 'Attack on Titan #1')",
    "Series": "The name of the manga/comic series (e.g., 'Attack on Titan')",
    "LocalizedSeries": "Series name in local language or alternate region name",
    "Number": "Issue number within the series (e.g., 1, 2, 3.5)",
    "Count": "Total number of issues in the series (if known)",
    "Volume": "Volume number for collected editions or multi-volume series",
    "Summary": "Brief description or synopsis of this issue's content",
    "Year": "Publication year (YYYY format)",
    "Month": "Publication month (1-12)",
    "Day": "Publication day (1-31)",
    "LanguageISO": "Language code (e.g., 'en' for English, 'ja' for Japanese)",
    "Web": "Related website URL or online resource",
    "PageCount": "Total number of pages in this issue",
    "Format": "Publication format (e.g., 'TPB', 'One-Shot', 'Annual')",
    "Characters": "Characters featured - separate with commas",
    "SeriesGroup": "Group or Collection this series belongs to",
    "AgeRating": "Content rating indicating appropriate age group"
}

# Dropdown choices for the AgeRating field
AGE_RATING_OPTIONS = [
    "Unknown", "Rating Pending", "Early Childhood", "Everyone", "G", "Everyone 10+", 
    "PG", "Kids to Adults", "Teen", "MA15+", "Mature 17+", "M", "R18+", 
    "Adults Only 18+", "X18+"
]

# Dropdown choices for the Format field
FORMAT_OPTIONS = [
    "", "(none)", "Special", "Reference", "Director's Cut", "Box Set", "Box-Set", "Annual", 
    "Anthology", "Epilogue", "One Shot", "One-Shot", "Prologue", "TPB", 
    "Trade Paper Back", "Omnibus", "Compendium", "Absolute", "Graphic Novel", 
    "GN", "FCBD"
]

# Folders containing any of these keywords will prefer 'total_chapters' over 'final_volume' for Manhwa/Manhua/OEL
WEBCOMIC_COUNT_KEYWORDS = ["manhwa", "pornhwa", "manhua", "webcomic", "webtoon"]

# ==============================================================================
# PATTERNS
# ==============================================================================

# External source URL patterns
SOURCE_URL_PATTERNS = {
    "manga_updates": "https://www.mangaupdates.com/series/",
    "my_anime_list": "https://myanimelist.net/manga/",
    "anilist": "https://anilist.co/manga/",
    "anime_planet": "https://www.anime-planet.com/manga/",
    "kitsu": "https://kitsu.app/manga/",
    "shikimori": "https://shikimori.one/mangas/",
    "anime_news_network": "https://www.animenewsnetwork.com/encyclopedia/manga.php?id="
}

APOSTROPHE_MAP = str.maketrans({
    "\u2018": "'",  # ‘
    "\u2019": "'",  # ’
    "\u201B": "'",  # ‛
    "\u02BC": "'",  # ʼ
    "\uFF07": "'",  # ＇
    "`": "'",       # `
    "´": "'",       # ´
})

# Pre-compiled Regex and Function Patterns
VOLUME_PATTERN = re.compile(r'v(?:ol)?\.?\s*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)', re.IGNORECASE)
SEASON_PATTERN = re.compile(r's(?:eason)?\.?\s*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)', re.IGNORECASE)
CHAPTER_PATTERN = re.compile(r'\bc(?:h(?:ap(?:ter)?)?)?\.?\s*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)', re.IGNORECASE)
EPISODE_PATTERN = re.compile(r'\be(?:p(?:isode)?)?\.?\s*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)', re.IGNORECASE)
HTML_TAG_PATTERN = re.compile(r'<[^>]+>')
WHITESPACE_PATTERN = re.compile(r'\s+')
NEWLINE_CLEANUP_PATTERN = re.compile(r'\n\s*\n\s*\n+')
YEAR_PATTERN = re.compile(r'\b(19|20)\d{2}\b')
BRACKET_CONTENT_PATTERN = re.compile(r'\[([^\]]+)\]')
PAREN_CONTENT_PATTERN = re.compile(r'\(([^)]+)\)')
SPECIAL_CHARS_PATTERN = re.compile(r'[^a-zA-Z0-9\s]')
REVERSED_VOLUME_PATTERN = re.compile(r'(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)(?:st|nd|rd|th)?\s*(?:vol|volume)', re.IGNORECASE)
VOLUME_START_PATTERN = re.compile(r'^(?:volume|vol)\.?\s*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)', re.IGNORECASE)
STANDALONE_V_PATTERN = re.compile(r'\bv\.?\s*0*(\d+(?:\.\d+)*(?:-\d+(?:\.\d+)*)?)\b', re.IGNORECASE)
SEPARATOR_PATTERN = re.compile(r'[_\-]+')
EXTENSION_PATTERN = re.compile(r'\.(cbz|cbr|zip|rar|pdf)$', re.IGNORECASE)
TITLE_FALLBACK_PATTERN = re.compile(r'\b(?:v|vol|volume)\.?\s*-?\s*\d+(?:\.\d+)?', re.IGNORECASE)
TITLE_CLEANUP_PATTERNS = [
    re.compile(r'^(.*?)\s*(?<![A-Za-z])(?:v|vol)\.?\s*\d+(?:\.\d+)?', re.IGNORECASE),     # V01, Vol01, Vol. 1, Vol 1.5, Vol 1.25
    re.compile(r'^(.*?)\s*volume\.?\s*\d+(?:\.\d+)?', re.IGNORECASE),    # Volume 1, Volume 1.5
    re.compile(r'^(.*?)\s*(?<![A-Za-z])ch(?:apter)?\.?\s*\d+(?:\.\d+)?', re.IGNORECASE), # ch01, Ch 98.5, chapter 1, ch92.17
    re.compile(r'^(.*?)\s*(?<![A-Za-z])v\.?\s*\d+', re.IGNORECASE),     # v01
    # NEW: Handle combined Season/Side Story + Chapter with multi-decimal support (S01 C07.5, SS C15.17)
    re.compile(r'^(.*?)\s+(?:S\d+|SS\d*)\s+C\d+(?:\.\d+)?', re.IGNORECASE),
    # NEW: Handle standalone Season or Side Story markers (S01, SS, SS2)
    re.compile(r'^(.*?)\s+(?:S\d+|SS\d*)(?:\s|$|\-)', re.IGNORECASE),
    # NEW: Handle standalone Chapter markers WITH multi-decimal support (C001, C07.5, C92.17)
    re.compile(r'^(.*?)\s+C\d+(?:\.\d+)?', re.IGNORECASE),
    re.compile(r'^(.*?)\s*\d{4}', re.IGNORECASE),                        # year fallback
]
TRAILING_HYPHEN_PATTERN = re.compile(r'[\s\-]+$')
BRACKET_REMOVAL_PATTERN = re.compile(r'\s*\(.*?\)|\[.*?\]')
SCANLATOR_REMOVAL_PATTERN = re.compile(r'\s+(?:Digital|LuCaZ|1r0n|(?:\S+\s+)?\w*Scans?)\b.*$', re.IGNORECASE)
SPECIAL_CHARS_REMOVAL = re.compile(r'[^\w\s]')
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.avif', '.jxl', '.gif', '.bmp'}

# fields that belong to one file and survive when series-wide metadata is applied
FILE_FIELDS = ["Title", "Number", "Volume", "PageCount"]
