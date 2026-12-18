"""tab.py - the CBZ editor screen: chapter queue, page grid, selection, undo, save."""
from __future__ import annotations

import os
import queue
import re
import shutil
import tempfile
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QProgressBar,
                               QStackedWidget, QVBoxLayout, QWidget)

import safezip
from editor.grid import PageGrid
from editor.imaging import analyze_image
from editor.model import IMAGE_EXTENSIONS, Page, is_suspect, recompute_flags
from editor.panels import ChapterList, HelpMenu, Preview, Snackbar, StatePanel
from settings import log_error
from ui.widgets import Button, ElidedLabel, IconButton, Stepper, muted
from util import natural_key


class EditorPage(QWidget):
    """The CBZ editor, as one screen of the main window."""

    def __init__(self, host, saved):
        super().__init__()
        self.host = host                       # the main window (shared folder, settings)
        self.setFocusPolicy(Qt.StrongFocus)

        self.grid_columns = max(1, min(12, int(saved.get("grid_columns", 8) or 8)))
        self.sidebar_visible = bool(saved.get("sidebar_visible", True))
        self.last_dir = saved.get("last_dir") or ""

        # chapter state
        self.chapters, self.chapter_info = [], []
        self.status = {}
        self.scan_root = None
        self.current_index = 0
        self.current_cbz = None
        self.temp_dir = self.trash_dir = None
        self.base_temp_dir = os.path.join(tempfile.gettempdir(), "CBZ_Editor_Temp")
        self.pages = []
        self.undo_stack = []
        self.sel_count = 0
        self.sel_anchor = None
        self.state_kind = "welcome"

        # background work
        self.gen = 0
        self._load_token = 0
        self.results = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=3)
        self.bg_executor = ThreadPoolExecutor(max_workers=2)
        self.analysis_total = self.analysis_done = 0
        self.analysis_complete = True

        self._build_ui()
        self._bind_keys()
        self._cleanup_old_temp()
        self._show_welcome()
        self.result_timer = QTimer(self)
        self.result_timer.timeout.connect(self._poll_results)
        self.result_timer.start(25)
        self.file_timer = QTimer(self)
        self.file_timer.timeout.connect(self._poll_files)
        self.file_timer.start(1500)

    # ------------------------------------------------------------ app integration
    def settings(self) -> dict:
        """What the main window saves into config.json."""
        return {"grid_columns": self.grid_columns, "sidebar_visible": self.sidebar_visible,
                "last_dir": self.last_dir}

    def shutdown(self):
        self.gen += 1
        self.result_timer.stop()
        self.file_timer.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.bg_executor.shutdown(wait=False, cancel_futures=True)
        self._remove_chapter_dirs()

    def notify_error(self, text):
        self.snack.show_msg(text, error=True)

    def on_theme(self):
        self.help_menu.hide_menu()
        self.page_grid.on_theme()
        self.chapter_list.on_theme()
        self.state_panel.icon.update()
        self.preview.update()

    # --------------------------------------------------------------------- UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 10, 16, 14)
        root.setSpacing(8)

        # --- top app bar (normal / selection) ---
        self.appbar = QStackedWidget()
        self.appbar.setFixedHeight(64)
        nb = QWidget()
        h = QHBoxLayout(nb)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.btn_menu = IconButton("menu", self.toggle_sidebar, tooltip="Chapter list (L)")
        h.addWidget(self.btn_menu)
        tb = QVBoxLayout()
        tb.setSpacing(0)
        self.title_lbl = ElidedLabel()
        self.title_lbl.setStyleSheet("font-size: 18px;")
        self.title_lbl.setFixedHeight(26)
        self.sub_lbl = muted()
        self.sub_lbl.setWordWrap(False)
        tb.addStretch()
        tb.addWidget(self.title_lbl)
        tb.addWidget(self.sub_lbl)
        tb.addStretch()
        h.addLayout(tb, 1)
        self.btn_prev = IconButton("chev_l", self.load_previous_cbz, tooltip="Previous chapter (←)")
        self.btn_next = IconButton("chev_r", self.load_next_cbz, tooltip="Next chapter (→)")
        self.btn_folder = Button("Open folder", "filled", "folder", self.open_folder)
        self.btn_files = Button("Open files", "tonal", "files", self.open_files)
        self.btn_help = IconButton("help", self.toggle_help, tooltip="Shortcuts")
        h.addWidget(self.btn_prev)
        h.addWidget(self.btn_next)
        h.addSpacing(8)
        h.addWidget(self.btn_folder)
        h.addWidget(self.btn_files)
        h.addWidget(self.btn_help)
        self.appbar.addWidget(nb)

        sel = QFrame()
        sel.setObjectName("selbar")
        sl = QHBoxLayout(sel)
        sl.setContentsMargins(12, 8, 14, 8)
        sl.setSpacing(8)
        self.btn_sel_close = IconButton("close", self.clear_selection, tooltip="Clear selection (Esc)")
        self.sel_lbl = QLabel()
        self.sel_lbl.setStyleSheet("font-size: 16px;")
        self.btn_sel_all = Button("Select all", "tonal", "check_circle", self.select_all)
        self.btn_sel_del = Button("Delete", "danger", "trash", self.delete_selected)
        sl.addWidget(self.btn_sel_close)
        sl.addWidget(self.sel_lbl)
        sl.addStretch()
        sl.addWidget(self.btn_sel_all)
        sl.addWidget(self.btn_sel_del)
        self.appbar.addWidget(sel)
        root.addWidget(self.appbar)

        # --- body: sidebar + main panel ---
        body = QHBoxLayout()
        body.setSpacing(12)
        self.side = QFrame()
        self.side.setObjectName("panel")
        self.side.setFixedWidth(300)
        sv = QVBoxLayout(self.side)
        sv.setContentsMargins(16, 16, 10, 12)
        sv.setSpacing(2)
        t = QLabel("Chapters")
        t.setObjectName("title")
        self.ch_sub = muted()
        self.ch_prog = QProgressBar()
        self.ch_prog.setRange(0, 1000)
        self.ch_prog.setTextVisible(False)
        self.chapter_list = ChapterList(self)
        sv.addWidget(t)
        sv.addWidget(self.ch_sub)
        sv.addSpacing(6)
        sv.addWidget(self.ch_prog)
        sv.addSpacing(8)
        sv.addWidget(self.chapter_list, 1)
        body.addWidget(self.side)

        self.main = QFrame()
        self.main.setObjectName("panel")
        mv = QVBoxLayout(self.main)
        mv.setContentsMargins(14, 10, 14, 6)
        mv.setSpacing(6)
        tool = QHBoxLayout()
        tool.setSpacing(8)
        self.stepper = Stepper("Columns", self.grid_columns, 1, 12, fmt="{}")
        self.stepper.valueChanged.connect(self.set_columns)
        self.chip = Button("Select suspects", "outlined", "flag", self.select_suspects, compact=True)
        self.chip.setToolTip("Select pages that look like ads, credits or duplicates (F)")
        self.chip.setEnabled(False)
        self.btn_refresh = IconButton("refresh", self.refresh_thumbnails, tooltip="Refresh thumbnails (R)")
        self.count_lbl = muted()
        self.btn_undo = IconButton("undo", self.undo, tooltip="Undo (Ctrl+Z)")
        self.btn_undo.setEnabled(False)
        self.btn_close = Button("Close", "outlined", "close", self.close_and_next)
        self.btn_close.setToolTip("Skip without saving (Ctrl+W)")
        tool.addWidget(self.stepper)
        tool.addSpacing(6)
        tool.addWidget(self.chip)
        tool.addWidget(self.btn_refresh)
        tool.addStretch()
        tool.addWidget(self.count_lbl)
        tool.addWidget(self.btn_undo)
        tool.addWidget(self.btn_close)
        mv.addLayout(tool)

        self.content = QStackedWidget()
        self.page_grid = PageGrid(self)
        self.state_panel = StatePanel(self)
        self.content.addWidget(self.page_grid)
        self.content.addWidget(self.state_panel)
        mv.addWidget(self.content, 1)
        self.bottom = QWidget()
        bl = QHBoxLayout(self.bottom)
        bl.setContentsMargins(0, 0, 4, 4)
        self.fab = Button("Save and next", "fab", "check", self.save_and_next)
        self.fab.setToolTip("Save and open next (Ctrl+S)")
        bl.addStretch()
        bl.addWidget(self.fab)
        mv.addWidget(self.bottom)
        body.addWidget(self.main, 1)
        root.addLayout(body, 1)

        self.preview = Preview(self)
        self.help_menu = HelpMenu(self)
        self.snack = Snackbar(self)
        self.side.setVisible(self.sidebar_visible)
        self._update_nav()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.preview.isVisible():
            self.preview.setGeometry(self.rect())
        if self.help_menu.isVisible():
            self.help_menu.move(self.width() - self.help_menu.width() - 8, 64)

    def _set_title(self, title, sub=""):
        self.title_lbl.set_full_text(title)
        self.sub_lbl.setText(sub)

    def toggle_sidebar(self):
        self.sidebar_visible = not self.sidebar_visible
        self.side.setVisible(self.sidebar_visible)
        self.host.persist()

    def toggle_help(self):
        self.help_menu.toggle()

    def _update_nav(self):
        n = len(self.chapters)
        self.btn_prev.setEnabled(n > 0 and self.current_index > 0)
        self.btn_next.setEnabled(n > 0 and self.current_index < n - 1)

    def _update_chapter_header(self):
        n = len(self.chapters)
        if not n:
            self.ch_sub.setText("Nothing loaded")
            self.ch_prog.setValue(0)
            return
        saved = sum(1 for p in self.chapters if self.status.get(p) == "saved")
        self.ch_sub.setText(f"{saved} of {n} saved")
        self.ch_prog.setValue(int(1000 * saved / n))

    def _update_header(self):
        if not self.pages:
            return
        name = self.chapter_info[self.current_index]["label"] if self.chapter_info else ""
        sub = f"Chapter {self.current_index + 1} of {len(self.chapters)}  ·  {len(self.pages)} pages"
        self._set_title(name, sub)
        self.count_lbl.setText(f"{len(self.pages)} pages")

    # --------------------------------------------------------------- shortcuts
    def _bind_keys(self):
        def bind(keys, fn):
            for k in ([keys] if isinstance(keys, str) else keys):
                sc = QShortcut(QKeySequence(k), self)
                sc.setContext(Qt.WidgetWithChildrenShortcut)
                sc.activated.connect(fn)

        bind("Ctrl+O", self.open_folder)
        bind("Ctrl+Shift+O", self.open_files)
        bind(["Ctrl+S", "V"], self.save_and_next)
        bind("Ctrl+W", self.close_and_next)
        bind("Ctrl+Z", self.undo)
        bind("Ctrl+A", self.ctrl_a)
        bind("R", self.refresh_thumbnails)
        bind("L", self.toggle_sidebar)
        bind("F", self.select_suspects)
        bind("E", self.key_edit)
        bind("Left", self.key_left)
        bind("Right", self.key_right)
        bind("Delete", self.key_delete)
        bind("Escape", self.key_escape)
        bind("F1", self.toggle_help)

    def key_left(self):
        if self.preview.visible:
            self.preview.nav(-1)
        else:
            self.load_previous_cbz()

    def key_right(self):
        if self.preview.visible:
            self.preview.nav(1)
        else:
            self.load_next_cbz()

    def key_delete(self):
        if self.preview.visible:
            self.preview.delete_current()
        elif self.sel_count:
            self.delete_selected()

    def key_edit(self):
        if self.preview.visible:
            self.preview.edit_current()

    def key_escape(self):
        if self.help_menu.visible:
            self.help_menu.hide_menu()
        elif self.preview.visible:
            self.preview.hide_preview()
        elif self.sel_count:
            self.clear_selection()

    def ctrl_a(self):
        if self.needs_fix():
            self.flatten_cbz_structure()
        elif self.pages:
            self.select_all()

    # ----------------------------------------------------------- open / queue
    def find_cbz_in_folder(self, root_folder):
        found = []
        for dirpath, _dirs, files in os.walk(root_folder):
            for f in files:
                if f.lower().endswith(".cbz"):
                    found.append(os.path.join(dirpath, f))
        found.sort(key=natural_key)
        return found

    def open_folder(self):
        """Use the app's shared parent folder; ask for one only if it isn't set."""
        folder = self.host.folder_value()
        if not folder or not os.path.isdir(folder):
            folder = QFileDialog.getExistingDirectory(self, "Select parent folder containing CBZ files",
                                                      self.last_dir or "")
            if not folder:
                return
            self.host.folder.setText(os.path.normpath(folder))
        files = self.find_cbz_in_folder(folder)
        if not files:
            QMessageBox.information(self, "No CBZ found", f"No .cbz files were found in:\n{folder}\n"
                                    "(or any of its subfolders)")
            return
        self.last_dir = folder
        self.scan_root = folder
        self.start_loading(files)

    def open_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Select CBZ / ZIP files", self.last_dir or "",
                                                "CBZ files (*.cbz);;Zip files (*.zip)")
        if not files:
            return
        self.last_dir = os.path.dirname(files[0])
        self.scan_root = None
        self.start_loading(files)

    def start_loading(self, files):
        self.chapters = list(files)
        self.status = {}
        self.chapter_info = []
        for p in self.chapters:
            name = os.path.basename(p)
            sub, label = "", name
            if self.scan_root:
                try:
                    rel = os.path.relpath(p, self.scan_root)
                    label = rel
                    d = os.path.dirname(rel)
                    sub = d if d else ""
                except ValueError:
                    pass
            self.chapter_info.append(dict(name=name, sub=sub, label=label, status="pending"))
        self.chapter_list.set_items(self.chapter_info)
        self.current_index = 0
        self._update_chapter_header()
        self.goto(0)

    # ------------------------------------------------------- chapter loading
    def _show_state(self, kind, **kw):
        self.state_kind = kind
        self.state_panel.show_state(kind, **kw)
        self.content.setCurrentIndex(1)

    def _show_welcome(self):
        self._fab(False)
        self._show_state("welcome")
        self._set_title("CBZ Editor", "Open a folder or files to begin")
        self.count_lbl.setText("")
        self._set_chip(None)
        self._update_nav()
        self._update_chapter_header()

    def _remove_chapter_dirs(self):
        for d in (self.temp_dir, self.trash_dir):
            if d:
                shutil.rmtree(d, ignore_errors=True)
        self.temp_dir = self.trash_dir = None

    def _teardown_chapter(self):
        self.gen += 1
        self.preview.hide_preview()
        self.preview.cache.clear()
        self.preview.pending.clear()
        self._remove_chapter_dirs()
        self.pages = []
        self.undo_stack = []
        self.sel_count = 0
        self.sel_anchor = None
        self._sync_selection_ui()
        self.btn_undo.setEnabled(False)
        grid = self.page_grid
        grid.cache.clear()
        grid.cache_bytes = 0
        grid.pending.clear()
        grid.failed.clear()
        grid.hover_uid = None
        grid.relayout()
        grid.verticalScrollBar().setValue(0)

    def goto(self, index):
        self._teardown_chapter()
        if not self.chapters:
            self._show_welcome()
            return
        index = max(0, index)
        if index >= len(self.chapters):
            self.current_index = len(self.chapters)
            self.current_cbz = None
            self._show_done()
            return
        self.current_index = index
        path = self.chapters[index]
        self.current_cbz = path
        self.chapter_list.set_current(index)
        self._update_nav()
        self._fab(False)
        self._set_title(self.chapter_info[index]["label"], f"Chapter {index + 1} of {len(self.chapters)}")
        self.count_lbl.setText("")
        self._set_chip(None)
        self._show_state("loading", name=self.chapter_info[index]["name"])
        os.makedirs(self.base_temp_dir, exist_ok=True)
        safe = re.sub(r"[^\w.\- ]", "_", os.path.basename(path))[:60]
        temp_dir = os.path.join(self.base_temp_dir, f"{safe}_{int(time.time() * 1000)}")
        self._load_token += 1
        token = self._load_token
        threading.Thread(target=self._extract_job, args=(token, path, temp_dir), daemon=True).start()

    def _extract_job(self, token, path, temp_dir):
        err = None
        try:
            os.makedirs(temp_dir, exist_ok=True)
            with zipfile.ZipFile(path, "r") as z:
                z.extractall(temp_dir)
        except Exception as e:  # noqa: BLE001
            err = str(e)
        self.results.put(("extracted", token, path, temp_dir, err))

    def _chapter_ready(self, token, path, temp_dir, err):
        if token != self._load_token:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return
        if err:
            shutil.rmtree(temp_dir, ignore_errors=True)
            self._set_status(self.current_index, "error")
            self.snack.show_msg(f"Couldn't open {os.path.basename(path)}: {err}", error=True, duration=6000)
            self.goto(self.current_index + 1)
            return
        self.temp_dir = temp_dir
        self.trash_dir = temp_dir + "_trash"
        self._build_pages()

    def has_nested_images(self):
        if not self.temp_dir:
            return False
        for root_, _dirs, files in os.walk(self.temp_dir):
            if root_ == self.temp_dir:
                continue
            if any(f.lower().endswith(IMAGE_EXTENSIONS) for f in files):
                return True
        return False

    def _root_images(self):
        if not self.temp_dir:
            return []
        return [f for f in os.listdir(self.temp_dir)
                if f.lower().endswith(IMAGE_EXTENSIONS) and os.path.isfile(os.path.join(self.temp_dir, f))]

    def needs_fix(self):
        return bool(self.temp_dir) and not self._root_images() and self.has_nested_images()

    def _build_pages(self):
        names = self._root_images()
        self._fab(False)
        if not names:
            if self.has_nested_images():
                self._show_state("nested")
                self._set_chip(None)
                return
            exts = sorted({os.path.splitext(f)[1].lower() or "(no extension)"
                           for _r, _d, files in os.walk(self.temp_dir) for f in files})
            if exts:
                text = (f"File types present instead: {', '.join(exts)}\n\n"
                        "If these are comic pages, add the extension to IMAGE_EXTENSIONS.")
            else:
                text = "The archive appears to be empty."
            self._show_state("noimages", text=text)
            self._set_chip(None)
            return
        names.sort(key=natural_key)
        self.pages = [Page(n, os.path.join(self.temp_dir, n)) for n in names]
        self.state_kind = "pages"
        self.content.setCurrentIndex(0)
        self.page_grid.cache.clear()
        self.page_grid.relayout()
        self.page_grid.verticalScrollBar().setValue(0)
        self._update_header()
        self._fab(True)
        self._start_analysis()
        self.page_grid.setFocus()

    def _fab(self, show):
        self.bottom.setVisible(show)

    def flatten_cbz_structure(self):
        """Move images from subfolders to the archive root and drop stray XML."""
        if not self.temp_dir:
            return
        td = self.temp_dir
        try:
            for root_, _dirs, files in os.walk(td):
                if root_ == td:
                    continue
                for f in files:
                    if f.lower().endswith(".xml"):
                        try:
                            os.remove(os.path.join(root_, f))
                        except OSError:
                            pass
            for root_, _dirs, files in os.walk(td):
                if root_ == td:
                    continue
                for f in files:
                    src = os.path.join(root_, f)
                    dest = os.path.join(td, f)
                    if not os.path.exists(src):
                        continue
                    n = 1
                    while os.path.exists(dest):
                        name, ext = os.path.splitext(f)
                        dest = os.path.join(td, f"{name}_{n}{ext}")
                        n += 1
                    shutil.move(src, dest)
            for f in os.listdir(td):
                if f.lower().endswith(".xml"):
                    try:
                        os.remove(os.path.join(td, f))
                    except OSError:
                        pass
            for root_, _dirs, _files in os.walk(td, topdown=False):
                if root_ == td:
                    continue
                try:
                    if not os.listdir(root_):
                        os.rmdir(root_)
                except OSError:
                    pass
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Error", f"Failed to flatten structure: {e}")
            return
        self.gen += 1
        self._build_pages()

    def _show_done(self):
        self._fab(False)
        saved = sum(1 for p in self.chapters if self.status.get(p) == "saved")
        rest = len(self.chapters) - saved
        text = f"{saved} saved" + (f"  ·  {rest} not saved" if rest else "")
        self._show_state("done", text=text)
        self._set_title("All chapters processed", text)
        self.count_lbl.setText("")
        self.chapter_list.set_current(-1)
        self._set_chip(None)
        self._update_nav()
        self.btn_prev.setEnabled(bool(self.chapters))

    def _set_status(self, idx, st):
        if 0 <= idx < len(self.chapters):
            self.status[self.chapters[idx]] = st
            self.chapter_list.set_status(idx, st)
            self._update_chapter_header()

    # ------------------------------------------------------------- navigation
    def load_previous_cbz(self):
        if self.chapters and self.current_index > 0:
            self.goto(self.current_index - 1)

    def load_next_cbz(self):
        if self.chapters and self.current_index < len(self.chapters) - 1:
            self.goto(self.current_index + 1)
        elif self.chapters and self.current_index == len(self.chapters) - 1:
            self.goto(len(self.chapters))

    def close_and_next(self):
        if not self.chapters or self.current_index >= len(self.chapters):
            return
        if self.status.get(self.current_cbz) != "saved":
            self._set_status(self.current_index, "skipped")
        self.goto(self.current_index + 1)

    # ------------------------------------------------------------------ saving
    def save_and_next(self):
        if not self.current_cbz or not self.pages or self.state_kind != "pages":
            return
        try:
            self._write_cbz(self.current_cbz)
        except Exception as e:  # noqa: BLE001
            self.snack.show_msg(f"Save failed: {e}", error=True, duration=7000)
            return
        n = len(self.pages)
        self._set_status(self.current_index, "saved")
        self.goto(self.current_index + 1)
        self.snack.show_msg(f"Saved  ·  {n} pages")

    def _write_cbz(self, dest):
        pages = self.pages
        names = [p.name for p in pages]
        dirty = names != sorted(names, key=natural_key)
        width = max(3, len(str(len(pages))))
        page_names = set(names)
        needed = sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(self.temp_dir) for f in fs)
        # built beside the original and swapped in only once it checks out, so a failed save
        # (full disk, file open elsewhere, crash) never damages the chapter
        with safezip.atomic_zip(dest, needed=needed, full=True) as job:
            with zipfile.ZipFile(job.path, "w", zipfile.ZIP_DEFLATED) as z:
                for i, p in enumerate(pages, 1):
                    arc = f"{i:0{width}d}{os.path.splitext(p.name)[1]}" if dirty else p.name
                    z.write(p.path, arcname=arc)
                    job.expect.append(arc)
                for root_, _dirs, files in os.walk(self.temp_dir):
                    for f in files:
                        if root_ == self.temp_dir and f in page_names:
                            continue
                        full = os.path.join(root_, f)
                        arc = os.path.relpath(full, self.temp_dir).replace(os.sep, "/")
                        z.write(full, arcname=arc)
                        job.expect.append(arc)

    # ---------------------------------------------------------------- selection
    def _sync_selection_ui(self):
        self.sel_count = sum(1 for p in self.pages if p.selected)
        if self.sel_count:
            self.sel_lbl.setText(f"{self.sel_count} selected")
        self.appbar.setCurrentIndex(1 if self.sel_count else 0)

    def _selection_changed(self):
        self._sync_selection_ui()
        self.page_grid.refresh_visible()

    def toggle_select(self, idx):
        p = self.pages[idx]
        p.selected = not p.selected
        self.sel_anchor = idx
        self._selection_changed()

    def select_range(self, idx):
        a = self.sel_anchor if self.sel_anchor is not None else idx
        for i in range(min(a, idx), max(a, idx) + 1):
            self.pages[i].selected = True
        self.sel_anchor = idx
        self._selection_changed()

    def select_all(self):
        for p in self.pages:
            p.selected = True
        self._selection_changed()

    def clear_selection(self):
        for p in self.pages:
            p.selected = False
        self.sel_anchor = None
        self._selection_changed()

    def select_suspects(self):
        if not self.pages or not self.analysis_complete:
            return
        sus = [i for i, p in enumerate(self.pages) if is_suspect(p)]
        if not sus:
            self.snack.show_msg("No suspect pages found")
            return
        for p in self.pages:
            p.selected = False
        for i in sus:
            self.pages[i].selected = True
        self.sel_anchor = sus[0]
        self._selection_changed()
        self.page_grid.scroll_to_idx(sus[0])
        self.snack.show_msg(f"Selected {len(sus)} suspect page{'s' if len(sus) != 1 else ''}")

    # ------------------------------------------------- delete / undo / reorder
    def delete_selected(self):
        sel = [p for p in self.pages if p.selected]
        if sel:
            self.delete_pages(sel)

    def delete_pages(self, pages):
        if not pages or not self.temp_dir:
            return
        os.makedirs(self.trash_dir, exist_ok=True)
        index = {p.uid: i for i, p in enumerate(self.pages)}
        entries = sorted(((index[p.uid], p) for p in pages if p.uid in index), key=lambda t: t[0])
        done = []
        for idx, p in entries:
            try:
                shutil.move(p.path, os.path.join(self.trash_dir, p.name))
                done.append((idx, p))
            except Exception as e:  # noqa: BLE001
                self.snack.show_msg(f"Delete failed: {e}", error=True)
        if not done:
            return
        gone = {p.uid for _i, p in done}
        for _i, p in done:
            p.selected = False
        self.pages[:] = [p for p in self.pages if p.uid not in gone]
        self.undo_stack.append(("delete", done))
        self.sel_anchor = None
        self._pages_changed()
        n = len(done)
        self.snack.show_msg(f"Deleted {n} page{'s' if n != 1 else ''}", "Undo", self.undo)

    def undo(self):
        if not self.undo_stack:
            self.snack.show_msg("Nothing to undo")
            return
        op = self.undo_stack.pop()
        if op[0] == "delete":
            for idx, p in op[1]:
                try:
                    shutil.move(os.path.join(self.trash_dir, p.name), p.path)
                except Exception as e:  # noqa: BLE001
                    self.snack.show_msg(f"Couldn't restore {p.name}: {e}", error=True)
                    continue
                p.refresh_stat()
                p.selected = False
                self.pages.insert(min(idx, len(self.pages)), p)
            msg = "Restored deleted pages"
        else:
            self.pages[:] = op[1]
            msg = "Undid page move"
        self._pages_changed()
        self.snack.show_msg(msg)

    def move_pages(self, moving, k):
        pages = self.pages
        mset = {p.uid for p in moving}
        before = [p for p in pages[:k] if p.uid not in mset]
        after = [p for p in pages[k:] if p.uid not in mset]
        new = before + [p for p in pages if p.uid in mset] + after
        if [p.uid for p in new] == [p.uid for p in pages]:
            return
        self.undo_stack.append(("order", list(pages)))
        self.pages[:] = new
        self._pages_changed()

    def _pages_changed(self):
        self._sync_selection_ui()
        recompute_flags(self.pages)
        self.page_grid.relayout()
        self.btn_undo.setEnabled(bool(self.undo_stack))
        self._update_header()
        self._update_chip()
        if self.preview.visible:
            self.preview._render()

    def edit_page(self, page):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(page.path)):
            self.snack.show_msg("Couldn't open image", error=True)

    def open_preview(self, idx):
        self.preview.show_idx(idx)

    # ------------------------------------------------------------ grid settings
    def set_columns(self, n):
        new = max(1, min(12, int(n)))
        self.stepper.setValue(new)
        if new == self.grid_columns:
            return
        self.grid_columns = new
        self.page_grid.relayout()
        self.host.persist()

    def refresh_thumbnails(self):
        self.page_grid.reset_cache()

    # --------------------------------------------------------- analysis / flags
    def _start_analysis(self):
        gen = self.gen
        self.analysis_total = len(self.pages)
        self.analysis_done = 0
        self.analysis_complete = False
        self._set_chip(None)
        for p in self.pages:
            self.bg_executor.submit(self._analysis_job, p.uid, p.path, gen)

    def _analysis_job(self, uid, path, gen):
        if gen != self.gen:
            return
        try:
            w, h, std, bits = analyze_image(path)
            self.results.put(("analysis", gen, uid, w, h, std, bits))
        except Exception:  # noqa: BLE001
            self.results.put(("analysis", gen, uid, None, None, None, None))

    def _apply_analysis(self, gen, uid, w, h, std, bits):
        if gen != self.gen:
            return
        page = self.page_grid.uid_page.get(uid)
        if page is None:
            page = next((p for p in self.pages if p.uid == uid), None)
        if page is None:
            return
        if w:
            page.w, page.h, page.std, page.hash = w, h, std, bits
        page.analyzed = True
        if not self.analysis_complete:
            self.analysis_done += 1
            if self.analysis_done >= self.analysis_total:
                self.analysis_complete = True
                self._analysis_finished()
        else:
            recompute_flags(self.pages)
            self.page_grid.refresh_visible()
            self._update_chip()

    def _analysis_finished(self):
        recompute_flags(self.pages)
        self.page_grid.refresh_visible()
        self._update_chip()

    def _set_chip(self, n):
        """n=None -> analysing or nothing loaded."""
        if not self.pages:
            self.chip.setText("Select suspects")
            self.chip.setEnabled(False)
        elif not self.analysis_complete:
            self.chip.setText("Analyzing…")
            self.chip.setEnabled(False)
        elif n:
            self.chip.setText(f"Select suspects ({n})")
            self.chip.setEnabled(True)
        else:
            self.chip.setText("No suspects")
            self.chip.setEnabled(False)

    def _update_chip(self):
        self._set_chip(sum(1 for p in self.pages if is_suspect(p)))

    # ------------------------------------------------------------- background
    def _poll_results(self):
        try:
            for _ in range(80):
                item = self.results.get_nowait()
                kind = item[0]
                if kind in ("thumb", "thumb_skip"):
                    self.page_grid.on_thumb(kind, item[1], item[2] if kind == "thumb" else None)
                elif kind == "analysis":
                    self._apply_analysis(*item[1:])
                elif kind == "preview":
                    self.preview.on_result(item[1], item[2])
                elif kind == "extracted":
                    self._chapter_ready(*item[1:])
        except queue.Empty:
            pass
        except Exception:  # noqa: BLE001
            log_error(traceback.format_exc())

    def _poll_files(self):
        """Pick up pages that were edited in another program."""
        try:
            if self.pages and self.temp_dir:
                for p in list(self.pages):
                    try:
                        m = os.path.getmtime(p.path)
                    except OSError:
                        continue
                    if m != p.mtime:
                        p.refresh_stat()
                        p.analyzed = False
                        self.page_grid.refresh_visible()
                        self.bg_executor.submit(self._analysis_job, p.uid, p.path, self.gen)
        except Exception:  # noqa: BLE001
            pass

    def _cleanup_old_temp(self):
        try:
            if os.path.isdir(self.base_temp_dir):
                cutoff = time.time() - 24 * 3600
                for name in os.listdir(self.base_temp_dir):
                    p = os.path.join(self.base_temp_dir, name)
                    if os.path.getmtime(p) < cutoff:
                        shutil.rmtree(p, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
