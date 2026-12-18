"""
app.py - the main window: one top line (title, screen dropdown, shared parent folder, dark mode)
and the selected screen filling everything below it.

  Rename & Merge  rename .cbz files to "Chapter N.cbz" and merge split chapters
  Find Missing    report chapter numbers missing from each series
  Covers          download missing MangaDex covers into each manga's Covers folder
  Editor          flip through .cbz files, delete / edit / reorder pages, save back
  Metadata        fetch series info and write ComicInfo.xml into .cbz files

Every screen reads the one shared parent folder. Settings (and the editor's grid size, sidebar
state, ...) are saved in config.json next to the exe.
"""
from __future__ import annotations

import os
import re
import sys
import traceback

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMainWindow, QStackedWidget, QVBoxLayout, QWidget)

import settings
import theme
from cbzmeta.page import MetadataPage
from version import __version__
from chapterlib import SCAN_STOP
from editor.tab import EditorPage
from tabs.covers import CoversPage
from tabs.missing import MissingPage
from tabs.rename import RenamePage
from ui.widgets import Button, Switch, hline, refresh_icons, set_titlebar

PAGE_NAMES = ["Rename & Merge", "Find Missing", "Covers", "Editor", "Metadata"]
PAGE_RENAME, PAGE_MISSING, PAGE_COVERS, PAGE_EDITOR, PAGE_METADATA = range(5)
MIN_W, MIN_H = 980, 700


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Manga Toolkit {__version__}")
        self.setWindowIcon(QIcon(settings.resource_path("icon.ico")))
        self.cfg = settings.load_config()
        self.setMinimumSize(MIN_W, MIN_H)
        self._closing = False

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_bar())
        lay.addWidget(hline())

        self.stack = QStackedWidget()
        self.rename = RenamePage(self, self.cfg)
        self.missing = MissingPage(self, self.cfg)
        self.covers = CoversPage(self, self.cfg)
        self.editor = EditorPage(self, self.cfg)
        self.metadata = MetadataPage(self, self.cfg)
        self.pages = [self.rename, self.missing, self.covers, self.editor, self.metadata]
        for page in self.pages:
            self.stack.addWidget(page)
        lay.addWidget(self.stack, 1)

        self.nav.currentIndexChanged.connect(self.show_page)
        tab = self.cfg.get("tab", 0)
        self.nav.setCurrentIndex(tab if tab in range(len(PAGE_NAMES)) else 0)
        self.show_page(self.nav.currentIndex())
        self._restore_window()
        sys.excepthook = self._excepthook

    # ------------------------------------------------------------ layout
    def _build_bar(self) -> QWidget:
        bar = QWidget()
        h = QHBoxLayout(bar)
        h.setContentsMargins(20, 10, 20, 10)
        h.setSpacing(14)
        title = QLabel("Manga Toolkit")
        title.setObjectName("appTitle")
        h.addWidget(title)

        self.nav = QComboBox()
        self.nav.addItems(PAGE_NAMES)
        self.nav.setMinimumWidth(200)
        self.nav.setCursor(Qt.PointingHandCursor)
        h.addWidget(self.nav)
        h.addSpacing(10)

        label = QLabel("Parent folder")
        label.setObjectName("muted")
        h.addWidget(label)
        folder = self.cfg.get("folder") or self.cfg.get("root") or settings.DEFAULT_ROOT
        self.folder = QLineEdit(folder if isinstance(folder, str) else settings.DEFAULT_ROOT)
        self.folder.setPlaceholderText("Folder shared by every screen")
        h.addWidget(self.folder, 1)
        h.addWidget(Button("Browse", "outlined", command=self.browse))
        h.addSpacing(6)
        self.dark = Switch("Dark mode", theme.current() == "dark")
        self.dark.toggled.connect(lambda on: self.apply_theme("dark" if on else "light"))
        h.addWidget(self.dark)
        return bar

    def show_page(self, i: int):
        self.stack.setCurrentIndex(i)
        if i == PAGE_EDITOR:
            self.editor.setFocus()      # editor shortcuts only work while it has focus

    # ------------------------------------------------------------ theme
    def apply_theme(self, name: str):
        theme.set_theme(name)
        QApplication.instance().setStyleSheet(theme.qss())
        refresh_icons()
        for page in self.pages:
            page.on_theme()
        set_titlebar(self, name == "dark")
        self.persist()

    # ------------------------------------------------------------ window state
    def _screen_bounds(self) -> QRect:
        rect = QRect()
        for s in QGuiApplication.screens():
            rect = rect.united(s.geometry())
        return rect

    def _restore_window(self):
        w, h, x, y = 1240, 900, None, None
        m = re.fullmatch(r"(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)", str(self.cfg.get("geometry", "")))
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            x, y = int(m.group(3).replace("+-", "-")), int(m.group(4).replace("+-", "-"))
        screen = self._screen_bounds()
        w, h = min(max(w, MIN_W), screen.width()), min(max(h, MIN_H), screen.height())
        if x is None or x + w < screen.left() + 120 or x > screen.right() - 120 \
                or y < screen.top() or y > screen.bottom() - 80:
            x = screen.left() + (screen.width() - w) // 2
            y = screen.top() + (screen.height() - h) // 2
        self.setGeometry(x, y, w, h)
        self._normal_geo = f"{w}x{h}+{x}+{y}"
        if self.cfg.get("zoomed"):
            self.setWindowState(Qt.WindowMaximized)

    def _remember_geometry(self):
        if not self.isMaximized() and not self.isMinimized():
            g = self.geometry()
            self._normal_geo = f"{g.width()}x{g.height()}+{g.x()}+{g.y()}"

    def showEvent(self, e):
        super().showEvent(e)
        set_titlebar(self, theme.current() == "dark")

    # ------------------------------------------------------------ shared folder
    def folder_value(self) -> str:
        return self.folder.text().strip().strip('"').strip("'")

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, "Select the parent folder",
                                                self.folder_value() or "")
        if path:
            self.folder.setText(os.path.normpath(path))

    def main_tab_counts(self, missing_count: int):
        self.nav.setItemText(PAGE_MISSING, f"Find Missing  ({missing_count})" if missing_count
                             else "Find Missing")

    # ------------------------------------------------------------ saving / closing
    def persist(self):
        self._remember_geometry()
        data = dict(self.cfg)
        data.pop("root", None)          # old Cover Sync key, replaced by "folder"
        data.update(folder=self.folder_value(), tab=self.nav.currentIndex(),
                    theme=theme.current(), geometry=self._normal_geo, zoomed=self.isMaximized())
        for page in self.pages:
            data.update(page.settings())
        self.cfg = data
        settings.save_config(data)

    def _excepthook(self, exc, val, tb):
        settings.log_error("".join(traceback.format_exception(exc, val, tb)))
        try:
            self.editor.notify_error("Something went wrong. Details were saved to error.log")
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, e):
        if self.rename.running and not self._closing:   # let the worker roll back a merge first
            self._closing = True
            self.rename.closing = True
            self.rename.cancel()
            e.ignore()
            return
        self.finish_close(e)

    def finish_close(self, e=None):
        SCAN_STOP.set()
        self.covers.cancel.set()
        self.editor.shutdown()
        self.metadata.shutdown()
        self.persist()
        if e is not None:
            e.accept()
        else:
            self._closing = True
            self.close()
