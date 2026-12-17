"""page.py - the Metadata screen: fetch series info from the local Mangabaka dump, edit it per file,
and write it into each .cbz's ComicInfo.xml.

Layout: file list on the left; on the right the search / match picker, the field-by-field form
(original value | new value) and the action bar.

All slow work (reading the dump, zip writes, page counting, AniList) runs on worker threads. Workers
never touch widgets: they `post()` a callable that the page runs on the main thread.
"""
from __future__ import annotations

import html
import os
import queue
import re
import threading
import traceback
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSplitter,
                               QStackedWidget, QVBoxLayout, QWidget)

import settings
import theme
from ui.widgets import Button, IconButton, Switch, card, muted
from util import natural_key

from cbzmeta import comicinfo, dump, logic, matching
from cbzmeta.constants import (AGE_RATING_OPTIONS, APOSTROPHE_MAP, FIELD_TOOLTIPS, FORMAT_OPTIONS,
                               MAX_WORKER_THREADS, METADATA_FIELDS)
from cbzmeta.dialogs import (AliasEditorDialog, SeriesManagerDialog, SettingsDialog, TextDialog)
from cbzmeta.filenames import (extract_chapter_from_filename, extract_volume_from_filename,
                               natural_sort_key, title_from_filename_fallback, title_from_path)
from cbzmeta.log import log
from cbzmeta.seriesdb import get_db

COMBO_FIELDS = {"AgeRating": AGE_RATING_OPTIONS, "Format": FORMAT_OPTIONS}
# fields that get a taller box even when they are short (lines)
MIN_LINES = {"Summary": 5, "Web": 4}
MAX_LINES = 14
ROW_MIN_H = 38
EDIT_STYLE = ('QPlainTextEdit { font-family: "Roboto", "Segoe UI Variable Text", "Segoe UI", '
              '"Noto Sans", sans-serif; font-size: 14px; padding: 3px 8px; border-radius: 8px; }')
WEB_SEP = "\n"          # links are shown one per line in the form and joined with ", " when written


def show_value(field: str, value: str) -> str:
    return value.replace(",", WEB_SEP) if field == "Web" else value


# ====================================================================== form widgets
class AutoEdit(QPlainTextEdit):
    """Plain text box that grows with its content (up to MAX_LINES, then scrolls)."""

    def __init__(self, readonly=False, min_lines=1):
        super().__init__()
        self.setReadOnly(readonly)
        self.setTabChangesFocus(True)
        self.setAcceptDrops(False)          # a dropped file would paste its path here
        self.setStyleSheet(EDIT_STYLE)
        self.document().setDocumentMargin(2)
        self.min_lines = min_lines
        self.setFixedHeight(ROW_MIN_H)
        self.on_resize = None

    def want_height(self) -> int:
        total = int(self.document().size().height()) or 1
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn if total > MAX_LINES else Qt.ScrollBarAlwaysOff)
        lines = max(self.min_lines, min(MAX_LINES, total))
        return max(ROW_MIN_H, lines * self.fontMetrics().lineSpacing() + 20)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.on_resize:
            QTimer.singleShot(0, self.on_resize)


class NoWheelCombo(QComboBox):
    """The mouse wheel scrolls the form instead of silently changing the value."""

    def wheelEvent(self, e):
        e.ignore()


class FieldRow:
    """One form row: label | original (read-only) | copy-> | new value | clear."""

    def __init__(self, page: "MetadataPage", field: str, grid: QGridLayout, row: int):
        tip = FIELD_TOOLTIPS.get(field, f"Metadata field: {field}")
        self.field = field
        self.label = QLabel(field)
        self.label.setToolTip(tip)
        self.before = AutoEdit(readonly=True, min_lines=MIN_LINES.get(field, 1))
        self.before.setToolTip(f"{field} currently inside the file (read-only)")
        self.copy_btn = IconButton("arrow_r", lambda f=field: page.copy_field(f), tooltip=
                                   f"Copy the original {field} into the new value", compact=True,
                                   size=16)
        if field in COMBO_FIELDS:
            self.after = NoWheelCombo()
            self.after.setEditable(True)
            self.after.setInsertPolicy(QComboBox.NoInsert)
            self.after.addItems(COMBO_FIELDS[field])
            self.after.lineEdit().setStyleSheet(
                "border: none; background: transparent; min-height: 0; padding: 0;")
            self.after.setFixedHeight(ROW_MIN_H)
            self.after.editTextChanged.connect(lambda _t, f=field: page.on_text_change(f))
            self.is_combo = True
        else:
            self.after = AutoEdit(min_lines=MIN_LINES.get(field, 1))
            self.after.textChanged.connect(lambda f=field: page.on_text_change(f))
            self.is_combo = False
            self.before.on_resize = self.after.on_resize = self.refit
            for box in (self.before, self.after):
                box.document().documentLayout().documentSizeChanged.connect(lambda _s: self.refit())
        self.after.setToolTip(tip)
        self.clear_btn = IconButton("close", lambda f=field: page.clear_field(f),
                                    tooltip=f"Clear {field}", compact=True, size=16)
        grid.addWidget(self.label, row, 0, Qt.AlignTop)
        grid.addWidget(self.before, row, 1)
        grid.addWidget(self.copy_btn, row, 2, Qt.AlignTop)
        grid.addWidget(self.after, row, 3)
        grid.addWidget(self.clear_btn, row, 4, Qt.AlignTop)
        self.label.setContentsMargins(0, 9, 0, 0)

    def refit(self):
        if self.is_combo:
            return
        h = max(self.before.want_height(), self.after.want_height())
        for box in (self.before, self.after):
            if box.height() != h:
                box.setFixedHeight(h)

    def get(self) -> str:
        return self.after.currentText() if self.is_combo else self.after.toPlainText().strip()

    def set_after(self, value: str):
        if self.is_combo:
            self.after.setEditText(value)
        else:
            self.after.setPlainText(value)

    def set_before(self, value: str):
        self.before.setPlainText(value)


