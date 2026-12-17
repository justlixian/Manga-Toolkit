"""seriesdb.py - saved series metadata and aliases (series.db, SQLite)."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from datetime import datetime

from settings import DATA_DIR
from cbzmeta.constants import WHITESPACE_PATTERN
from cbzmeta.log import log


class SeriesDatabase:
    """Class to handle series metadata database operations using a persistent connection"""
    
    def __init__(self, db_path=None):
        self.db_path = db_path or os.path.join(DATA_DIR, "series.db")
        # Create a single, persistent connection. check_same_thread=False allows background workers
        # (like the auto-match threaded functions) to safely query the database.
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        # Enable write-ahead logging (WAL) mode for better concurrent read/write performance
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.init_database()
    
    def __del__(self):
        """Ensure connection is closed when the object is destroyed"""
        if hasattr(self, 'conn'):
            try:
                self.conn.close()
            except Exception:
                pass

    def _normalize_series_name(self, series_name):
        """Remove decimal numbers from series name (e.g., '2.5' but keep '7th', 'Lv. 9999')"""
        if not series_name:
            return series_name
        
        normalized = re.sub(r'\b\d+\.\d+\b\s*', '', series_name)
        normalized = WHITESPACE_PATTERN.sub(' ', normalized).strip()
        
        return normalized
    
    def init_database(self):
        """Initialize the database with required tables"""
        cursor = self.conn.cursor()
        
        try:
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS series_metadata (
                    series_name TEXT PRIMARY KEY,
                    metadata_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            ''')
            
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS series_aliases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    series_name TEXT NOT NULL,
                    alias TEXT NOT NULL,
                    FOREIGN KEY (series_name) REFERENCES series_metadata (series_name) ON DELETE CASCADE,
                    UNIQUE(series_name, alias)
                )
            ''')
            
            self.conn.commit()
        except Exception as e:
            log.error(f"Error initializing database: {e}")
    
    def save_series_metadata(self, series_name, metadata):
        """Save or update series metadata in the database"""
        if not series_name or not series_name.strip():
            raise ValueError("Series name cannot be empty")
        
        series_name = self._normalize_series_name(series_name.strip())
        
        if not series_name:
            raise ValueError("Series name cannot be empty after normalization")
        
        metadata_json = json.dumps(metadata, ensure_ascii=False, indent=2)
        cursor = self.conn.cursor()
        
        try:
            cursor.execute('''
                INSERT INTO series_metadata 
                (series_name, metadata_json, updated_at) 
                VALUES (?, ?, ?)
                ON CONFLICT(series_name) DO UPDATE SET
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
            ''', (series_name, metadata_json, datetime.now().isoformat()))
            
            self.conn.commit()
            return True
        except Exception as e:
            log.error(f"Error saving series metadata: {e}")
            return False
    
    def load_series_metadata(self, series_name):
        """Load series metadata from the database"""
        if not series_name or not series_name.strip():
            return None
        
        series_name = series_name.strip()
        cursor = self.conn.cursor()
        
        try:
            cursor.execute(
                'SELECT metadata_json FROM series_metadata WHERE series_name = ?',
                (series_name,)
            )
            result = cursor.fetchone()
            
            if not result:
                # Saved names are normalized (e.g. '2.5' stripped), so retry with the normalized name
                normalized = self._normalize_series_name(series_name)
                if normalized and normalized != series_name:
                    cursor.execute(
                        'SELECT metadata_json FROM series_metadata WHERE series_name = ?',
                        (normalized,)
                    )
                    result = cursor.fetchone()
            
            if result:
                return json.loads(result[0])
            return None
        except Exception as e:
            log.error(f"Error loading series metadata: {e}")
            return None
       
    def delete_series(self, series_name):
        """Delete a series from the database (aliases are deleted automatically via CASCADE)"""
        if not series_name or not series_name.strip():
            return False
        
        series_name = series_name.strip()
        cursor = self.conn.cursor()
        
        try:
            # SQLite doesn't enforce ON DELETE CASCADE unless foreign_keys is on, so delete aliases explicitly
            cursor.execute('DELETE FROM series_aliases WHERE series_name = ?', (series_name,))
            cursor.execute('DELETE FROM series_metadata WHERE series_name = ?', (series_name,))
            deleted = cursor.rowcount > 0
            self.conn.commit()
            return deleted
        except Exception as e:
            log.error(f"Error deleting series metadata: {e}")
            return False
    
    def search_series(self, search_term):
        """Search for series by name (case-insensitive partial match)"""
        if not search_term or not search_term.strip():
            return []
        
        search_term = f"%{search_term.strip()}%"
        cursor = self.conn.cursor()
        
        try:
            cursor.execute(
                'SELECT series_name, updated_at FROM series_metadata WHERE series_name LIKE ? ORDER BY updated_at DESC',
                (search_term,)
            )
            return [(row[0], row[1]) for row in cursor.fetchall()]
        except Exception as e:
            log.error(f"Error searching series: {e}")
            return []
    
    def save_series_aliases(self, series_name, aliases):
        """Save aliases for a series (replaces all existing aliases)"""
        if not series_name or not series_name.strip():
            raise ValueError("Series name cannot be empty")
        
        series_name = series_name.strip()
        cursor = self.conn.cursor()
        
        try:
            cursor.execute('DELETE FROM series_aliases WHERE series_name = ?', (series_name,))
            
            if aliases:
                alias_data = [(series_name, alias.strip()) for alias in aliases if alias.strip()]
                cursor.executemany(
                    'INSERT INTO series_aliases (series_name, alias) VALUES (?, ?)',
                    alias_data
                )
            
            self.conn.commit()
            return True
        except Exception as e:
            log.error(f"Error saving series aliases: {e}")
            return False
    
    def load_series_aliases(self, series_name):
        """Load aliases for a series"""
        if not series_name or not series_name.strip():
            return []
        
        series_name = series_name.strip()
        cursor = self.conn.cursor()
        
        try:
            cursor.execute(
                'SELECT alias FROM series_aliases WHERE series_name = ? ORDER BY alias',
                (series_name,)
            )
            return [row[0] for row in cursor.fetchall()]
        except Exception as e:
            log.error(f"Error loading series aliases: {e}")
            return []
    
    def get_all_series_with_aliases(self):
        """Get all series with their aliases for matching"""
        cursor = self.conn.cursor()
        
        try:
            cursor.execute("""
                SELECT sm.series_name, sm.updated_at, GROUP_CONCAT(sa.alias, '|') as aliases
                FROM series_metadata sm
                LEFT JOIN series_aliases sa ON sm.series_name = sa.series_name
                GROUP BY sm.series_name, sm.updated_at
                ORDER BY sm.updated_at DESC
            """)
            
            results = []
            for row in cursor.fetchall():
                series_name = row[0]
                updated_at = row[1]
                aliases = row[2].split('|') if row[2] else []
                results.append((series_name, updated_at, aliases))
            return results
        except Exception as e:
            log.error(f"Error getting all series with aliases: {e}")
            return []

    def search_series_with_aliases(self, search_term):
        if not search_term or not search_term.strip():
            return self.get_all_series_with_aliases()
            
        search_pattern = f"%{search_term.strip()}%"
        cursor = self.conn.cursor()
        
        try:
            # Matches search term against series name OR any of its aliases
            cursor.execute("""
                SELECT sm.series_name, sm.updated_at, GROUP_CONCAT(sa.alias, '|') as aliases
                FROM series_metadata sm
                LEFT JOIN series_aliases sa ON sm.series_name = sa.series_name
                WHERE sm.series_name LIKE ? OR sm.series_name IN (
                    SELECT series_name FROM series_aliases WHERE alias LIKE ?
                )
                GROUP BY sm.series_name, sm.updated_at
                ORDER BY sm.updated_at DESC
            """, (search_pattern, search_pattern))
            
            results = []
            for row in cursor.fetchall():
                series_name = row[0]
                updated_at = row[1]
                aliases = row[2].split('|') if row[2] else []
                results.append((series_name, updated_at, aliases))
            return results
        except Exception as e:
            log.error(f"Error searching series with aliases: {e}")
            return []


_DB = None
_DB_LOCK = threading.Lock()


def get_db() -> SeriesDatabase:
    """The one shared database, opened on first use."""
    global _DB
    with _DB_LOCK:
        if _DB is None:
            _DB = SeriesDatabase()
        return _DB
