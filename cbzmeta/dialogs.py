"""dialogs.py - the small windows of the Metadata screen: alias editor, series manager, settings,
and a read-only text window for results."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QTreeWidgetItem, QVBoxLayout)

import theme
from tabs.missing import make_tree
from ui.widgets import Button, Stepper, Switch, muted, set_titlebar
from cbzmeta.seriesdb import SeriesDatabase

MAX_THREADS = 16


class Dialog(QDialog):
    """A dialog that follows the app's dark / light title bar."""

    def __init__(self, parent, title: str, min_width: int = 0):
        super().__init__(parent)
        self.setWindowTitle(title)
        if min_width:
            self.setMinimumWidth(min_width)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(24, 20, 24, 20)
        self.lay.setSpacing(8)

    def showEvent(self, e):
        super().showEvent(e)
        set_titlebar(self, theme.current() == "dark")


class TextDialog(Dialog):
    """Read-only text in a scrollable window (match results, error lists)."""

    def __init__(self, parent, title: str, text: str, heading: str = "", size=(760, 520)):
        super().__init__(parent, title)
        self.resize(*size)
        if heading:
            self.lay.addWidget(QLabel(heading))
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setPlainText(text)
        self.lay.addWidget(box, 1)
        row = QHBoxLayout()
        row.addStretch()
        close = Button("Close", "filled", command=self.accept)
        close.setDefault(True)
        row.addWidget(close)
        self.lay.addSpacing(6)
        self.lay.addLayout(row)


class AliasEditorDialog(Dialog):
    """Alternative names for a series, one per line. `result` is the list, or None if cancelled."""

    def __init__(self, parent, series_name: str, aliases=None):
        super().__init__(parent, f"Edit aliases - {series_name}", 520)
        self.result: list | None = None
        self.resize(520, 440)
        self.lay.addWidget(muted("Series"))
        name = QLabel(series_name)
        name.setWordWrap(True)
        self.lay.addWidget(name)
        self.lay.addSpacing(6)
        self.lay.addWidget(muted("Aliases, one per line. They are used when matching files to this "
                                 "series automatically."))
        self.box = QPlainTextEdit()
        self.box.setPlainText("\n".join(aliases or []))
        self.lay.addWidget(self.box, 1)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(Button("Cancel", "text", command=self.reject))
        ok = Button("Save", "filled", command=self.save)
        ok.setDefault(True)
        row.addWidget(ok)
        self.lay.addSpacing(6)
        self.lay.addLayout(row)

    def save(self):
        self.result = [ln.strip() for ln in self.box.toPlainText().split("\n") if ln.strip()]
        self.accept()


class SettingsDialog(Dialog):
    """Write options. `result` is a dict of the new values, or None if cancelled."""

    def __init__(self, parent, backup: bool, folder_name: bool, threads: int,
                 can_update: bool = True):
        super().__init__(parent, "Metadata settings", 460)
        self.result: dict | None = None
        self.update_dump = False
        self.backup = Switch("Keep a .bak copy of each file before writing", backup)
        self.folder = Switch("Use the folder name as the series title", folder_name)
        self.threads = Stepper("Write threads (0 = automatic)", threads, 0, MAX_THREADS)
        self.lay.addWidget(self.backup)
        self.lay.addWidget(self.folder)
        self.lay.addSpacing(4)
        self.lay.addWidget(self.threads)
        self.lay.addSpacing(8)
        dump_btn = Button("Download / update dump", "outlined", command=self.save_and_update)
        dump_btn.setEnabled(can_update)
        self.lay.addWidget(dump_btn)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(Button("Cancel", "text", command=self.reject))
        ok = Button("Save", "filled", command=self.save)
        ok.setDefault(True)
        row.addWidget(ok)
        self.lay.addSpacing(14)
        self.lay.addLayout(row)

    def save_and_update(self):
        self.update_dump = True
        self.save()

    def save(self):
        self.result = {"backup": self.backup.isChecked(), "folder_name": self.folder.isChecked(),
                       "threads": self.threads.value()}
        self.accept()