# ====================================================================== the page
class MetadataPage(QWidget):
    def __init__(self, app, saved: dict):
        super().__init__()
        self.app = app
        self.q: queue.Queue = queue.Queue()
        self.cancel_ev = threading.Event()
        self.setAcceptDrops(True)

        # ---- options (config.json; older standalone settings.json is used for first-time defaults)
        legacy = settings.load_json(os.path.join(settings.DATA_DIR, "settings.json"), {})
        legacy = legacy if isinstance(legacy, dict) else {}

        def opt(key, old_key, default, kind):
            v = saved.get(key, legacy.get(old_key, default))
            return v if isinstance(v, kind) else default

        self.backup = opt("md_backup", "backup", False, bool)
        self.use_folder_name = opt("md_folder_name", "folder_name", True, bool)
        self.threads = min(max(opt("md_threads", "threads", 0, int), 0), 16)
        self.last_folder = opt("md_last_folder", "last_folder", "", str)
        self.mode = "individual" if saved.get("md_mode") == "individual" else "batch"
        comicinfo.OPTIONS["backup"] = self.backup

        # ---- state (same shape as the standalone tool)
        self.fields = METADATA_FIELDS
        self.cbz_paths: list = []
        self.file_metadata: dict = {}
        self.original_metadata: dict = {}
        self.current_index = 0
        self.metadata_options: list = []
        self.individual_metadata_cache: dict = {}
        self.dropdown_selection_per_file: dict = {}
        self.busy = False
        self._populating = False
        self._gen = 0                 # bumped on every load, so late results from old loads are ignored
        self._sel_token = 0
        self._skip_confirm = False
        self._index_started = False

        self._build()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(40)

    # ================================================================== building the UI
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 18, 28, 14)
        root.setSpacing(12)

        # ---- toolbar
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.open_folder_btn = Button("Open folder", "filled", "folder", self.browse_folder)
        self.open_files_btn = Button("Open files", "tonal", "files", self.browse_files)
        self.db_btn = Button("Series database  \u25BE", "tonal")
        self.db_btn.setStyleSheet("QPushButton::menu-indicator { image: none; width: 0; }")
        menu = QMenu(self.db_btn)
        for text, fn in (("Save series + aliases", lambda: self.save_current_series(True)),
                         ("Save series (quick)", self.save_current_series),
                         ("Load series...", self.load_series_from_db),
                         ("Match this file", self.match_current_file),
                         ("Match all files", self.match_all_files)):
            menu.addAction(text, fn)
        self.db_btn.setMenu(menu)
        self.import_btn = Button("Import XML", "outlined", command=self.import_comicinfo)
        self.import_btn.setToolTip("Apply one ComicInfo.xml to every loaded file")
        self.undo_btn = Button("Undo last write", "outlined", "undo", self.undo_last_write)
        self.settings_btn = Button("Settings", "text", command=self.open_settings)
        for w in (self.open_folder_btn, self.open_files_btn):
            bar.addWidget(w)
        bar.addStretch()
        for w in (self.db_btn, self.import_btn, self.undo_btn, self.settings_btn):
            bar.addWidget(w)
        root.addLayout(bar)

        # ---- split: files | find + form
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(10)
        root.addWidget(self.split, 1)

        left = card(margins=(8, 8, 8, 8))
        self.stack = QStackedWidget()
        self.drop_hint = muted("Drag and drop .cbz files or folders here,\nor use Open folder / Open files.")
        self.drop_hint.setAlignment(Qt.AlignCenter)
        self.files = QListWidget()
        self.files.setUniformItemSizes(True)
        self.files.currentRowChanged.connect(self.on_file_select)
        self.stack.addWidget(self.drop_hint)
        self.stack.addWidget(self.files)
        left.lay.addWidget(self.stack)
        left.setMinimumWidth(200)
        self.left_card = left
        self.split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(10)
        self.split.addWidget(right)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 4)
        self.split.setSizes([260, 900])

        find = card(spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.title = QLineEdit()
        self.title.setPlaceholderText("Series title to search for")
        self.title.setAcceptDrops(False)
        self.title.returnPressed.connect(self.fetch_metadata_smart)
        self.refetch_btn = Button("Re-fetch", "outlined", command=self.fetch_metadata_for_current_file)
        self.fetch_btn = Button("Fetch metadata", "filled", command=self.fetch_metadata_smart)
        row.addWidget(self.title, 1)
        row.addWidget(self.refetch_btn)
        row.addWidget(self.fetch_btn)
        find.lay.addLayout(row)

        modes = QHBoxLayout()
        modes.setSpacing(8)
        group = QButtonGroup(self)
        self.mode_btns = {}
        for key, text in (("batch", "Same metadata for all files"), ("individual", "Different per file")):
            b = Button(text, "segment")
            b.setCheckable(True)
            group.addButton(b)
            b.clicked.connect(lambda _=False, k=key: setattr(self, "mode", k))
            modes.addWidget(b)
            self.mode_btns[key] = b
        self.mode_btns[self.mode].setChecked(True)
        modes.addStretch()
        find.lay.addLayout(modes)

        self.combo = QComboBox()
        self.combo.setPlaceholderText("Matches appear here after fetching")
        self.combo.activated.connect(self.update_metadata_from_dropdown)
        find.lay.addWidget(self.combo)
        self.index_lbl = muted("")
        find.lay.addWidget(self.index_lbl)
        self.index_bar = QProgressBar()
        self.index_bar.setTextVisible(False)
        self.index_bar.hide()
        find.lay.addWidget(self.index_bar)
        self.dump_btn = Button("Download / update dump", "outlined", command=self.update_dump, compact=True)
        find.lay.addWidget(self.dump_btn)
        rl.addWidget(find)

        # ---- form tools
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.bulk = Switch("Bulk edit")
        self.bulk.setToolTip("When on, editing a field changes it in every loaded file")
        self.copy_all_btn = Button("Copy all originals", "outlined", command=self.copy_all_fields)
        self.clear_all_btn = Button("Clear all", "outlined", command=self.clear_all_fields)
        tools.addWidget(self.bulk)
        tools.addStretch()
        tools.addWidget(self.copy_all_btn)
        tools.addWidget(self.clear_all_btn)
        rl.addLayout(tools)

        # ---- the form
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner.setObjectName("root")
        grid = QGridLayout(inner)
        grid.setContentsMargins(0, 0, 8, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnMinimumWidth(0, 130)
        for col, text in ((0, "Field"), (1, "Original"), (3, "New value")):
            head = muted(text)
            head.setStyleSheet("font-weight: 600;")
            grid.addWidget(head, 0, col)
        self.rows = {f: FieldRow(self, f, grid, i + 1) for i, f in enumerate(self.fields)}
        grid.setRowStretch(len(self.fields) + 1, 1)
        scroll.setWidget(inner)
        rl.addWidget(scroll, 1)

        # ---- busy bar (progress for long jobs)
        self.busy_box = QWidget()
        bl = QVBoxLayout(self.busy_box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        brow = QHBoxLayout()
        self.busy_lbl = QLabel("")
        brow.addWidget(self.busy_lbl, 1)
        self.cancel_btn = Button("Cancel", "outlined", command=self.cancel_ev.set, compact=True)
        brow.addWidget(self.cancel_btn)
        bl.addLayout(brow)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        bl.addWidget(self.bar)
        self.busy_box.hide()
        rl.addWidget(self.busy_box)

        # ---- actions
        self.status = muted("")
        rl.addWidget(self.status)
        act = QHBoxLayout()
        act.setSpacing(8)
        self.web_btn = Button("Refresh from ID", "outlined", command=self.refresh_metadata_from_web_url)
        self.web_btn.setToolTip("Re-read the series from the dump using the Mangabaka link in Web")
        self.do_all_btn = Button("Do all", "tonal", command=self.do_all_operations)
        self.do_all_btn.setToolTip("Fill volume, chapter, title and page count, then save the series")
        self.insert_btn = Button("Insert into CBZs", "filled", command=self.insert_metadata)
        act.addStretch()
        for w in (self.web_btn, self.do_all_btn, self.insert_btn):
            act.addWidget(w)
        rl.addLayout(act)

        self._lockable = [self.dump_btn, self.open_folder_btn, self.open_files_btn, self.db_btn, self.import_btn,
                          self.undo_btn, self.settings_btn, self.files, self.title, self.refetch_btn,
                          self.fetch_btn, self.combo, self.copy_all_btn, self.clear_all_btn,
                          self.web_btn, self.do_all_btn, self.insert_btn, self.bulk,
                          *self.mode_btns.values()]

    # ================================================================== page API (used by app.py)
    def settings(self) -> dict:
        return {"md_backup": self.backup, "md_folder_name": self.use_folder_name,
                "md_threads": self.threads, "md_mode": self.mode, "md_last_folder": self.last_folder}

    def on_theme(self):
        pass

    def shutdown(self):
        self.cancel_ev.set()

    def showEvent(self, e):
        super().showEvent(e)
        if not self._index_started:                  # warm up the dump index while the user looks around
            self._index_started = True
            self.index_lbl.setText("Loading series index...")
            self.dump_btn.setEnabled(False)
            self._run(dump.ensure_loaded, self._index_done,
                      lambda *a: self.post(self._index_progress, *a))

    def _index_progress(self, cur: int, total: int, text: str):
        self.index_lbl.setText(f"{text}...")
        self.index_bar.setRange(0, 1000)
        self.index_bar.setValue(cur * 1000 // max(total, 1))
        self.index_bar.show()

    def update_dump(self):
        self.set_busy(True, "Connecting to MangaBaka...", cancellable=True)
        self._run(dump.download_dump, self._dump_done,
                  lambda *a: self.post(self.progress, *a), self.cancel_ev)

    def _dump_done(self, count, err):
        self.set_busy(False)
        if isinstance(err, dump.DownloadCancelled):
            self.say("Download cancelled.")
        elif err:
            self.say(f"Could not update the dump: {err}")
        else:
            self._index_done(count, None)
            self.say("Dump updated.")

    def _index_done(self, count, err):
        self.index_bar.hide()
        self.dump_btn.setEnabled(not self.busy)
        if err:
            self.index_lbl.setText(f"Could not read series.jsonl: {err}")
        elif count:
            self.index_lbl.setText(f"Series index ready: {count:,} series.")
        else:
            self.index_lbl.setText("series.jsonl was not found, so Fetch can't search. Use Download below "
                                   "(saved series still work).")

    # ================================================================== threads
    def post(self, fn, *args):
        """From a worker thread: run fn(*args) on the main thread."""
        self.q.put((fn, args))

    def poll(self):
        for _ in range(300):
            try:
                fn, args = self.q.get_nowait()
            except queue.Empty:
                return
            try:
                fn(*args)
            except Exception:  # noqa: BLE001
                settings.log_error(traceback.format_exc())

    def _run(self, work, done, *args):
        """work(*args) on a thread, then done(result, error) on the main thread."""
        def job():
            try:
                res, err = work(*args), None
            except Exception as e:  # noqa: BLE001
                log.error(f"{getattr(work, '__name__', 'job')} failed: {e}", exc_info=True)
                res, err = None, e
            self.post(done, res, err)
        threading.Thread(target=job, daemon=True).start()

    def set_busy(self, active: bool, text: str = "", cancellable: bool = False):
        self.busy = active
        for w in self._lockable:
            w.setEnabled(not active)
        self.busy_box.setVisible(active)
        self.cancel_btn.setVisible(active and cancellable)
        if active:
            self.cancel_ev.clear()
            self.busy_lbl.setText(text)
            self.bar.setRange(0, 0)

    def progress(self, cur: int, total: int, text: str):
        if self.busy:
            self.bar.setRange(0, max(total, 1))
            self.bar.setValue(cur)
            self.busy_lbl.setText(text)

    def say(self, text: str):
        self.status.setText(text)

    # ================================================================== opening files
    def browse_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select CBZ files", self.start_dir(),
                                                "CBZ files (*.cbz)")
        if paths:
            self.load_items(paths)

    def browse_folder(self):
        folder = self.app.folder_value()      # the shared parent folder; ask only if it isn't set
        if not folder or not os.path.isdir(folder):
            folder = QFileDialog.getExistingDirectory(self, "Select a folder containing CBZs",
                                                      self.start_dir())
            if folder:
                self.app.folder.setText(os.path.normpath(folder))
        if folder:
            self.last_folder = folder
            self.load_items([folder])

    def start_dir(self) -> str:
        for d in (self.last_folder, self.app.folder_value()):
            if d and os.path.isdir(d):
                return d
        return ""

    @staticmethod
    def collect_cbz(items):
        """(cbz files, non-cbz files skipped) from files and folders (folders searched recursively)."""
        found, skipped = [], []
        for item in items:
            if os.path.isfile(item):
                (found if item.lower().endswith(".cbz") else skipped).append(item)
            elif os.path.isdir(item):
                for root, _dirs, files in os.walk(item):
                    found.extend(os.path.join(root, f) for f in files if f.lower().endswith(".cbz"))
        return found, skipped

    def load_items(self, items):
        self.say("Looking for .cbz files...")
        self._run(self.collect_cbz, self._items_found, list(items))

    def _items_found(self, res, err):
        if err or not res:
            self.say("Could not read that location.")
            return
        found, skipped = res
        if found:
            self._process_cbz_files(found)
            note = f"Loaded {len(found)} CBZ file(s)."
            if skipped:
                note += f" Skipped {len(skipped)} other file(s)."
            self.say(note)
        else:
            self.say("No .cbz files found there.")

    # ---- drag and drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.left_card.setStyleSheet(f"QFrame#card {{ border: 2px solid {theme.PRIMARY}; }}")

    def dragLeaveEvent(self, e):
        self.left_card.setStyleSheet("")

    def dropEvent(self, e):
        self.left_card.setStyleSheet("")
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths and not self.busy:
            self.load_items(paths)
            e.acceptProposedAction()

    # ================================================================== file list + loading
    def _process_cbz_files(self, paths):
        if not paths:
            return
        self._gen += 1
        self.cbz_paths = sorted(paths, key=natural_sort_key)
        self.individual_metadata_cache.clear()
        self.dropdown_selection_per_file.clear()
        self.metadata_options = []
        self.combo.clear()

        self.files.blockSignals(True)
        self.files.clear()
        for path in self.cbz_paths:
            self.files.addItem(self._display_name(path))
        self.files.setCurrentRow(0)
        self.files.blockSignals(False)
        self.stack.setCurrentWidget(self.files)

        first = self._title_for(self.cbz_paths[0])
        if first:
            self.title.setText(first.translate(APOSTROPHE_MAP))
        empty = {f: "" for f in self.fields}
        self.file_metadata = {p: dict(empty) for p in self.cbz_paths}
        self.original_metadata = {p: dict(empty) for p in self.cbz_paths}
        self.current_index = 0
        self.load_metadata(0)
        gen, paths_now = self._gen, list(self.cbz_paths)
        threading.Thread(target=self._xml_loader, args=(gen, paths_now), daemon=True).start()

    @staticmethod
    def _display_name(path: str) -> str:
        folder = os.path.basename(os.path.dirname(path))
        name = os.path.basename(path)
        return f"{folder}/{name}" if folder else name

    def _update_file_indicators(self):
        for i, path in enumerate(self.cbz_paths):
            item = self.files.item(i)
            if item is not None:
                mark = "\u2713 " if path in self.individual_metadata_cache else ""
                item.setText(mark + self._display_name(path))

    def _xml_loader(self, gen, paths):
        """Read each file's ComicInfo.xml in the background."""
        for path in paths:
            if gen != self._gen:
                return
            try:
                with zipfile.ZipFile(path, "r") as cbz:
                    if "ComicInfo.xml" not in set(cbz.namelist()):
                        continue
                    with cbz.open("ComicInfo.xml") as fh:
                        root = ET.parse(fh).getroot()
                found = {}
                for field in self.fields:
                    el = root.find(field)
                    if el is not None and el.text:
                        found[field] = el.text.strip()
                if found:
                    self.post(self._xml_loaded, gen, path, found)
            except Exception as e:  # noqa: BLE001
                log.warning(f"Failed to read ComicInfo.xml from {path}: {e}")

    def _xml_loaded(self, gen, path, found):
        if gen != self._gen or path not in self.original_metadata:
            return
        self.original_metadata[path].update(found)        # only the "original" side; new values stay blank
        if self.cbz_paths and path == self.cbz_paths[self.current_index]:
            self.load_metadata(self.current_index)

    def on_file_select(self, row: int):
        if row < 0 or row >= len(self.cbz_paths):
            return
        self.save_current_metadata()
        self.load_metadata(row)
        self.populate_dropdown_for_current_file()
        if self.mode == "individual":
            title = self._title_for(self.cbz_paths[row])
            if title:
                self.title.setText(title.translate(APOSTROPHE_MAP))

    def _title_for(self, path: str):
        return title_from_path(path, self.use_folder_name)

    # ================================================================== form <-> data
    def load_metadata(self, idx: int):
        if not self.cbz_paths or idx >= len(self.cbz_paths):
            return
        self.current_index = idx
        path = self.cbz_paths[idx]
        before = self.original_metadata.get(path, {})
        after = self.file_metadata.get(path, {})
        self._populating = True
        try:
            for field, row in self.rows.items():
                row.set_before(show_value(field, before.get(field, "")))
                row.set_after(show_value(field, after.get(field, "")))
        finally:
            self._populating = False
        for row in self.rows.values():
            row.refit()

    def save_current_metadata(self):
        """Form -> data for the file on screen."""
        if not self.cbz_paths or self.current_index >= len(self.cbz_paths):
            return
        path = self.cbz_paths[self.current_index]
        self.file_metadata.setdefault(path, {}).update({f: r.get() for f, r in self.rows.items()})

    def on_text_change(self, field: str):
        """The user edited a field: store it for this file, or for every file with Bulk edit on."""
        if self._populating or not self.cbz_paths:
            return
        value = self.rows[field].get()
        if self.bulk.isChecked():
            targets = self.cbz_paths
        elif self.current_index < len(self.cbz_paths):
            targets = [self.cbz_paths[self.current_index]]
        else:
            return
        for path in targets:
            if path in self.file_metadata:
                self.file_metadata[path][field] = value

    def _targets(self):
        if not self.cbz_paths or self.current_index >= len(self.cbz_paths):
            return []
        return self.cbz_paths if self.bulk.isChecked() else [self.cbz_paths[self.current_index]]

    def copy_field(self, field: str):
        targets = self._targets()
        if not targets:
            return
        for path in targets:
            if path in self.file_metadata:
                self.file_metadata[path][field] = self.original_metadata.get(path, {}).get(field, "")
        self._populating = True
        try:
            cur = self.original_metadata.get(self.cbz_paths[self.current_index], {})
            self.rows[field].set_after(show_value(field, cur.get(field, "")))
        finally:
            self._populating = False
        self.rows[field].refit()

    def clear_field(self, field: str):
        targets = self._targets()
        if not targets:
            return
        for path in targets:
            if path in self.file_metadata:
                self.file_metadata[path][field] = ""
        self._populating = True
        try:
            self.rows[field].set_after("")
        finally:
            self._populating = False
        self.rows[field].refit()

    def copy_all_fields(self):
        for field in self.fields:
            self.copy_field(field)

    def clear_all_fields(self):
        for field in self.fields:
            self.clear_field(field)

    # ================================================================== fetching
    def _need_index(self) -> bool:
        if dump.ensure_loaded():
            return True
        raise FileNotFoundError("series.jsonl was not found. Put it next to the exe and try again.")

    def _search(self, title: str) -> list:
        self._need_index()
        return logic.sort_options(dump.get_metadata_from_dump(title))

    def fetch_metadata_smart(self):
        if self.busy:
            return
        if self.mode == "batch":
            self.fetch_metadata_batch()
        else:
            self.fetch_metadata_individual()

    def _fill_combo(self, options: list, current: int = 0):
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItems([logic.option_label(m) for m in options])
        if options:
            self.combo.setCurrentIndex(min(current, len(options) - 1))
        self.combo.blockSignals(False)

    def fetch_metadata_batch(self):
        title = html.unescape(self.title.text().strip())
        title = title.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
        if not title:
            self.say("Enter a series title first.")
            return
        if not self.cbz_paths:
            self.say("Load some CBZ files first.")
            return
        self.set_busy(True, f"Searching for '{title}'...")
        self._run(self._search, lambda res, err, t=title: self._batch_found(t, res, err), title)

    def _batch_found(self, title, options, err):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Fetch failed", str(err))
            return
        if not options:
            QMessageBox.information(self, "No matches", f"No metadata found for: {title}")
            return
        self.metadata_options = options
        self._fill_combo(options)
        self.update_metadata_from_dropdown(0)
        self.say(f"Found {len(options)} match(es) for '{title}'. The first is applied; "
                 "use the list to pick another." if len(options) > 1
                 else f"Found 1 match for '{title}' and applied it.")

    # ---- individual mode: every file looks up its own title
    def fetch_metadata_individual(self):
        if not self.cbz_paths:
            QMessageBox.critical(self, "Fetch", "No CBZ files loaded.")
            return
        preview = [f"{os.path.basename(p)}  \u2192  '{self._title_for(p)}'" for p in self.cbz_paths[:3]]
        text = "Titles will be taken from the file names like this:\n\n" + "\n".join(preview)
        if len(self.cbz_paths) > 3:
            text += f"\n... and {len(self.cbz_paths) - 3} more files"
        if QMessageBox.question(self, "Confirm title extraction",
                                text + "\n\nFetch metadata for ALL files?") != QMessageBox.Yes:
            return
        titles = {p: self._title_for(p) for p in self.cbz_paths}
        self.set_busy(True, "Fetching...")
        self._run(self._individual_worker, self._individual_done, list(self.cbz_paths), titles)

    def _individual_worker(self, paths, titles):
        self._need_index()
        cache, results, no_title, no_match = {}, {}, [], []
        for i, path in enumerate(paths):
            name = os.path.basename(path)
            self.post(self.progress, i, len(paths), f"Searching: {name} ({i + 1}/{len(paths)})")
            title = titles[path]
            if not title or len(title.strip()) < 2:
                no_title.append(name)
                continue
            try:
                if title not in cache:
                    opts = dump.get_metadata_from_dump(title)
                    cache[title] = logic.sort_options(opts) if opts else opts
                if cache[title]:
                    results[path] = (title, cache[title])
                else:
                    no_match.append(name)
            except Exception as e:  # noqa: BLE001
                no_match.append(f"{name} (error: {e})")
                log.error(f"Error fetching metadata for {name}: {e}")
        return results, no_title, no_match

    def _individual_done(self, res, err):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Fetch failed", str(err))
            return
        results, no_title, no_match = res
        self.individual_metadata_cache = {}
        for path, (title, options) in results.items():
            self.individual_metadata_cache[path] = {"options": options, "title_used": title}
            self.dropdown_selection_per_file[path] = 0
            self.file_metadata[path] = logic.combine(self.file_metadata.get(path, {}), options[0],
                                                     path, self.fields)
        lines = []
        if results:
            lines.append(f"Fetched metadata for {len(results)}/{len(self.cbz_paths)} files.")
        for label, names in (("Could not read a title from", no_title), ("No metadata found for", no_match)):
            if names:
                lines.append(f"\n{label} {len(names)} file(s):")
                lines += [f"  - {n}" for n in names[:5]]
                if len(names) > 5:
                    lines.append(f"  ... and {len(names) - 5} more")
        if not results:
            lines += ["", "Tips: make sure the file names contain the series title, drop extra tags "
                      "like [Group], or use 'Same metadata for all files' for one series."]
        self._update_file_indicators()
        self.load_metadata(self.current_index)
        self.populate_dropdown_for_current_file()
        if no_title or no_match or not results:
            QMessageBox.information(self, "Fetch complete" if results else "No results", "\n".join(lines))
        self.say(lines[0] if lines else "")

    def fetch_metadata_for_current_file(self):
        """Re-fetch for the selected file (and every file that shares its title)."""
        if self.busy or not self.cbz_paths or self.current_index >= len(self.cbz_paths):
            return
        path = self.cbz_paths[self.current_index]
        base_title = self._title_for(path)
        title = self.title.text().strip() or base_title
        if QMessageBox.question(self, "Re-fetch metadata",
                                f"Re-fetch metadata for\n{os.path.basename(path)}\n\nTitle: '{title}'?\n\n"
                                "This updates ALL files sharing this title.") != QMessageBox.Yes:
            return
        self.set_busy(True, f"Searching for '{title}'...")
        self._run(self._search, lambda res, err: self._refetch_done(path, base_title, title, res, err),
                  title)

    def _refetch_done(self, path, base_title, title, options, err):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Re-fetch failed", str(err))
            return
        if not options:
            QMessageBox.information(self, "No matches", f"No metadata found for: {title}")
            return
        files = [path]
        for other in self.cbz_paths:
            if other == path:
                continue
            used = self.individual_metadata_cache.get(other, {}).get("title_used")
            if self._title_for(other) == base_title or (title and used == title):
                files.append(other)
        for other in files:
            self.individual_metadata_cache[other] = {"options": options, "title_used": title}
            self.dropdown_selection_per_file[other] = 0
            self.file_metadata[other] = logic.combine(self.file_metadata.get(other, {}), options[0],
                                                      other, self.fields)
        self.populate_dropdown_for_current_file()
        self._update_file_indicators()
        self.load_metadata(self.current_index)
        self.say(f"Updated metadata for {len(files)} file(s) matching '{title}'.")

    def populate_dropdown_for_current_file(self):
        """Individual mode: the picker shows the matches of the file on screen."""
        if self.mode != "individual" or not self.cbz_paths or self.current_index >= len(self.cbz_paths):
            return
        path = self.cbz_paths[self.current_index]
        cache = self.individual_metadata_cache.get(path)
        if not cache:
            return
        self.metadata_options = cache.get("options", [])
        self._fill_combo(self.metadata_options, self.dropdown_selection_per_file.get(path, 0))

    # ---- picking a match
    def update_metadata_from_dropdown(self, idx: int):
        if idx < 0 or idx >= len(self.metadata_options):
            return
        self._sel_token += 1
        token = self._sel_token
        selected = dict(self.metadata_options[idx])
        self._run(self._with_credits, lambda res, err: self._option_ready(token, idx, res, err), selected)

    @staticmethod
    def _with_credits(selected: dict) -> dict:
        if "Web" in selected:
            selected["Web"] = dump.clean_links(selected["Web"])
            selected.update(comicinfo.fetch_anilist_credits(selected["Web"]))
        return selected

    def _option_ready(self, token, idx, selected, err):
        if token != self._sel_token or err or selected is None or not self.cbz_paths:
            return
        if self.mode == "batch":
            targets = list(self.cbz_paths)
        else:
            current = self.cbz_paths[self.current_index]
            used = self.individual_metadata_cache.get(current, {}).get("title_used")
            targets = [current]
            if used:
                targets += [p for p, d in self.individual_metadata_cache.items()
                            if d.get("title_used") == used and p != current]
        for path in targets:
            self.dropdown_selection_per_file[path] = idx
            self.file_metadata[path] = logic.combine(self.file_metadata.get(path, {}), selected, path,
                                                     self.fields, fill_volume=True)
        self.load_metadata(self.current_index)

    # ---- refresh from the Mangabaka ID in the Web field
    def refresh_metadata_from_web_url(self):
        if self.busy or not self.cbz_paths:
            return
        by_id: dict = {}
        for path in self.cbz_paths:
            web = self.file_metadata.get(path, {}).get("Web") or self.original_metadata.get(path, {}).get("Web", "")
            m = re.search(r"mangabaka\.(?:org|dev)/(?:manga/)?(\d+)", web or "", re.IGNORECASE)
            if m:
                by_id.setdefault(m.group(1), []).append(path)
        if not by_id:
            QMessageBox.information(self, "Refresh", "No Mangabaka links (.org or .dev) found in the loaded files.")
            return
        self.set_busy(True, "Refreshing from the dump...")
        self._run(self._fetch_by_ids, lambda res, err: self._refresh_done(by_id, res, err), list(by_id))

    def _fetch_by_ids(self, ids):
        self._need_index()
        return {i: dump.get_metadata_from_dump_by_id(i) for i in ids}

    def _refresh_done(self, by_id, fetched, err):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Refresh failed", str(err))
            return
        updated, failed = 0, []
        for entry_id, paths in by_id.items():
            meta = fetched.get(entry_id)
            if not meta:
                failed.append(entry_id)
                continue
            for path in paths:
                self.file_metadata[path] = logic.combine(self.file_metadata.get(path, {}), meta, path,
                                                         self.fields)
                opts = self.individual_metadata_cache.get(path, {}).get("options")
                if opts:
                    opts[0] = meta
            updated += len(paths)
        self.load_metadata(self.current_index)
        self.populate_dropdown_for_current_file()
        if failed:
            QMessageBox.warning(self, "Refresh partly done",
                                f"Updated {updated} file(s).\n\nNo dump entry for ID: {', '.join(failed)}")
        else:
            self.say(f"Refreshed {updated} file(s) across {len(by_id)} series from their Web IDs.")

    # ================================================================== series database
    def save_current_series(self, prompt_aliases: bool = False):
        if not self.cbz_paths:
            QMessageBox.critical(self, "Save series", "No CBZ files loaded.")
            return
        self.save_current_metadata()
        db = get_db()
        to_save: dict = {}
        if self.mode == "batch":
            path = self.cbz_paths[min(self.current_index, len(self.cbz_paths) - 1)]
            meta = self.file_metadata.get(path, {})
            name = (meta.get("Series") or "").strip()
            if not name:
                name, ok = QInputDialog.getText(self, "Series name", "Enter the series name:",
                                                text=self.title.text().strip())
                if not ok or not name.strip():
                    return
                name = name.strip()
            to_save[name] = meta
        else:
            for path in self.cbz_paths:
                meta = self.file_metadata.get(path, {})
                name = (meta.get("Series") or "").strip() or self._title_for(path)
                if name and name not in to_save:
                    to_save[name] = meta
        if not to_save:
            QMessageBox.warning(self, "Save series", "No valid series names found to save.")
            return

        saved, failed = 0, 0
        for name, meta in to_save.items():
            try:
                if db.save_series_metadata(name, logic.series_template(meta)):
                    saved += 1
                    if prompt_aliases:
                        dlg = AliasEditorDialog(self, name, db.load_series_aliases(name))
                        dlg.exec()
                        if dlg.result is not None:
                            db.save_series_aliases(name, dlg.result)
                else:
                    failed += 1
            except Exception as e:  # noqa: BLE001
                log.error(f"Error saving series '{name}': {e}")
                failed += 1
        if saved:
            self.say(f"Saved '{next(iter(to_save))}' to the series database." if len(to_save) == 1
                     else f"Saved {saved} series to the database.")
        if failed:
            QMessageBox.warning(self, "Save series", f"Failed to save {failed} series. See cbz_metadata.log.")

    def load_series_from_db(self):
        dlg = SeriesManagerDialog(self, get_db())
        if dlg.exec() != dlg.Accepted:
            return
        if dlg.match_mode:
            if dlg.load_to_all:
                self.match_all_files()
            else:
                self.match_current_file()
            return
        name = dlg.selected_series
        meta = get_db().load_series_metadata(name) if name else None
        if not name or not meta:
            QMessageBox.critical(self, "Load series", f"Could not load the metadata for '{name}'.")
            return
        if not self.cbz_paths:
            QMessageBox.warning(self, "Load series", "Load some CBZ files first, then apply the series.")
            return
        if dlg.load_to_all:
            targets, where = list(self.cbz_paths), f"all {len(self.cbz_paths)} files"
        else:
            targets = [self.cbz_paths[self.current_index]]
            where = f"'{os.path.basename(targets[0])}'"
        for path in targets:
            self.file_metadata[path] = logic.apply_series(self.file_metadata.get(path, {}), meta,
                                                          os.path.basename(path))
        self.load_metadata(self.current_index)
        self.say(f"Loaded '{name}' into {where}.")

    # ---- auto-matching files to saved series
    def match_current_file(self):
        if not self.cbz_paths or self.current_index >= len(self.cbz_paths):
            QMessageBox.warning(self, "Match", "No file selected.")
            return
        self._start_match([self.cbz_paths[self.current_index]], single=True)

    def match_all_files(self):
        if not self.cbz_paths:
            QMessageBox.warning(self, "Match", "No CBZ files loaded.")
            return
        self._start_match(list(self.cbz_paths), single=False)

    def _start_match(self, paths, single: bool):
        if self.busy:
            return
        db = get_db()
        if not db.get_all_series_with_aliases():
            QMessageBox.warning(self, "Match", "There are no saved series yet.")
            return
        titles = {p: self._title_for(p) for p in paths}
        self.set_busy(True, "Matching against saved series...")
        self._run(self._match_worker, lambda res, err: self._match_done(single, res, err), paths, titles)

    @staticmethod
    def _match_worker(paths, titles):
        db = get_db()
        variants = matching.build_variants(db, db.get_all_series_with_aliases())
        metas, out = {}, []
        for path in paths:
            title = titles[path]
            best = matching.find_best_match(title, variants) if title else None
            meta = None
            if best:
                if best not in metas:
                    metas[best] = db.load_series_metadata(best)
                meta = metas[best]
            out.append((path, title, best, meta))
        return out

    def _match_done(self, single, results, err):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Match failed", str(err))
            return
        lines, matched = [], 0
        for path, title, best, meta in results:
            name = os.path.basename(path)
            if not title:
                lines.append(f"{name} - could not read a title")
            elif not best:
                lines.append(f"{name} - no match found (title: '{title}')")
            elif not meta:
                lines.append(f"{name} - could not load '{best}'")
            else:
                self.file_metadata[path] = logic.apply_series(self.file_metadata.get(path, {}), meta, name)
                lines.append(f"{name}  \u2192  {best}")
                matched += 1
        self.load_metadata(self.current_index)
        if single:
            text = lines[0]
            QMessageBox.information(self, "Match found" if matched else "No match", text)
        else:
            TextDialog(self, "Match results", "\n".join(lines),
                       f"{matched}/{len(results)} files matched").exec()
        self.say(f"Matched {matched}/{len(results)} file(s).")

    # ================================================================== filling fields
    def _fill_volume(self) -> int:
        n = 0
        for path in self.cbz_paths:
            v = extract_volume_from_filename(os.path.basename(path))
            if v is not None:
                self.file_metadata.setdefault(path, {f: "" for f in self.fields})["Volume"] = v
                n += 1
        return n

    def _fill_chapter(self) -> int:
        n = 0
        for path in self.cbz_paths:
            v = extract_chapter_from_filename(os.path.basename(path))
            if v is not None:
                self.file_metadata.setdefault(path, {f: "" for f in self.fields})["Number"] = v
                n += 1
        return n

    def _fill_titles(self) -> int:
        n = 0
        for path in self.cbz_paths:
            t = title_from_filename_fallback(path)
            if t:
                self.file_metadata.setdefault(path, {})["Title"] = t
                n += 1
        return n

    def do_all_operations(self):
        """Volume, chapter and title from the file names, then count pages, then save the series."""
        if self.busy or not self.cbz_paths:
            return
        self.save_current_metadata()
        vols, chaps, titles = self._fill_volume(), self._fill_chapter(), self._fill_titles()
        self.load_metadata(self.current_index)
        self.say(f"Filled volume ({vols}), chapter ({chaps}) and title ({titles}); counting pages...")
        self._count_pages(self.save_current_series)

    def _count_pages(self, on_done=None):
        paths = list(self.cbz_paths)
        self.set_busy(True, "Counting pages...")

        def work():
            counts, failed = {}, []
            for i, path in enumerate(paths):
                self.post(self.progress, i, len(paths), f"Counting pages: {os.path.basename(path)} "
                                                        f"({i + 1}/{len(paths)})")
                try:
                    n = comicinfo.count_pages_in_cbz(path)
                    if n > 0:
                        counts[path] = str(n)
                except Exception as e:  # noqa: BLE001
                    failed.append(os.path.basename(path))
                    log.error(f"Failed to count pages for {path}: {e}")
            return counts, failed

        self._run(work, lambda res, err: self._pages_done(res, err, on_done))

    def _pages_done(self, res, err, on_done):
        self.set_busy(False)
        if err:
            QMessageBox.critical(self, "Page count failed", str(err))
            return
        counts, failed = res
        for path, n in counts.items():
            self.file_metadata.setdefault(path, {f: "" for f in self.fields})["PageCount"] = n
        self.load_metadata(self.current_index)
        self._update_file_indicators()
        if failed:
            QMessageBox.information(self, "Page count", f"Counted {len(counts)}/{len(self.cbz_paths)} files.\n\n"
                                    f"Could not read {len(failed)}:\n" + "\n".join(failed[:5]) +
                                    (f"\n... and {len(failed) - 5} more" if len(failed) > 5 else ""))
        self.say(f"Counted pages for {len(counts)} file(s).")
        if on_done:
            on_done()

    # ================================================================== writing ComicInfo.xml
    def insert_metadata(self):
        if self.busy or not self.cbz_paths:
            return
        total = len(self.cbz_paths)
        if not self._skip_confirm:
            box = QMessageBox(QMessageBox.Question, "Insert metadata",
                              f"Write ComicInfo.xml into {total} CBZ file(s)?\n\n'Undo last write' restores "
                              "the previous ComicInfo.xml afterwards.\nYes also skips this question for the "
                              "rest of this session.", QMessageBox.Yes | QMessageBox.No, self)
            if box.exec() != QMessageBox.Yes:
                return
            self._skip_confirm = True
        self.save_current_metadata()
        prepared = {}
        for path in self.cbz_paths:
            raw, meta = self.file_metadata.get(path, {}), {}
            for field in self.fields:
                val = raw.get(field)
                if not val:
                    continue
                if field == "Web" and isinstance(val, str) and "\n" in val:
                    val = ", ".join(u.strip() for u in val.split() if u.strip())
                meta[field] = val
            prepared[path] = meta
        workers = self.threads or MAX_WORKER_THREADS or min(8, (os.cpu_count() or 4) + 4)
        comicinfo.UNDO_LOG.clear()
        self.set_busy(True, "Starting...", cancellable=True)
        threading.Thread(target=self._insert_worker, args=(prepared, workers), daemon=True).start()

    @staticmethod
    def _write_one(path, meta):
        try:
            if not meta.get("PageCount"):
                try:
                    meta["PageCount"] = str(comicinfo.count_pages_in_cbz(path))
                except Exception as e:  # noqa: BLE001
                    log.warning(f"Could not count pages in {os.path.basename(path)}: {e}")
            comicinfo.insert_comicinfo_into_cbz(path, comicinfo.create_comicinfo_xml(meta))
            return True
        except Exception as e:  # noqa: BLE001
            return str(e)

    def _insert_worker(self, prepared: dict, workers: int):
        paths = list(prepared)
        total, ok, errors, done = len(paths), 0, [], 0
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(self._write_one, p, prepared[p]): p for p in paths}
                for fut in as_completed(futures):
                    if self.cancel_ev.is_set():
                        for f in futures:
                            f.cancel()
                        self.post(self._insert_done, "cancelled", ok, total, errors, "")
                        return
                    name = os.path.basename(futures[fut])
                    done += 1
                    short = name if len(name) <= 50 else name[:47] + "..."
                    self.post(self.progress, done, total,
                              f"Writing: {short} ({done}/{total}, {workers} threads)")
                    try:
                        res = fut.result()
                        if res is True:
                            ok += 1
                        else:
                            errors.append(f"{name}: {res}")
                    except Exception as e:  # noqa: BLE001
                        errors.append(f"{name}: {e}")
            self.post(self._insert_done, "done", ok, total, errors, "")
        except Exception as e:  # noqa: BLE001
            log.error(f"Insert failed: {e}", exc_info=True)
            self.post(self._insert_done, "error", ok, total, errors, str(e))

    def _insert_done(self, status, ok, total, errors, message):
        self.set_busy(False)
        if status == "cancelled":
            QMessageBox.information(self, "Cancelled", f"Cancelled. {ok} file(s) were written before that.")
        elif status == "error":
            QMessageBox.critical(self, "Error", f"{message}\n\n{ok} file(s) were written before the error.")
        elif errors:
            if len(errors) > 5:
                TextDialog(self, "Insert results", "\n".join(errors),
                           f"{ok}/{total} written, {len(errors)} errors").exec()
            else:
                QMessageBox.warning(self, "Partly done", f"{ok}/{total} written.\n\nErrors:\n" + "\n".join(errors))
        self.say(f"Wrote ComicInfo.xml into {ok}/{total} file(s)." if not errors
                 else f"Wrote {ok}/{total} file(s), {len(errors)} with errors.")

    # ---- import one ComicInfo.xml into every loaded file / undo
    def import_comicinfo(self):
        if not self.cbz_paths:
            QMessageBox.critical(self, "Import", "Load some CBZ files first.")
            return
        source, _ = QFileDialog.getOpenFileName(self, "Choose a ComicInfo.xml", self.start_dir(),
                                                "XML files (*.xml)")
        if not source:
            return
        try:
            root = ET.parse(source).getroot()
            if root.tag != "ComicInfo":
                raise ValueError("That is not a ComicInfo.xml file.")
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Import", str(e))
            return
        box = QMessageBox(QMessageBox.Question, "Import",
                          f"Apply it to {len(self.cbz_paths)} file(s).\n\nAlso copy Title, Number and Volume?\n"
                          "Copying gives every file the same ones; keeping leaves each file's own.",
                          parent=self)
        same = box.addButton("Copy them too", QMessageBox.YesRole)
        keep = box.addButton("Keep each file's own", QMessageBox.NoRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(keep)
        box.exec()
        if box.clickedButton() not in (same, keep):
            return
        skip = {"Pages", "PageCount"} if box.clickedButton() is same else \
            {"Pages", "PageCount", "Title", "Number", "Volume"}
        for child in list(root):
            if child.tag in skip or not (child.text or "").strip():
                root.remove(child)
        xml = ET.tostring(root, encoding="unicode")
        comicinfo.UNDO_LOG.clear()
        self._run_batch("Import ComicInfo", list(self.cbz_paths),
                        lambda path: comicinfo.insert_comicinfo_into_cbz(path, xml))

    def undo_last_write(self):
        log_data = settings.load_json(comicinfo.UNDO_PATH, None)
        if not isinstance(log_data, dict) or not log_data:
            QMessageBox.information(self, "Undo", "Nothing to undo.")
            return
        if QMessageBox.question(self, "Undo", f"Restore the previous ComicInfo.xml in {len(log_data)} "
                                "file(s)?") != QMessageBox.Yes:
            return

        def restore(path):
            old = log_data[path]
            comicinfo.write_comicinfo(path, None if old is None else old.encode("latin-1"))

        self._run_batch("Undo", list(log_data), restore)

    def _run_batch(self, label, paths, action):
        self.set_busy(True, f"{label}...")

        def work():
            errors = []
            for i, path in enumerate(paths, 1):
                self.post(self.progress, i, len(paths), f"{label}: {os.path.basename(path)} ({i}/{len(paths)})")
                try:
                    action(path)
                except Exception as e:  # noqa: BLE001
                    log.error(f"{label} failed for {path}: {e}")
                    errors.append(f"{os.path.basename(path)}: {e}")
            return errors

        self._run(work, lambda res, err: self._batch_done(label, paths, res or [], err))

    def _batch_done(self, label, paths, errors, err):
        self.set_busy(False)
        if self.cbz_paths:
            self._process_cbz_files(list(self.cbz_paths))      # re-read what is now inside the files
        text = f"{len(paths) - len(errors)}/{len(paths)} file(s) done."
        if err:
            text = str(err)
        elif errors:
            text += "\n\n" + "\n".join(errors[:8])
        QMessageBox.information(self, label, text)
        self.say(f"{label}: {len(paths) - len(errors)}/{len(paths)} file(s).")

    # ================================================================== settings
    def open_settings(self):
        dlg = SettingsDialog(self, self.backup, self.use_folder_name, self.threads)
        dlg.exec()
        if dlg.result is None:
            return
        self.backup = dlg.result["backup"]
        self.threads = dlg.result["threads"]
        comicinfo.OPTIONS["backup"] = self.backup
        if dlg.result["folder_name"] != self.use_folder_name:
            self.use_folder_name = dlg.result["folder_name"]
            self._folder_mode_changed()
        self.app.persist()

    def _folder_mode_changed(self):
        """Series titles come from folder names now (or file names): refresh what is on screen."""
        if not self.cbz_paths:
            return
        self.individual_metadata_cache.clear()
        self._update_file_indicators()
        title = self._title_for(self.cbz_paths[min(self.current_index, len(self.cbz_paths) - 1)])
        if title:
            self.title.setText(title)
        self.load_metadata(self.current_index)
