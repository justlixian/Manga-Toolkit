"""Rename & Merge screen."""
from __future__ import annotations

import os
import queue
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QTabWidget,
                               QVBoxLayout, QWidget)

from chapterlib import (CANCEL, DEFAULT_MAX_PART, DEFAULT_WORD, MAX_PART_LIMIT, clean_word, worker)
from ui.widgets import Button, LogBox, Stepper, Switch, card, muted


class RenamePage(QWidget):
    TABS = (("ok", "OK"), ("problem", "Problems"), ("skipped", "Skipped"))

    def __init__(self, app, saved: dict):
        super().__init__()
        self.app = app
        self.q: queue.Queue = queue.Queue()
        self.running = False
        self.closing = False
        self.run_dry = False
        self.run_params = ("", True, False, DEFAULT_MAX_PART, DEFAULT_WORD, False)
        self.preview_params: tuple | None = None   # settings of the last finished preview
        self.progress = (0, 0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

        def flag(key, default):
            v = saved.get(key, default)
            return v if isinstance(v, bool) else default

        mp = saved.get("max_part", DEFAULT_MAX_PART)
        mp = mp if isinstance(mp, int) and not isinstance(mp, bool) else DEFAULT_MAX_PART

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 20, 28, 16)
        root.setSpacing(14)

        # ---- options card
        opts = card()
        row = QHBoxLayout()
        self.dry = Switch("Preview only (change nothing)", flag("dry", False))
        self.auto_check = Switch("Check for missing chapters after a run", flag("auto_check", False))
        row.addWidget(self.dry)
        row.addSpacing(32)
        row.addWidget(self.auto_check)
        row.addStretch()
        opts.lay.addLayout(row)

        # naming: "Chapter 5.cbz" / "Issue 5.cbz" / any other word
        name_row = QHBoxLayout()
        name_row.setSpacing(10)
        name_lbl = QLabel("Name files as")
        name_lbl.setObjectName("muted")
        name_row.addWidget(name_lbl)
        self.word_buttons = {}
        group = QButtonGroup(self)
        for key, text in (("Chapter", "Chapter N"), ("Issue", "Issue N"), ("Other", "Other")):
            b = Button(text, "segment")
            b.setCheckable(True)
            group.addButton(b)
            name_row.addWidget(b)
            self.word_buttons[key] = b
        self.word_edit = QLineEdit()
        self.word_edit.setPlaceholderText("word, e.g. Episode")
        self.word_edit.setMaxLength(24)
        self.word_edit.setFixedWidth(190)
        name_row.addWidget(self.word_edit)
        name_row.addStretch()
        opts.lay.addLayout(name_row)
        saved_word = saved.get("label_word") if isinstance(saved.get("label_word"), str) else DEFAULT_WORD
        saved_word = clean_word(saved_word)
        if saved_word in ("Chapter", "Issue"):
            self.word_buttons[saved_word].setChecked(True)
        else:
            self.word_buttons["Other"].setChecked(True)
            self.word_edit.setText(saved_word)
        self.fix_title = Switch("Also update the Title inside ComicInfo.xml (Chapter 01 -> Issue 1)",
                                flag("fix_title", False))
        opts.lay.addWidget(self.fix_title)
        self.merge = Switch("Merge split chapters (N.1, N.2, ...)", flag("merge", True))
        opts.lay.addWidget(self.merge)
        sub = QHBoxLayout()
        sub.setContentsMargins(54, 0, 0, 0)
        self.stepper = Stepper("Merge parts .1 up to", min(max(mp, 2), MAX_PART_LIMIT), 2,
                               MAX_PART_LIMIT, fmt=".{}")
        self.keep = Switch("Keep original parts after merging", flag("keep", False))
        sub.addWidget(self.stepper)
        sub.addSpacing(28)
        sub.addWidget(self.keep)
        sub.addStretch()
        opts.lay.addLayout(sub)
        note = muted("A chapter like 5.5 only merges if it falls inside this range.")
        note.setContentsMargins(54, 0, 0, 0)
        opts.lay.addWidget(note)
        root.addWidget(opts)

        # ---- actions + progress
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.btn = Button("Start", "filled", command=self.start)
        self.cancel_btn = Button("Cancel", "tonal", command=self.cancel)
        self.cancel_btn.setEnabled(False)
        self.apply_btn = Button("Apply this preview", "filled", command=self.apply_preview)
        self.apply_btn.hide()
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.prog_lbl = muted()
        for w in (self.btn, self.cancel_btn, self.apply_btn):
            bar.addWidget(w)
        bar.addSpacing(14)
        bar.addWidget(self.bar, 1)
        bar.addWidget(self.prog_lbl)
        root.addLayout(bar)

        # ---- results
        self.tabs = QTabWidget()
        self.boxes: dict = {}
        for kind, title in self.TABS:
            box = LogBox()
            self.boxes[kind] = box
            self.tabs.addTab(box, title)
        root.addWidget(self.tabs, 1)
        self.status = muted("Choose a folder and press Start.")
        root.addWidget(self.status)

        # changing any setting invalidates a finished preview
        app.folder.textChanged.connect(self.hide_apply)
        for sw in (self.dry, self.merge, self.keep, self.fix_title):
            sw.toggled.connect(self.hide_apply)
        for b in self.word_buttons.values():
            b.toggled.connect(self.hide_apply)
            b.toggled.connect(self.sync_options)
        self.word_edit.textChanged.connect(self.hide_apply)
        self.stepper.valueChanged.connect(self.hide_apply)
        self.merge.toggled.connect(self.sync_options)
        self.sync_options()
        self.reset_results()

    # -- settings / state
    def label_word(self) -> str:
        """The word files are named with: Chapter, Issue or the custom one."""
        for key in ("Chapter", "Issue"):
            if self.word_buttons[key].isChecked():
                return key
        return clean_word(self.word_edit.text())

    def current_params(self) -> tuple:
        """(folder, merge, keep, max_part, word, fix_title)"""
        return (self.app.folder_value(), self.merge.isChecked(), self.keep.isChecked(),
                min(max(self.stepper.value(), 2), MAX_PART_LIMIT), self.label_word(),
                self.fix_title.isChecked())

    def settings(self) -> dict:
        _, merge, keep, mp, word, fix_title = self.current_params()
        return {"dry": self.dry.isChecked(), "merge": merge, "keep": keep, "max_part": mp,
                "auto_check": self.auto_check.isChecked(), "label_word": word,
                "fix_title": fix_title}

    def sync_options(self, *_):
        """Keep-originals and the merge range only matter while merging is on."""
        on = self.merge.isChecked()
        self.keep.setEnabled(on)
        self.stepper.setEnabled(on)
        self.word_edit.setEnabled(self.word_buttons["Other"].isChecked())

    def hide_apply(self, *_):
        self.preview_params = None
        self.apply_btn.hide()

    def on_theme(self):
        for box in self.boxes.values():
            box.on_theme()

    def reset_results(self):
        self.counts = {k: 0 for k, _ in self.TABS}
        self.current_folder = None
        self.header_shown = {k: None for k, _ in self.TABS}
        self.summary = None
        self.progress = (0, 0)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.prog_lbl.setText("")
        for box in self.boxes.values():
            box.wipe()
        self.refresh_titles()

    def refresh_titles(self):
        for i, (kind, title) in enumerate(self.TABS):
            self.tabs.setTabText(i, f"{title}  {self.counts[kind]}")

    def add_entry(self, kind, lines):
        box = self.boxes[kind]
        if self.header_shown[kind] != self.current_folder:
            box.add(f"[{self.current_folder}]", "head")
            self.header_shown[kind] = self.current_folder
        box.add(f"  {lines[0]}", kind)
        for extra in lines[1:]:
            box.add(f"      {extra}", "detail")
        self.counts[kind] += 1

    # -- actions
    def start(self):
        folder, merge, keep, mp, word, fix_title = self.current_params()
        if not folder or not os.path.isdir(folder):
            self.status.setText("Folder not found - choose a valid folder.")
            return
        self.app.persist()
        self.begin(folder, self.dry.isChecked(), merge, keep, mp, word, fix_title)

    def apply_preview(self):
        if not self.preview_params:
            return
        folder, merge, keep, mp, word, fix_title = self.preview_params
        if not os.path.isdir(folder):
            self.status.setText("Folder not found - choose a valid folder.")
            return
        self.begin(folder, False, merge, keep, mp, word, fix_title)

    def begin(self, folder, dry, merge, keep, max_part, word=DEFAULT_WORD, fix_title=False):
        self.hide_apply()
        self.reset_results()
        self.run_dry = dry
        self.run_params = (folder, merge, keep, max_part, word, fix_title)
        if dry:
            self.boxes["ok"].add("PREVIEW ONLY - nothing was changed.", "note")
        CANCEL.clear()
        self.running = True
        self.btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText("Cancel")
        self.status.setText("Working...")
        threading.Thread(target=worker, args=(folder, dry, merge, keep, max_part, self.q, word, fix_title),
                         daemon=True).start()
        self.timer.start(100)

    def cancel(self):
        if self.running:
            CANCEL.set()
            self.cancel_btn.setEnabled(False)
            self.cancel_btn.setText("Cancelling...")
            self.status.setText("Cancelling... finishing the current step.")

    def poll(self):
        finished = False
        try:
            while True:
                item = self.q.get_nowait()
                if item is None:
                    finished = True
                    continue
                kind, payload = item
                if kind == "folder":
                    self.current_folder = payload
                elif kind == "summary":
                    self.summary = payload
                elif kind == "progress":
                    self.progress = payload
                else:
                    self.add_entry(kind, payload)
        except queue.Empty:
            pass
        self.refresh_titles()
        done, total = self.progress
        self.bar.setRange(0, max(total, 1))
        self.bar.setValue(done)
        self.prog_lbl.setText(f"{done} / {total} files" if total else "")

        if not finished:
            if not CANCEL.is_set():
                self.status.setText("Working...")
            return

        self.timer.stop()
        self.running = False
        self.btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("Cancel")
        s = self.summary or {}
        cancelled = s.get("cancelled", False)
        if not cancelled:
            self.bar.setRange(0, max(total, 1))
            self.bar.setValue(max(total, 1))
        prefix = "Cancelled: " if cancelled else ("Preview: " if self.run_dry else "Finished: ")
        merged = (f"{s.get('merged_groups', 0)} merged "
                  f"({s.get('merged_files', 0)} files), ") if self.run_params[1] else ""
        titles = f"{s.get('titles', 0)} titles fixed, " if self.run_params[5] else ""
        text = (f"{prefix}{merged}{s.get('renamed', 0)} renamed, {titles}"
                f"{s.get('skipped', 0)} skipped, {s.get('problems', 0)} problems.")
        if total == 0:
            text = "No .cbz files found in that folder."
        self.status.setText(text)
        self.tabs.setCurrentIndex(1 if self.counts["problem"] else 0)  # jump to Problems if any

        if self.closing:
            self.app.finish_close()
            return
        if self.run_dry and not cancelled and (s.get("renamed") or s.get("merged_groups") or s.get("titles")):
            self.preview_params = self.run_params
            self.apply_btn.show()
        if not self.run_dry and not cancelled and self.auto_check.isChecked():
            self.app.missing.start_scan(folder=self.run_params[0], quiet=True)