def _fmt_date(value) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return str(value)


class SeriesManagerDialog(Dialog):
    """Saved series. After exec() the caller reads:

      selected_series  name to load (None when matching)
      load_to_all      apply to every loaded file (True) or just the selected one (False)
      match_mode       True when 'Match' was chosen instead of a series
    """

    def __init__(self, parent, db: SeriesDatabase):
        super().__init__(parent, "Series database", 760)
        self.db = db
        self.selected_series: str | None = None
        self.load_to_all = True
        self.match_mode = False
        self.resize(980, 640)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search saved series by name or alias")
        self.search.textChanged.connect(self.on_search)
        self.lay.addWidget(self.search)

        self.tree = make_tree(["Series name", "Aliases", "Last updated"], [320, 380, 160])
        self.tree.itemDoubleClicked.connect(lambda *_: self.load(True))
        self.lay.addWidget(self.tree, 1)
        self.lay.addWidget(muted("Double-click a series to load it into every file."))

        row = QHBoxLayout()
        row.setSpacing(8)
        for text, kind, fn in (("Load to all files", "filled", lambda: self.load(True)),
                               ("Load to selected file", "tonal", lambda: self.load(False)),
                               ("Match file", "tonal", lambda: self.match(False)),
                               ("Match all", "tonal", lambda: self.match(True))):
            row.addWidget(Button(text, kind, command=fn))
        row.addStretch()
        row.addWidget(Button("Edit aliases", "outlined", command=self.edit_aliases))
        row.addWidget(Button("Delete", "danger", command=self.delete))
        row.addWidget(Button("Close", "text", command=self.reject))
        self.lay.addLayout(row)
        self.refresh()

    # ------------------------------------------------------------ list
    def refresh(self):
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.fill(self.db.get_all_series_with_aliases())

    def fill(self, rows):
        self.tree.clear()
        for row in rows:
            try:
                name, updated, aliases = row if len(row) == 3 else (row[0], row[1], [])
                if isinstance(aliases, str):
                    aliases = aliases.split("|")
                text = ", ".join(a.strip() for a in aliases if a and a.strip())
                self.tree.addTopLevelItem(QTreeWidgetItem([name, text, _fmt_date(updated)]))
            except Exception:  # noqa: BLE001
                self.tree.addTopLevelItem(QTreeWidgetItem([str(row[0]) if row else "Error", "Error", ""]))

    def on_search(self, text: str):
        term = text.strip()
        self.fill(self.db.search_series_with_aliases(term) if term
                  else self.db.get_all_series_with_aliases())

    def current(self, action: str):
        item = self.tree.currentItem()
        if item is None:
            QMessageBox.warning(self, "No selection", f"Select a series to {action}.")
            return None
        return item.text(0)

    # ------------------------------------------------------------ actions
    def load(self, to_all: bool):
        name = self.current("load")
        if name:
            self.selected_series, self.load_to_all, self.match_mode = name, to_all, False
            self.accept()

    def match(self, all_files: bool):
        self.selected_series, self.load_to_all, self.match_mode = None, all_files, True
        self.accept()

    def edit_aliases(self):
        name = self.current("edit aliases for")
        if not name:
            return
        dlg = AliasEditorDialog(self, name, self.db.load_series_aliases(name))
        dlg.exec()
        if dlg.result is not None:
            if self.db.save_series_aliases(name, dlg.result):
                self.refresh()
            else:
                QMessageBox.critical(self, "Error", f"Could not update the aliases for '{name}'.")

    def delete(self):
        name = self.current("delete")
        if not name:
            return
        if QMessageBox.question(self, "Delete series",
                                f"Delete '{name}' and its aliases from the database?") \
                == QMessageBox.Yes:
            if self.db.delete_series(name):
                self.refresh()
            else:
                QMessageBox.critical(self, "Error", f"Could not delete '{name}'.")
