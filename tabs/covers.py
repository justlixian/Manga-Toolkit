"""Covers screen: scan, review and download MangaDex covers."""
from __future__ import annotations

import os
import queue
import re
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QButtonGroup, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMenu, QMessageBox, QProgressBar, QTabWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

import theme
from mangadex import (LANGUAGES, UUID_PATTERN, availability_worker, download_worker,
                      fetch_manga_title, parse_locales, scan_worker)
from settings import MATCHES_FILE, UNRESOLVED_FILE, load_json, save_json
from tabs.missing import make_tree
from theme import blend
from ui.widgets import Button, LogBox, Switch, card, muted, set_titlebar


class FixDialog(QDialog):
    """Pick one of the candidates or paste a MangaDex link / ID."""

    def __init__(self, page, iid):
        super().__init__(page.window())
        self.page, self.iid = page, iid
        self.cands = page.rows[iid]["cands"]
        self.setWindowTitle("Fix match")
        self.setMinimumWidth(600)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(6)
        lay.addWidget(muted("Folder"))
        name = QLabel(iid)
        name.setWordWrap(True)
        lay.addWidget(name)
        lay.addSpacing(8)
        lay.addWidget(muted("Pick a candidate"))
        self.listbox = QListWidget()
        self.listbox.setMinimumHeight(180)
        if self.cands:
            for cid, title in self.cands:
                self.listbox.addItem(f"{title}   [{cid[:8]}]")
            self.listbox.setCurrentRow(0)
        else:
            self.listbox.addItem("(no candidates)")
            self.listbox.setEnabled(False)
        lay.addWidget(self.listbox)
        lay.addSpacing(6)
        lay.addWidget(muted("...or paste a MangaDex link / ID (takes priority)"))
        self.link = QLineEdit()
        lay.addWidget(self.link)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(Button("Cancel", "text", command=self.reject))
        ok = Button("Apply", "filled", command=self.apply)
        ok.setDefault(True)
        row.addWidget(ok)
        lay.addSpacing(10)
        lay.addLayout(row)
        self.link.setFocus()

    def showEvent(self, e):
        super().showEvent(e)
        set_titlebar(self, theme.current() == "dark")

    def apply(self):
        m = re.search(UUID_PATTERN, self.link.text())
        if m:
            mid = m.group(0)
            title = fetch_manga_title(mid)
            if title is None:
                QMessageBox.critical(self, "Not found", "MangaDex has no manga with that ID "
                                     "(or the request failed).")
                return
        else:
            row = self.listbox.currentRow()
            if self.cands and row >= 0:
                mid, title = self.cands[row]
            else:
                QMessageBox.information(self, "Nothing chosen",
                                        "Pick a candidate or paste a link / ID.")
                return
        self.page.set_match(self.iid, mid, title)
        self.accept()


