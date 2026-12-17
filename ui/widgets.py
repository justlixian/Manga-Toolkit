"""widgets.py - the Material-style controls shared by every screen.

Buttons take their look from `kind` (filled / tonal / outlined / text / danger ...) through the
stylesheet in theme.py; only icons and the switch are painted by hand.
"""
from __future__ import annotations

import weakref

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QTextEdit,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

import theme
from theme import blend
from ui import icons

_WITH_ICONS: "weakref.WeakSet" = weakref.WeakSet()


def refresh_icons() -> None:
    for w in list(_WITH_ICONS):
        w.refresh_icon()


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


class Button(QPushButton):
    """Pill button. kind: filled | tonal | outlined | text | danger | fab | segment."""
    _ICON_COLOR = {"filled": "ON_PRIMARY", "tonal": "ON_SECONDARY_CONT", "outlined": "PRIMARY",
                   "text": "PRIMARY", "danger": "ON_ERROR_CONT", "fab": "ON_PRIMARY_CONT",
                   "segment": "ON_SURFACE"}

    def __init__(self, text="", kind="tonal", icon=None, command=None, compact=False):
        super().__init__(text)
        self.kind, self.icon_name = kind, icon
        self.setProperty("kind", kind)
        if compact:
            self.setProperty("compact", True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        if command:
            self.clicked.connect(lambda _=False: command())
        if icon:
            self.setIconSize(QSize(18, 18))
            _WITH_ICONS.add(self)
            self.refresh_icon()

    def refresh_icon(self):
        if not self.icon_name:
            return
        col = getattr(theme, self._ICON_COLOR.get(self.kind, "PRIMARY"))
        off = blend(theme.SURFACE, theme.ON_SURFACE, .38)
        self.setIcon(icons.icon(self.icon_name, col, off, 18))

    def set_text(self, text: str, icon: str | None = None):
        self.setText(text)
        if icon:
            self.icon_name = icon
            self.refresh_icon()


class IconButton(QToolButton):
    """Round icon button. kind: standard | tonal | filled | danger."""
    _ICON_COLOR = {"standard": "ON_SURFACE_VAR", "tonal": "ON_SECONDARY_CONT",
                   "filled": "ON_PRIMARY", "danger": "ON_ERROR_CONT"}

    def __init__(self, icon, command=None, kind="standard", tooltip="", compact=False, size=22):
        super().__init__()
        self.icon_name, self.kind, self._isz = icon, kind, size
        self.setProperty("kind", kind)
        if compact:
            self.setProperty("compact", True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setIconSize(QSize(size, size))
        if tooltip:
            self.setToolTip(tooltip)
        if command:
            self.clicked.connect(lambda _=False: command())
        _WITH_ICONS.add(self)
        self.refresh_icon()

    def refresh_icon(self):
        col = getattr(theme, self._ICON_COLOR.get(self.kind, "ON_SURFACE_VAR"))
        off = blend(theme.SURFACE, theme.ON_SURFACE, .38)
        self.setIcon(icons.icon(self.icon_name, col, off, self._isz))

    def set_icon(self, name: str):
        self.icon_name = name
        self.refresh_icon()


class Switch(QCheckBox):
    """Material switch with its label."""

    def __init__(self, text="", checked=False):
        super().__init__(text)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        fm = QFontMetrics(self.font())
        return QSize(52 + 12 + fm.horizontalAdvance(self.text()) + 6, 36)

    def minimumSizeHint(self):
        return self.sizeHint()

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, en = self.isChecked(), self.isEnabled()
        S, ON = theme.SURFACE, theme.ON_SURFACE
        cy = self.height() / 2
        track = QRectF(1, cy - 15, 50, 30)
        if on:
            fill = QColor(theme.PRIMARY if en else blend(S, ON, .12))
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(track, 15, 15)
            thumb = QColor(theme.ON_PRIMARY if en else S)
            p.setBrush(thumb)
            p.drawEllipse(QRectF(track.right() - 28, cy - 12, 24, 24))
        else:
            edge = QColor(theme.OUTLINE if en else blend(S, ON, .20))
            p.setPen(QPen(edge, 2))
            p.setBrush(QColor(theme.SURFACE_HIGHEST if en else S))
            p.drawRoundedRect(track.adjusted(1, 1, -1, -1), 14, 14)
            p.setPen(Qt.NoPen)
            p.setBrush(edge)
            p.drawEllipse(QRectF(track.left() + 8, cy - 8, 16, 16))
        p.setPen(QColor(ON if en else blend(S, ON, .38)))
        p.drawText(QRectF(64, 0, self.width() - 64, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                   self.text())
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.OUTLINE), 1, Qt.DotLine))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 8, 8)


