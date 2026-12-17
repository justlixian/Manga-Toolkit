"""Find Missing screen."""
from __future__ import annotations

import os
import queue
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QProgressBar, QTabWidget, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from chapterlib import SCAN_STOP, scan_missing
from ui.widgets import Button, Switch, card, muted
from util import open_path


def make_tree(headers, widths, right_cols=()) -> QTreeWidget:
    tree = QTreeWidget()
    tree.setColumnCount(len(headers))
    tree.setHeaderLabels(headers)
    tree.setRootIsDecorated(False)
    tree.setUniformRowHeights(True)
    tree.setSelectionMode(QTreeWidget.SingleSelection)
    head = tree.header()
    head.setStretchLastSection(True)
    head.setSectionResizeMode(QHeaderView.Interactive)
    for i, w in enumerate(widths):
        tree.setColumnWidth(i, w)
    return tree


class MissingPage(QWidget):
    def __init__(self, app, saved: dict):
        super().__init__()
        self.app = app
        self.q: queue.Queue = queue.Queue()
        self.scanning = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

        def flag(key, default):
            v = saved.get(key, default)
            return v if isinstance(v, bool) else default

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 20, 28, 16)
        root.setSpacing(14)

        opts = card()
        self.lowest = Switch("Start from the lowest chapter found (instead of chapter 1)",
                             flag("check_lowest", False))
        self.lenient = Switch("Recognise other name styles (Ch 5, 005, Vol 2 Ch 5)",
                              flag("check_lenient", False))
        opts.lay.addWidget(self.lowest)
        opts.lay.addWidget(self.lenient)
        note = muted("Off by default: files must be named 'Chapter N' or 'Issue N' (or the word chosen on "
                     "Rename & Merge), which is what that screen produces.")
        note.setContentsMargins(54, 0, 0, 0)
        opts.lay.addWidget(note)
        root.addWidget(opts)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.scan_btn = Button("Scan", "filled", command=self.start_scan)
        self.copy_btn = Button("Copy results", "outlined", command=self.copy_results)
        self.copy_btn.setEnabled(False)
        self.spinner = QProgressBar()
        self.spinner.setRange(0, 0)           # indeterminate, shown only while scanning
        self.spinner.setTextVisible(False)
        self.spinner.hide()
        bar.addWidget(self.scan_btn)
        bar.addWidget(self.copy_btn)
        bar.addSpacing(14)
        bar.addWidget(self.spinner, 1)
        root.addLayout(bar)

        self.tabs = QTabWidget()
        self.missing_tree = make_tree(["Parent folder", "Series", "Missing chapters", "Count"],
                                      [220, 300, 320, 70])
        self.problem_tree = make_tree(["Folder", "Problem"], [380, 520])
        self.tabs.addTab(self.missing_tree, "Missing  0")
        self.tabs.addTab(self.problem_tree, "Problems  0")
        for t in (self.missing_tree, self.problem_tree):
            t.itemDoubleClicked.connect(self.open_row)
        root.addWidget(self.tabs, 1)

        self.status = muted("Press Scan to check every series folder. "
                            "Double-click a row to open its folder.")
        root.addWidget(self.status)

    def settings(self) -> dict:
        return {"check_lowest": self.lowest.isChecked(), "check_lenient": self.lenient.isChecked()}

    def on_theme(self):
        pass

    def open_row(self, item, _col=0):
        path = item.data(0, Qt.UserRole)
        if path:
            open_path(path)

    def copy_results(self):
        lines = []
        for i in range(self.missing_tree.topLevelItemCount()):
            it = self.missing_tree.topLevelItem(i)
            parent, series, chapters = it.text(0), it.text(1), it.text(2)
            where = os.path.join(parent, series) if parent else series
            lines.append(f"{where}: {chapters}")
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            self.status.setText(f"Copied {len(lines)} line(s) to the clipboard.")

    # -- scanning
    def start_scan(self, folder: str | None = None, quiet: bool = False):
        if self.scanning:
            return
        root = folder if isinstance(folder, str) and folder else self.app.folder_value()
        if not os.path.isdir(root):
            self.status.setText(f"Not a valid folder: {root}")
            return
        if not quiet:
            self.app.persist()
        self.missing_tree.clear()
        self.problem_tree.clear()
        self.copy_btn.setEnabled(False)
        self.scanning = True
        self.scan_btn.setEnabled(False)
        self.status.setText("Scanning...")
        self.spinner.show()
        SCAN_STOP.clear()
        threading.Thread(target=scan_missing,
                         args=(root, self.lowest.isChecked(), self.lenient.isChecked(), self.q,
                               SCAN_STOP, self.app.rename.label_word()), daemon=True).start()
        self.timer.start(100)

    def poll(self):
        try:
            msg = self.q.get_nowait()
        except queue.Empty:
            return
        self.timer.stop()
        _, missing, problems, series, _stopped = msg
        for parent, series_name, text, count, path in missing:
            it = QTreeWidgetItem([parent, series_name, text, str(count)])
            it.setData(0, Qt.UserRole, path)
            it.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
            self.missing_tree.addTopLevelItem(it)
        for folder, reason, path in problems:
            it = QTreeWidgetItem([folder, reason])
            it.setData(0, Qt.UserRole, path)
            self.problem_tree.addTopLevelItem(it)
        self.tabs.setTabText(0, f"Missing  {len(missing)}")
        self.tabs.setTabText(1, f"Problems  {len(problems)}")
        self.tabs.setCurrentIndex(0 if missing or not problems else 1)
        total_missing = sum(m[3] for m in missing)
        self.status.setText(
            f"Scanned {series} series folder(s): {len(missing)} with missing chapters "
            f"({total_missing} missing in total), {len(problems)} problem(s).")
        self.app.main_tab_counts(len(missing))
        self.spinner.hide()
        self.scanning = False
        self.scan_btn.setEnabled(True)
        self.copy_btn.setEnabled(bool(missing))
