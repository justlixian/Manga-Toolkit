"""panels.py - chapter list, empty/loading states, full-size preview, shortcut sheet, snackbar."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget)

import theme
from editor.imaging import make_preview
from editor.model import FLAG_ORDER, fmt_size
from theme import blend
from ui.icons import draw_icon
from ui.widgets import Button, IconButton


# --------------------------------------------------------------------------
#  Chapter queue (sidebar list)
# --------------------------------------------------------------------------

class ChapterList(QAbstractScrollArea):
    ROW_H = 56

    def __init__(self, ed):
        super().__init__()
        self.ed = ed
        self.items: list = []      # dicts: name, sub, status
        self.current = -1
        self.hover = -1
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        self.verticalScrollBar().setSingleStep(28)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport().update())
        self.f_body, self.f_small = QFont(self.font()), QFont(self.font())
        self.f_body.setPixelSize(14)
        self.f_small.setPixelSize(12)

    def _range(self):
        vsb, H = self.verticalScrollBar(), self.viewport().height()
        vsb.setRange(0, max(0, len(self.items) * self.ROW_H - H))
        vsb.setPageStep(H)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._range()

    def set_items(self, items):
        self.items = items
        self.current = -1
        self._range()
        self.verticalScrollBar().setValue(0)
        self.viewport().update()

    def set_current(self, i):
        self.current = i
        self.scroll_to(i)
        self.viewport().update()

    def set_status(self, i, st):
        if 0 <= i < len(self.items):
            self.items[i]["status"] = st
            self.viewport().update()

    def scroll_to(self, i):
        if not (0 <= i < len(self.items)):
            return
        y, vsb = i * self.ROW_H, self.verticalScrollBar()
        if y < vsb.value() or y + self.ROW_H > vsb.value() + self.viewport().height():
            vsb.setValue(max(0, y - self.ROW_H))

    def on_theme(self):
        self.viewport().update()

    def _row_at(self, e):
        i = int((e.position().y() + self.verticalScrollBar().value()) // self.ROW_H)
        return i if 0 <= i < len(self.items) else -1

    def mouseMoveEvent(self, e):
        i = self._row_at(e)
        if i != self.hover:
            self.hover = i
            self.viewport().update()
        self.viewport().setCursor(Qt.PointingHandCursor if i >= 0 else Qt.ArrowCursor)

    def leaveEvent(self, _e):
        self.hover = -1
        self.viewport().update()

    def mouseReleaseEvent(self, e):
        i = self._row_at(e)
        if e.button() == Qt.LeftButton and i >= 0:
            self.ed.goto(i)

    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        W, H, y0 = self.viewport().width(), self.viewport().height(), self.verticalScrollBar().value()
        first = max(0, y0 // self.ROW_H)
        last = min(len(self.items), (y0 + H) // self.ROW_H + 1)
        for i in range(first, last):
            it = self.items[i]
            y = i * self.ROW_H - y0
            ph = self.ROW_H - 6
            cur = i == self.current
            if cur or i == self.hover:
                col = theme.SECONDARY_CONT if cur else blend(theme.SURFACE_C, theme.ON_SURFACE, .08)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(col))
                p.drawRoundedRect(QRectF(4, y + 3, W - 8, ph), ph / 2, ph / 2)
            st = it["status"]
            if cur:
                icon, col = "edit", theme.ON_SECONDARY_CONT
            elif st == "saved":
                icon, col = "check_circle", theme.GOOD
            elif st == "skipped":
                icon, col = "close", theme.OUTLINE
            elif st == "error":
                icon, col = "alert", theme.ERROR
            else:
                icon, col = "circle", theme.OUTLINE
            cy = y + self.ROW_H / 2
            draw_icon(p, icon, QRectF(4 + 12, cy - 10, 20, 20), col)
            tx = 4 + 44
            maxw = W - tx - 12
            fg = theme.ON_SECONDARY_CONT if cur else theme.ON_SURFACE
            fb, fs = QFontMetrics(self.f_body), QFontMetrics(self.f_small)
            p.setPen(QColor(fg))
            p.setFont(self.f_body)
            if it["sub"]:
                p.drawText(QRectF(tx, cy - 20, maxw, 20), Qt.AlignVCenter,
                           fb.elidedText(it["name"], Qt.ElideRight, maxw))
                p.setPen(QColor(theme.ON_SURFACE_VAR))
                p.setFont(self.f_small)
                p.drawText(QRectF(tx, cy + 0, maxw, 18), Qt.AlignVCenter,
                           fs.elidedText(it["sub"], Qt.ElideRight, maxw))
            else:
                p.drawText(QRectF(tx, cy - 10, maxw, 20), Qt.AlignVCenter,
                           fb.elidedText(it["name"], Qt.ElideRight, maxw))


# --------------------------------------------------------------------------
#  Empty / loading / done states
# --------------------------------------------------------------------------

class IconCircle(QWidget):
    def __init__(self, size=96):
        super().__init__()
        self.setFixedSize(size, size)
        self.name = "folder"

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.PRIMARY_CONT))
        p.drawEllipse(self.rect())
        c = self.width() / 2
        draw_icon(p, self.name, QRectF(c - 20, c - 20, 40, 40), theme.ON_PRIMARY_CONT, 1.8)


class StatePanel(QWidget):
    def __init__(self, ed):
        super().__init__()
        self.ed = ed
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(0)
        self.icon = IconCircle()
        self.head = QLabel()
        self.head.setObjectName("headline")
        self.head.setAlignment(Qt.AlignCenter)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setAlignment(Qt.AlignCenter)
        self.text.setFixedWidth(480)
        self.prog = QProgressBar()
        self.prog.setRange(0, 0)
        self.prog.setTextVisible(False)
        self.prog.setFixedWidth(260)
        self.btns = QHBoxLayout()
        self.btns.setSpacing(10)
        lay.addWidget(self.icon, 0, Qt.AlignHCenter)
        lay.addSpacing(18)
        lay.addWidget(self.head)
        lay.addSpacing(6)
        lay.addWidget(self.text, 0, Qt.AlignHCenter)
        lay.addSpacing(22)
        lay.addWidget(self.prog, 0, Qt.AlignHCenter)
        lay.addSpacing(24)
        lay.addLayout(self.btns)

    def show_state(self, kind, **kw):
        while self.btns.count():
            w = self.btns.takeAt(0).widget()
            if w:
                w.deleteLater()
        ed = self.ed
        icon, head, text, buttons = "folder", "", "", []
        if kind == "welcome":
            head = "Open a CBZ to start"
            text = "Choose a folder to load every CBZ inside it, or pick individual CBZ / ZIP files."
            buttons = [("Open folder", "folder", "filled", ed.open_folder),
                       ("Open files", "files", "tonal", ed.open_files)]
        elif kind == "loading":
            icon, head, text = "files", "Opening chapter", kw.get("name", "")
        elif kind == "done":
            icon, head = "check_circle", "All chapters processed"
            text = kw.get("text", "")
            buttons = [("Open folder", "folder", "filled", ed.open_folder),
                       ("Open files", "files", "tonal", ed.open_files)]
        elif kind == "nested":
            head = "Pages are inside subfolders"
            text = "Images were only found in subfolders. Move them to the archive root to edit them (Ctrl+A)."
            buttons = [("Fix folder structure", "check", "filled", ed.flatten_cbz_structure),
                       ("Close", "close", "outlined", ed.close_and_next)]
        elif kind == "noimages":
            icon, head = "image", "No recognized images"
            text = kw.get("text", "")
            buttons = [("Close", "close", "tonal", ed.close_and_next)]
        self.icon.name = icon
        self.icon.update()
        self.head.setText(head)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        self.prog.setVisible(kind == "loading")
        self.btns.addStretch()
        for t, icn, k, cmd in buttons:
            self.btns.addWidget(Button(t, k, icn, cmd))
        self.btns.addStretch()


# --------------------------------------------------------------------------
#  Full-size page preview (covers the editor screen)
# --------------------------------------------------------------------------

class Preview(QWidget):
    SCRIM = "#0B0B0B"

    def __init__(self, ed):
        super().__init__(ed)
        self.ed = ed
        self.idx = 0
        self.cache: OrderedDict = OrderedDict()
        self.pending: set = set()
        self._box = QRectF()
        self.hide()
        self.t_title = QLabel(self)
        self.t_title.setStyleSheet("color: #EDEDED; font-size: 16px; font-weight: 600;")
        self.t_sub = QLabel(self)
        self.t_sub.setStyleSheet("color: #C4C4C4; font-size: 12px;")
        self.b_close = IconButton("close", self.hide_preview, kind="tonal", tooltip="Close (Esc)")
        self.b_prev = IconButton("chev_l", lambda: self.nav(-1), kind="tonal", tooltip="Previous page (←)", size=26)
        self.b_next = IconButton("chev_r", lambda: self.nav(1), kind="tonal", tooltip="Next page (→)", size=26)
        self.b_edit = Button("Edit", "tonal", "edit", self.edit_current)
        self.b_del = Button("Delete", "danger", "trash", self.delete_current)
        for w in (self.b_close, self.b_prev, self.b_next, self.b_edit, self.b_del):
            w.setParent(self)
        self.f_body = QFont(self.font())
        self.f_body.setPixelSize(14)

    @property
    def visible(self) -> bool:
        return self.isVisible()

    def _layout(self):
        W, H = self.width(), self.height()
        self.b_close.move(12, 12)
        self.t_title.setGeometry(68, 12, W - 140, 24)
        self.t_sub.setGeometry(68, 38, W - 140, 18)
        self.b_prev.move(24, H // 2 - 20)
        self.b_next.move(W - 24 - 40, H // 2 - 20)
        self.b_edit.adjustSize()
        self.b_del.adjustSize()
        self.b_edit.move(W // 2 - 6 - self.b_edit.width(), H - 20 - 38)
        self.b_del.move(W // 2 + 6, H - 20 - 38)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout()
        if self.isVisible():
            self._render()

    def show_idx(self, idx):
        self.idx = idx
        if not self.isVisible():
            self.setGeometry(self.parentWidget().rect())
            self._layout()
            self.show()
            self.raise_()
        self.parentWidget().setFocus()
        self._render()

    def hide_preview(self):
        if self.isVisible():
            self.hide()
            self.parentWidget().setFocus()

    def nav(self, d):
        n = len(self.ed.pages)
        if not n:
            return
        new = max(0, min(n - 1, self.idx + d))
        if new != self.idx:
            self.idx = new
            self._render()

    def after_change(self, old_idx):
        if not self.ed.pages:
            self.hide_preview()
            return
        self.idx = max(0, min(old_idx, len(self.ed.pages) - 1))
        self._render()

    def edit_current(self):
        if self.ed.pages:
            self.ed.edit_page(self.ed.pages[self.idx])

    def delete_current(self):
        if self.ed.pages:
            old = self.idx
            self.ed.delete_pages([self.ed.pages[self.idx]])
            self.after_change(old)

    def mousePressEvent(self, e):
        if not self._box.contains(e.position()):
            self.hide_preview()

    def wheelEvent(self, e):
        self.nav(1 if e.angleDelta().y() < 0 else -1)

    def _area(self):
        W, H = self.width(), self.height()
        return max(120, W - 208), max(120, H - 72 - 84)

    def _request(self, page, aw, ah):
        dpr = self.devicePixelRatioF()
        key = (page.uid, page.mtime, aw, ah)
        if key in self.cache or key in self.pending:
            return key
        self.pending.add(key)
        gen, path = self.ed.gen, page.path

        def job():
            if gen != self.ed.gen:
                self.ed.results.put(("preview", key, None))
                return
            try:
                img = make_preview(path, aw, ah, dpr)
            except Exception:  # noqa: BLE001
                img = None
            self.ed.results.put(("preview", key, img))

        try:
            self.ed.executor.submit(job)
        except RuntimeError:
            pass
        return key

    def on_result(self, key, img):
        self.pending.discard(key)
        if img is not None:
            self.cache[key] = QPixmap.fromImage(img)
            while len(self.cache) > 8:
                self.cache.popitem(last=False)
        if self.isVisible():
            self._render()

    def _render(self):
        pages = self.ed.pages
        if not pages:
            self.hide_preview()
            return
        self.idx = max(0, min(self.idx, len(pages) - 1))
        p = pages[self.idx]
        aw, ah = self._area()
        self.t_title.setText(p.name)
        bits = [f"{self.idx + 1} / {len(pages)}"]
        if p.w:
            bits.append(f"{p.w}×{p.h}")
        bits.append(fmt_size(p.size))
        bits += sorted(p.flags, key=FLAG_ORDER.index)
        self.t_sub.setText("  ·  ".join(bits))
        self.b_prev.setEnabled(self.idx > 0)
        self.b_next.setEnabled(self.idx < len(pages) - 1)
        self._key = self._request(p, aw, ah)
        for nb in (self.idx + 1, self.idx - 1):
            if 0 <= nb < len(pages):
                self._request(pages[nb], aw, ah)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(self.SCRIM))
        aw, ah = self._area()
        cx, cy = self.width() / 2, 72 + ah / 2
        pm = self.cache.get(getattr(self, "_key", None))
        self._box = QRectF()
        if pm is None:
            p.setPen(QColor("#C4C4C4"))
            p.setFont(self.f_body)
            p.drawText(QRectF(cx - 100, cy - 12, 200, 24), Qt.AlignCenter, "Loading…")
            return
        dr = pm.devicePixelRatio() or 1.0
        w, h = pm.width() / dr, pm.height() / dr
        r = QRectF(cx - w / 2, cy - h / 2, w, h)
        path = QPainterPath()
        path.addRoundedRect(r, 12, 12)
        p.setClipPath(path)
        p.drawPixmap(r.toRect(), pm)
        self._box = r


# --------------------------------------------------------------------------
#  Shortcut cheat-sheet (card anchored under the help button)
# --------------------------------------------------------------------------

class HelpMenu(QFrame):
    ROWS = [
        ("Ctrl+O", "Open folder"),
        ("Ctrl+Shift+O", "Open files"),
        ("Ctrl+S  /  V", "Save and next"),
        ("Ctrl+W", "Close and next"),
        ("←  →", "Previous / next chapter"),
        ("Ctrl+Z", "Undo"),
        ("Ctrl+A", "Select all (or fix folder structure)"),
        ("Delete", "Delete selected pages"),
        ("F", "Select suspect pages"),
        ("R", "Refresh thumbnails"),
        ("L", "Show / hide chapter list"),
        ("Ctrl+Scroll", "Change grid columns"),
        ("Esc", "Close preview / clear selection"),
        ("E", "Edit page (in preview)"),
    ]

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("helpcard")
        grid = QGridLayout(self)
        grid.setContentsMargins(18, 16, 18, 16)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        for i, (k, d) in enumerate(self.ROWS):
            chip = QLabel(k)
            chip.setObjectName("chip")
            grid.addWidget(chip, i, 0, Qt.AlignLeft)
            grid.addWidget(QLabel(d), i, 1)
        self.hide()

    @property
    def visible(self) -> bool:
        return self.isVisible()

    def toggle(self):
        self.hide_menu() if self.isVisible() else self.show_menu()

    def show_menu(self):
        self.adjustSize()
        par = self.parentWidget()
        self.move(par.width() - self.width() - 8, 64)
        self.show()
        self.raise_()
        QApplication.instance().installEventFilter(self)

    def hide_menu(self):
        if self.isVisible():
            self.hide()
            QApplication.instance().removeEventFilter(self)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.MouseButtonPress and self.isVisible():
            w = obj if isinstance(obj, QWidget) else None
            inside = False
            while w is not None:
                if w is self or w is getattr(self.parentWidget(), "btn_help", None):
                    inside = True
                    break
                w = w.parentWidget()
            if not inside:
                QTimer.singleShot(0, self.hide_menu)
        return False


# --------------------------------------------------------------------------
#  Snackbar (transient message with an optional action)
# --------------------------------------------------------------------------

class Snackbar(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("snack")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 8, 8, 8)
        lay.setSpacing(8)
        self.label = QLabel()
        self.action = QPushButton()
        self.action.setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.label)
        lay.addWidget(self.action)
        self._cb = None
        self.action.clicked.connect(self._clicked)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.hide()

    def _clicked(self):
        cb, self._cb = self._cb, None
        self.hide()
        if cb:
            cb()

    def show_msg(self, text, action=None, callback=None, error=False, duration=4000):
        self.setProperty("error", bool(error))
        self.style().unpolish(self)
        self.style().polish(self)
        self.label.setText(text)
        self.action.setText(action or "")
        self.action.setVisible(bool(action))
        self._cb = callback
        self.adjustSize()
        par = self.parentWidget()
        self.move((par.width() - self.width()) // 2, par.height() - self.height() - 28)
        self.show()
        self.raise_()
        self.timer.start(duration + (3000 if action else 0))
