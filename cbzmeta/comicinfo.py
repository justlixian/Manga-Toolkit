"""comicinfo.py - reading and writing ComicInfo.xml inside .cbz files, undo log, AniList credits."""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import xml.etree.ElementTree as ET
import zipfile

import requests

from settings import DATA_DIR
from cbzmeta.constants import BACKUP_BEFORE_WRITE, IMAGE_EXTENSIONS
from cbzmeta.log import log

UNDO_PATH = os.path.join(DATA_DIR, "undo_last.json")
UNDO_LOG: dict = {}
UNDO_LOCK = threading.Lock()
OPTIONS = {"backup": BACKUP_BEFORE_WRITE}      # set from the Settings dialog


def create_comicinfo_xml(metadata):
    """Create ComicInfo.xml ensuring no string literal 'None' or '[]' values slip in"""
    comic_info = ET.Element("ComicInfo")
    comic_info.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    comic_info.set("xmlns:xsd", "http://www.w3.org/2001/XMLSchema")
    
    invalid_literals = {"none", "null", "[]", "{}"}
    
    for key, value in metadata.items():
        if value is not None:
            str_val = str(value).strip()
            # Prevent literal 'None' strings from writing to the XML
            if str_val == "(none)":
                ET.SubElement(comic_info, key)  # empty element = remove this tag
            elif str_val and str_val.lower() not in invalid_literals:
                element = ET.SubElement(comic_info, key)
                element.text = str_val
    
    xml_str = ET.tostring(comic_info, encoding='unicode', method='xml')
    return f'<?xml version="1.0" encoding="utf-8"?>\n{xml_str}'

def read_comicinfo(cbz_path):
    with zipfile.ZipFile(cbz_path) as z:
        if "ComicInfo.xml" in z.namelist():
            return z.read("ComicInfo.xml")
    return None

def merge_comicinfo(old, new_xml):
    """Overlay new tags on the existing ComicInfo so unlisted tags survive."""
    if old is None:
        return new_xml.replace("<Format />", "").replace("<AgeRating />", "")
    try:
        root = ET.fromstring(old)
    except ET.ParseError:
        return new_xml
    for child in ET.fromstring(new_xml.encode("utf-8")):
        for existing in root.findall(child.tag):
            root.remove(existing)
        if child.text:
            root.append(child)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")

def remember_for_undo(cbz_path, old):
    with UNDO_LOCK:
        UNDO_LOG[os.path.abspath(cbz_path)] = None if old is None else old.decode("latin-1")
        with open(UNDO_PATH, "w", encoding="utf-8") as f:
            json.dump(UNDO_LOG, f)

def write_comicinfo(cbz_path, data):
    """Replace (or with data=None, remove) ComicInfo.xml via a temp file."""
    temp_path = cbz_path + ".tmp"
    try:
        with zipfile.ZipFile(cbz_path) as src, zipfile.ZipFile(temp_path, "w") as dst:
            for item in src.infolist():
                if item.filename != "ComicInfo.xml":
                    dst.writestr(item, src.read(item.filename))
            if data is not None:
                dst.writestr("ComicInfo.xml", data, compress_type=zipfile.ZIP_DEFLATED)
        os.replace(temp_path, cbz_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

CREDIT_CACHE = {}

def anilist_credit_field(role):
    role = role.lower().strip()
    if role in ("editor", "editorial") or re.match(r"editing \(.*\)", role):
        return "Editor"
    if role == "lettering (english)" or role.startswith("touch-up art & lettering"):
        return "Letterer"
    if role == "translation" or role.startswith("translator (english"):
        return "Translator"
    return None

def fetch_anilist_credits(web):
    """Letterer, Editor and Translator only, using the AniList link in Web."""
    match = re.search(r"anilist\.co/manga/(\d+)", web or "")
    if not match:
        return {}
    media_id = int(match[1])
    if media_id not in CREDIT_CACHE:
        query = ("query($id:Int){Media(id:$id,type:MANGA){staff(perPage:25)"
                 "{edges{role node{name{full}}}}}}")
        try:
            response = requests.post("https://graphql.anilist.co",
                                     json={"query": query, "variables": {"id": media_id}}, timeout=6)
            response.raise_for_status()
            edges = response.json()["data"]["Media"]["staff"]["edges"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            log.warning(f"AniList credits lookup failed for {media_id}: {e}")
            return {}
        found = {}
        for edge in edges:
            field = anilist_credit_field(edge.get("role") or "")
            name = ((edge.get("node") or {}).get("name") or {}).get("full")
            if field and name and name not in found.setdefault(field, []):
                found[field].append(name)
        CREDIT_CACHE[media_id] = {k: ", ".join(v) for k, v in found.items() if v}
    return CREDIT_CACHE[media_id]

def insert_comicinfo_into_cbz(cbz_path, xml_data):
    """Insert ComicInfo.xml into a CBZ safely (always works on a temp copy, then swaps it in)."""
    temp_path = cbz_path + '.tmp'
    try:
        old = read_comicinfo(cbz_path)
        xml_data = merge_comicinfo(old, xml_data)
        remember_for_undo(cbz_path, old)
        if OPTIONS["backup"]:
            shutil.copy2(cbz_path, cbz_path + '.bak')

        with zipfile.ZipFile(cbz_path, 'r') as original:
            has_comicinfo = any(item.filename == "ComicInfo.xml" for item in original.infolist())

        if not has_comicinfo:
            # Fast path: raw file copy, then append one entry. No image is decompressed/recompressed.
            shutil.copyfile(cbz_path, temp_path)
            with zipfile.ZipFile(temp_path, 'a', compression=zipfile.ZIP_DEFLATED) as new_zip:
                new_zip.writestr("ComicInfo.xml", xml_data.encode('utf-8'))
        else:
            # An existing ComicInfo.xml has to be replaced, which needs a full rewrite
            with zipfile.ZipFile(cbz_path, 'r') as original:
                with zipfile.ZipFile(temp_path, 'w', compression=zipfile.ZIP_DEFLATED) as new_zip:
                    for item in original.infolist():
                        if item.filename != "ComicInfo.xml":
                            data = original.read(item.filename)
                            new_zip.writestr(item, data)
                    new_zip.writestr("ComicInfo.xml", xml_data.encode('utf-8'))
        
        os.replace(temp_path, cbz_path)
        log.info(f"Successfully inserted metadata into {cbz_path}")
    except Exception as e:
        log.error(f"Failed to insert metadata into {cbz_path}: {e}")
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise

def count_pages_in_cbz(path):
    try:
        with zipfile.ZipFile(path, 'r') as cbz:
            count = 0
            for name in cbz.namelist():
                if name.startswith('__MACOSX/'):
                    continue
                _, ext = os.path.splitext(name)
                if ext.lower() in IMAGE_EXTENSIONS:
                    count += 1
            return count
    except Exception as e:
        log.error(f"Error counting pages in {path}: {e}")
        return 0