class LanguageDialog(QDialog):
    """Tick cover languages; can also check which ones the matched manga actually have."""

    def __init__(self, page, selected, manga_ids):
        super().__init__(page.window())
        self.manga_ids = manga_ids
        self.extra = [c for c in selected if c not in LANGUAGES]
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.setWindowTitle("Cover languages")
        self.resize(640, 600)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(8)
        lay.addWidget(muted("Tick the languages to download. A manga only has covers in some "
                            "of them; press Check availability to see which."))
        self.tree = make_tree(["Use", "Code", "Language", "Available"], [60, 80, 210, 160])
        for code in list(LANGUAGES) + self.extra:
            self.add_row(code, code in selected)
        lay.addWidget(self.tree, 1)
        self.info = muted()
        lay.addWidget(self.info)
        row = QHBoxLayout()
        self.btn_check = Button("Check availability", "tonal", command=self.check)
        if not manga_ids:
            self.btn_check.setEnabled(False)
            self.info.setText("To check availability, scan folders first and tick some manga.")
        else:
            self.info.setText(f"Availability is checked for the {len(manga_ids)} ticked manga.")
        row.addWidget(self.btn_check)
        row.addStretch()
        row.addWidget(Button("Cancel", "text", command=self.reject))
        ok = Button("Apply", "filled", command=self.accept)
        ok.setDefault(True)
        row.addWidget(ok)
        lay.addLayout(row)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)

    def showEvent(self, e):
        super().showEvent(e)
        set_titlebar(self, theme.current() == "dark")

    def done(self, result):
        self.cancel.set()
        self.timer.stop()
        super().done(result)

    def add_row(self, code, checked):
        item = QTreeWidgetItem(["", code, LANGUAGES.get(code, code), ""])
        item.setFlags((item.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
        item.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
        self.tree.addTopLevelItem(item)

    def items(self):
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def selected(self):
        return [it.text(1) for it in self.items() if it.checkState(0) == Qt.Checked]

    def check(self):
        self.btn_check.setEnabled(False)
        self.info.setText("Checking MangaDex...")
        threading.Thread(target=availability_worker, args=(self.manga_ids, self.q, self.cancel),
                         daemon=True).start()

    def poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "avail_progress":
                    self.info.setText(f"Checking MangaDex...  {msg[1]} / {msg[2]} manga")
                else:
                    self.show_counts(msg[1], msg[2])
        except queue.Empty:
            pass

    def show_counts(self, counts, error):
        self.btn_check.setEnabled(True)
        if error:
            self.info.setText(f"Check failed ({error}). Try again.")
            return
        known = {it.text(1) for it in self.items()}
        for code in counts:
            if code not in known and code != "unknown":
                self.add_row(code, False)
        # Languages with covers first, most common at the top.
        rows = [self.tree.takeTopLevelItem(0) for _ in range(self.tree.topLevelItemCount())]
        rows.sort(key=lambda it: (-counts.get(it.text(1), (0, 0))[1],
                                  -counts.get(it.text(1), (0, 0))[0]))
        for it in rows:
            n, m = counts.get(it.text(1), (0, 0))
            it.setText(3, f"{n} cover(s) in {m} manga" if n else "none")
            self.tree.addTopLevelItem(it)
        found = sum(1 for c in counts if c != "unknown")
        self.info.setText(f"{found} language(s) available across {len(self.manga_ids)} manga.")


class CoversPage(QWidget):
    ORDER = {"uncertain": 0, "notfound": 1, "unmatched": 2, "matched": 3, "saved": 4}
    LABEL = {"matched": "Matched", "saved": "Matched (saved)", "uncertain": "Uncertain",
             "notfound": "Not found", "unmatched": "Not matched"}

    def __init__(self, app, saved: dict):
        super().__init__()
        self.app = app
        self.matches = load_json(MATCHES_FILE, {})
        self.unresolved = load_json(UNRESOLVED_FILE, {})
        self.rows: dict = {}
        self.items: dict = {}
        self.q: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self._building = False
        self.err_count = 0
        self.total_ok = self.total_skipped = 0
        self.scan_total = self.dl_total = self.dl_done = 0
        self.cur_folder = ""
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(100)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 20, 28, 16)
        root.setSpacing(14)

        # ---- options card
        opts = card()
        langrow = QHBoxLayout()
        langrow.setSpacing(10)
        label = QLabel("Cover language")
        label.setObjectName("muted")
        langrow.addWidget(label)
        self.lang_ja = Button("Japanese only (ja)", "segment")
        self.lang_all = Button("All languages", "segment")
        self.lang_custom = Button("Custom", "segment")
        group = QButtonGroup(self)
        for b in (self.lang_ja, self.lang_all, self.lang_custom):
            b.setCheckable(True)
            group.addButton(b)
            langrow.addWidget(b)
        self.custom_edit = QLineEdit(str(saved.get("lang_custom", "ja, en")))
        self.custom_edit.setPlaceholderText("Language codes, e.g. ja, en, zh-hk")
        self.custom_edit.setMinimumHeight(36)
        langrow.addWidget(self.custom_edit, 1)
        self.btn_langs = Button("Supported languages...", "text", command=self.pick_languages)
        langrow.addWidget(self.btn_langs)
        langrow.addStretch()
        {"all": self.lang_all, "custom": self.lang_custom}.get(
            saved.get("lang"), self.lang_ja).setChecked(True)
        self.custom_edit.setVisible(self.lang_custom.isChecked())
        self.lang_custom.toggled.connect(self.custom_edit.setVisible)
        opts.lay.addLayout(langrow)
        self.research = Switch("Re-search folders that weren't matched")
        opts.lay.addWidget(self.research)
        opts.lay.addWidget(muted("Uses the shared parent folder above as the manga root. Covers go "
                                 "into a 'Covers' folder inside each manga; existing files are "
                                 "never overwritten."))
        root.addWidget(opts)

        # ---- actions + progress
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.btn_scan = Button("Scan folders", "filled", command=self.start_scan)
        self.btn_dl = Button("Download covers", "filled", command=self.start_download)
        self.btn_cancel = Button("Cancel", "tonal", command=self.cancel_run)
        self.btn_dl.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        for w in (self.btn_scan, self.btn_dl, self.btn_cancel):
            bar.addWidget(w)
        bar.addSpacing(14)
        bar.addWidget(self.bar, 1)
        root.addLayout(bar)
        self.detail = muted()
        root.addWidget(self.detail)

        # ---- result tabs
        self.tabs = QTabWidget()
        prev = QWidget()
        pl = QVBoxLayout(prev)
        pl.setContentsMargins(0, 10, 0, 0)
        top = QHBoxLayout()
        self.summary = QLabel("Nothing scanned yet.")
        self.summary.setStyleSheet("font-weight: 600;")
        self.btn_tick = Button("Tick all ready", "text", compact=True, command=lambda: self.set_all(True))
        self.btn_untick = Button("Untick all", "text", compact=True, command=lambda: self.set_all(False))
        top.addWidget(self.summary)
        top.addStretch()
        top.addWidget(self.btn_tick)
        top.addWidget(self.btn_untick)
        pl.addLayout(top)
        pl.addWidget(muted("Tick the box to include a folder. Right-click a folder to fix or "
                           "forget its match (double-click also fixes)."))
        self.tree = make_tree(["Use", "Folder", "Status", "MangaDex match"], [70, 300, 150, 360])
        self.tree.itemChanged.connect(self.on_item_changed)
        self.tree.itemDoubleClicked.connect(self.on_double)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.on_context)
        pl.addWidget(self.tree, 1)
        self.tabs.addTab(prev, "Preview")
        self.res_tree = make_tree(["Folder", "Downloaded", "Skipped", "Failed"], [420, 110, 110, 110])
        self.tabs.addTab(self.res_tree, "Results")
        self.err_log = LogBox()
        self.tabs.addTab(self.err_log, "Errored  0")
        root.addWidget(self.tabs, 1)

        self.status = muted("Idle. Press Scan folders to begin.")
        root.addWidget(self.status)

    # ------------------------------------------------ theme / settings
    def on_theme(self):
        self.err_log.on_theme()
        for iid in self.rows:
            self.refresh_row(iid)

    def settings(self) -> dict:
        lang = "all" if self.lang_all.isChecked() else \
            "custom" if self.lang_custom.isChecked() else "ja"
        return {"lang": lang, "lang_custom": self.custom_edit.text()}

    def pick_languages(self):
        ids = [r["id"] for r in self.rows.values() if r["checked"] and r["id"]]
        dlg = LanguageDialog(self, parse_locales(self.custom_edit.text())[0], ids)
        if dlg.exec() == QDialog.Accepted:
            self.custom_edit.setText(", ".join(dlg.selected()))
            self.lang_custom.setChecked(True)
            self.app.persist()

    # ------------------------------------------------ helpers
    def set_busy(self, busy):
        self.busy = busy
        self.btn_scan.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.research.setEnabled(not busy)
        self.lang_ja.setEnabled(not busy)
        self.lang_all.setEnabled(not busy)
        self.lang_custom.setEnabled(not busy)
        self.custom_edit.setEnabled(not busy)
        self.btn_langs.setEnabled(not busy)
        self.btn_tick.setEnabled(not busy)
        self.btn_untick.setEnabled(not busy)
        self.tree.setEnabled(not busy)
        if busy:
            self.btn_dl.setEnabled(False)
        else:
            self.refresh_dl_button()

    def refresh_dl_button(self):
        ready = any(r["checked"] and r["id"] for r in self.rows.values())
        self.btn_dl.setEnabled(ready and not self.busy)

    def refresh_row(self, iid):
        r, it = self.rows[iid], self.items[iid]
        match = r["title"] if r["title"] else r["note"]
        if not r["title"] and r["cands"] and r["status"] in ("uncertain", "notfound"):
            match = (r["note"] + "  -  " if r["note"] else "") + \
                f"{len(r['cands'])} candidate(s), right-click to fix"
        self._building = True
        flags = it.flags()
        if r["id"]:
            it.setFlags(flags | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked if r["checked"] else Qt.Unchecked)
        else:
            it.setFlags(flags & ~Qt.ItemIsUserCheckable)
            it.setData(0, Qt.CheckStateRole, None)
        it.setText(1, iid)
        it.setText(2, self.LABEL[r["status"]])
        it.setText(3, match)
        tint = {"uncertain": theme.WARN, "notfound": theme.ERROR, "unmatched": theme.ERROR}.get(r["status"])
        brush = QBrush(QColor(blend(theme.SURFACE, tint, .16))) if tint else QBrush()
        for c in range(4):
            it.setBackground(c, brush)
        self._building = False

    def update_summary(self):
        counts: dict = {}
        for r in self.rows.values():
            key = "matched" if r["status"] in ("matched", "saved") else r["status"]
            counts[key] = counts.get(key, 0) + 1
        nf = counts.get("notfound", 0) + counts.get("unmatched", 0)
        ticked = sum(1 for r in self.rows.values() if r["checked"] and r["id"])
        self.summary.setText(f"{counts.get('matched', 0)} matched  \u00b7  {counts.get('uncertain', 0)} "
                             f"uncertain  \u00b7  {nf} not found  \u00b7  {ticked} ticked")

    def set_match(self, iid, mid, title):
        r = self.rows[iid]
        r.update(id=mid, title=title, status="saved", checked=True, note="")
        self.matches[iid] = {"id": mid, "title": title}
        save_json(MATCHES_FILE, self.matches)
        if self.unresolved.pop(iid, None) is not None:
            save_json(UNRESOLVED_FILE, self.unresolved)
        self.refresh_row(iid)
        self.update_summary()
        self.refresh_dl_button()

    # ------------------------------------------------ preview interactions
    def on_item_changed(self, item, col):
        if self._building or col != 0:
            return
        iid = item.text(1)
        r = self.rows.get(iid)
        if r is None or not r["id"]:
            return
        r["checked"] = item.checkState(0) == Qt.Checked
        self.update_summary()
        self.refresh_dl_button()

    def on_double(self, item, col):
        if not self.busy and col != 0:
            FixDialog(self, item.text(1)).exec()

    def on_context(self, pos):
        item = self.tree.itemAt(pos)
        if item is None or self.busy:
            return
        iid = item.text(1)
        self.tree.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("Fix match...", lambda: FixDialog(self, iid).exec())
        act = menu.addAction("Forget saved match", lambda: self.forget(iid))
        act.setEnabled(iid in self.matches)
        menu.addSeparator()
        tick = menu.addAction("Tick / untick for download", lambda: self.toggle(iid))
        tick.setEnabled(bool(self.rows[iid]["id"]))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def toggle(self, iid):
        r = self.rows[iid]
        if r["id"]:
            r["checked"] = not r["checked"]
            self.refresh_row(iid)
            self.update_summary()
            self.refresh_dl_button()

    def set_all(self, value):
        if self.busy:
            return
        for iid, r in self.rows.items():
            r["checked"] = bool(value and r["id"])
            self.refresh_row(iid)
        self.update_summary()
        self.refresh_dl_button()

    def forget(self, iid):
        if iid in self.matches:
            del self.matches[iid]
            save_json(MATCHES_FILE, self.matches)
        self.rows[iid].update(id=None, title="", status="unmatched", checked=False,
                              note="saved match cleared (scan again, or right-click > Fix match)")
        self.refresh_row(iid)
        self.update_summary()
        self.refresh_dl_button()

    # ------------------------------------------------ scan
    def start_scan(self):
        root = self.app.folder_value()
        if not os.path.isdir(root):
            QMessageBox.critical(self, "Folder not found", f"This folder doesn't exist:\n{root}")
            return
        self.app.persist()
        self.tree.clear()
        self.rows.clear()
        self.items.clear()
        self.cancel.clear()
        self.set_busy(True)
        self.tabs.setCurrentIndex(0)
        self.cur_folder = ""
        self.detail.setText("")
        self.status.setText("Scanning folders...")
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.summary.setText("Scanning...")
        threading.Thread(target=scan_worker,
                         args=(root, dict(self.matches), dict(self.unresolved),
                               self.research.isChecked(), self.q, self.cancel),
                         daemon=True).start()

    # ------------------------------------------------ download
    def cancel_run(self):
        self.cancel.set()
        self.status.setText("Cancelling after the current file...")

    def start_download(self):
        root = self.app.folder_value()
        jobs = [(iid, os.path.join(root, iid), r["id"]) for iid, r in self.rows.items()
                if r["checked"] and r["id"]]
        if not jobs:
            return
        locales = None if self.lang_all.isChecked() else ["ja"]
        if self.lang_custom.isChecked():
            locales, bad = parse_locales(self.custom_edit.text())
            if bad or not locales:
                QMessageBox.warning(self, "Check the language codes",
                                    f"Not a language code: {', '.join(bad)}" if bad else
                                    "Type at least one code, or press Supported languages.")
                return
        self.app.persist()
        self.cancel.clear()
        self.res_tree.clear()
        self.err_log.wipe()
        self.err_count = 0
        self.tabs.setTabText(2, "Errored  0")
        self.total_ok = self.total_skipped = 0
        self.dl_done = 0
        self.set_busy(True)
        self.tabs.setCurrentIndex(1)
        self.status.setText("Starting...")
        threading.Thread(target=download_worker, args=(jobs, locales, self.q, self.cancel),
                         daemon=True).start()

    # ------------------------------------------------ queue polling
    def _progress(self, value, maximum):
        self.bar.setRange(0, max(maximum, 1))
        self.bar.setValue(value)

    def poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                self.handle(msg)
        except queue.Empty:
            pass

    def handle(self, msg):
        kind = msg[0]
        if kind == "scan_total":
            self.scan_total = max(msg[1], 1)
            self._progress(0, self.scan_total)
        elif kind == "scan_saved":
            _, n_saved, n_cached, n_new = msg
            self._progress(n_saved + n_cached, self.scan_total)
            self.update_summary()
            text = f"Loaded {n_saved} saved matches"
            if n_cached:
                text += f" and {n_cached} unresolved folders from the last scan"
            text += (f". Searching {n_new} new folder(s)..." if n_new else ". Nothing new to search.")
            self.status.setText(text)
        elif kind == "scan_progress":
            self._progress(msg[1], self.scan_total)
            self.detail.setText(f"Searching MangaDex: {msg[2]}")
            self.status.setText(f"Searching new folders...  {msg[1]} / {self.scan_total}")
        elif kind == "row":
            _, name, status, mid, title, cands, note = msg
            self.rows[name] = {"status": status, "id": mid, "title": title, "cands": cands,
                               "note": note, "checked": status in ("matched", "saved")}
            item = QTreeWidgetItem(["", name, "", ""])
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.items[name] = item
            self.tree.addTopLevelItem(item)
            self.refresh_row(name)
            if status == "matched":
                self.matches[name] = {"id": mid, "title": title}
                self.unresolved.pop(name, None)
            elif status in ("uncertain", "notfound") and not note.startswith("search failed"):
                self.unresolved[name] = {"status": status, "cands": [list(c) for c in cands],
                                         "note": note}
        elif kind == "scan_error":
            QMessageBox.critical(self, "Scan failed", msg[1])
            self.status.setText("Scan failed.")
            self.set_busy(False)
        elif kind == "scan_done":
            save_json(MATCHES_FILE, self.matches)
            save_json(UNRESOLVED_FILE, self.unresolved)
            order = sorted(self.rows, key=lambda k: (self.ORDER[self.rows[k]["status"]], k.lower()))
            self.tree.setUpdatesEnabled(False)
            for iid in order:
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(self.items[iid]))
            for iid in order:
                self.tree.addTopLevelItem(self.items[iid])
            self.tree.setUpdatesEnabled(True)
            self.update_summary()
            self.detail.setText("")
            self.status.setText("Scan finished. Review the Preview list, then press Download covers.")
            self._progress(0, 1)
            self.set_busy(False)
        elif kind == "dl_total":
            self.dl_total = max(msg[1], 1)
            self._progress(0, self.dl_total)
        elif kind == "folder_start":
            self.cur_folder = msg[1]
            self.detail.setText(msg[1])
            self.status.setText(f"Downloading covers...  folder {msg[2]} / {self.dl_total}")
        elif kind == "file":
            self.detail.setText(f"{self.cur_folder}   \u00b7   {msg[1]}")
        elif kind == "skipped":
            self.detail.setText(f"{self.cur_folder}   \u00b7   {msg[1]} (already exists)")
        elif kind == "err":
            self.err_log.add(f"{self.cur_folder}: {msg[1]}", "problem")
            self.err_count += 1
            self.tabs.setTabText(2, f"Errored  {self.err_count}")
        elif kind == "folder_done":
            _, name, ok, skipped, err = msg
            self.total_ok += ok
            self.total_skipped += skipped
            it = QTreeWidgetItem([name, str(ok), str(skipped), str(err)])
            for c in (1, 2, 3):
                it.setTextAlignment(c, Qt.AlignCenter)
            if err:
                for c in range(4):
                    it.setBackground(c, QBrush(QColor(blend(theme.SURFACE, theme.ERROR, .14))))
            self.res_tree.addTopLevelItem(it)
            self.res_tree.scrollToItem(it)
            self.dl_done += 1
            self._progress(self.dl_done, self.dl_total)
        elif kind == "dl_done":
            self.detail.setText("")
            word = "Cancelled" if msg[1] else "Finished"
            self.status.setText(f"{word}:  {self.total_ok} downloaded  \u00b7  "
                                f"{self.total_skipped} skipped  \u00b7  {self.err_count} errors")
            self.set_busy(False)