class Stepper(QWidget):
    """"label  [ - value + ]" pill. `fmt` formats the number, e.g. '.{}' or '{}'."""
    valueChanged = Signal(int)

    def __init__(self, label="", value=1, lo=1, hi=12, fmt="{}"):
        super().__init__()
        self.lo, self.hi, self.fmt, self._v = lo, hi, fmt, value
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.label = QLabel(label)
        if label:
            lay.addWidget(self.label)
        self.pill = QFrame()
        self.pill.setObjectName("pill")
        pl = QHBoxLayout(self.pill)
        pl.setContentsMargins(3, 0, 3, 0)
        pl.setSpacing(0)
        self.minus = IconButton("minus", lambda: self.bump(-1), compact=True, size=18)
        self.plus = IconButton("plus", lambda: self.bump(1), compact=True, size=18)
        self.val = QLabel()
        self.val.setAlignment(Qt.AlignCenter)
        self.val.setMinimumWidth(40)
        self.val.setStyleSheet("font-weight: 600;")
        for w in (self.minus, self.val, self.plus):
            pl.addWidget(w)
        self.pill.setFixedHeight(40)
        lay.addWidget(self.pill)
        self.refresh()

    def value(self) -> int:
        return self._v

    def setValue(self, v: int, emit=False):
        v = max(self.lo, min(self.hi, int(v)))
        if v != self._v:
            self._v = v
            if emit:
                self.valueChanged.emit(v)
        self.refresh()

    def bump(self, d: int):
        old = self._v
        self.setValue(self._v + d)
        if self._v != old:
            self.valueChanged.emit(self._v)

    def refresh(self):
        self.val.setText(self.fmt.format(self._v))
        self.minus.setEnabled(self._v > self.lo and self.isEnabled())
        self.plus.setEnabled(self._v < self.hi and self.isEnabled())

    def changeEvent(self, e):
        super().changeEvent(e)
        self.refresh()


def card(layout=None, name="card", margins=(20, 14, 20, 14), spacing=6) -> QFrame:
    """A rounded surface; returns the frame, its layout is `frame.lay`."""
    f = QFrame()
    f.setObjectName(name)
    f.lay = layout or QVBoxLayout()
    f.lay.setContentsMargins(*margins)
    f.lay.setSpacing(spacing)
    f.setLayout(f.lay)
    return f


def muted(text="") -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(True)
    return lab


def hline() -> QFrame:
    f = QFrame()
    f.setObjectName("divider")
    f.setFixedHeight(1)
    return f


def set_titlebar(win: QWidget, dark: bool) -> None:
    """Dark title bar on Windows 10/11 (best effort, ignored elsewhere)."""
    try:
        import ctypes
        hwnd = int(win.winId())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val),
                                                          ctypes.sizeof(val)) == 0:
                break
    except Exception:  # noqa: BLE001
        pass


class LogBox(QTextEdit):
    """Read-only coloured log. Entries are remembered so a theme switch can re-colour them."""
    _COLORS = {"head": "PRIMARY", "ok": "GOOD", "problem": "ERROR", "skipped": "ON_SURFACE",
               "detail": "ON_SURFACE_VAR", "note": "ON_SURFACE_VAR"}

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.entries: list = []

    def _fmt(self, tag: str) -> QTextCharFormat:
        f = QTextCharFormat()
        f.setForeground(QColor(getattr(theme, self._COLORS.get(tag, "ON_SURFACE"))))
        if tag == "head":
            f.setFontWeight(QFont.Bold)
        if tag == "note":
            f.setFontItalic(True)
        return f

    def add(self, text: str, tag: str = "ok") -> None:
        self.entries.append((text, tag))
        self._insert(text, tag)
        self.moveCursor(QTextCursor.End)

    def _insert(self, text: str, tag: str) -> None:
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.End)
        if tag == "head" and self.document().characterCount() > 1:
            cur.insertBlock()
        cur.insertText(text, self._fmt(tag))
        cur.insertBlock()

    def wipe(self) -> None:
        self.entries.clear()
        self.clear()

    def on_theme(self) -> None:
        self.clear()
        for text, tag in self.entries:
            self._insert(text, tag)
        self.moveCursor(QTextCursor.End)


class ElidedLabel(QLabel):
    """Single-line label that shortens its text with an ellipsis instead of widening the window."""

    def __init__(self, text=""):
        super().__init__()
        self._full = text
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_full_text(self, text: str):
        self._full = text
        self.setToolTip("")
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        p.setFont(self.font())
        p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(self.font()).elidedText(self._full, Qt.ElideRight, self.width()))
