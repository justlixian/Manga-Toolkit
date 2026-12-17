"""grid.py - the virtualised, drag-to-reorder page grid (painted with QPainter)."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractScrollArea, QFrame

import theme
from editor.imaging import make_thumb
from editor.model import FLAG_ORDER, fmt_size
from theme import blend
from ui.icons import draw_icon


def elide_name(fm: QFontMetrics, name: str, maxw: int) -> str:
    """Shorten a filename but keep its extension visible."""
    if fm.horizontalAdvance(name) <= maxw:
        return name
    dot = name.rfind(".")
    stem, ext = (name[:dot], name[dot:]) if dot > 0 else (name, "")
    lo, hi = 0, len(stem)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fm.horizontalAdvance(stem[:mid] + "…" + ext) <= maxw:
            lo = mid
        else:
            hi = mid - 1
    return stem[:lo] + "…" + ext


class PageGrid(QAbstractScrollArea):
    def __init__(self, ed):
        super().__init__()
        self.ed = ed
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        self.verticalScrollBar().setSingleStep(30)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport().update())

        self.cols = 8
        self.pad, self.gap = 8, 10
        self.cw = self.ch = self.tw = self.th = 0
        self.inset = 8
        self.rowh, self.total_h = 1, 0
        self.show_meta = self.show_edit = True
        self.cache: OrderedDict = OrderedDict()
        self.cache_bytes = 0
        self.pending: set = set()
        self.failed: set = set()
        self.wanted: set = set()
        self.uid_page: dict = {}
        self.hover_uid = None
        self.press = None
        self.dragging = False
        self.drag_pages: list = []
        self.drag_uids: set = set()
        self.drop_index = None
        self._last = (0.0, 0.0)
        self._ghost: QPixmap | None = None
        self.scroll_timer = QTimer(self)
        self.scroll_timer.timeout.connect(self._autoscroll)

        self.f_body, self.f_small, self.f_tiny = QFont(self.font()), QFont(self.font()), QFont(self.font())
        self.f_body.setPixelSize(14)
        self.f_small.setPixelSize(12)
        self.f_tiny.setPixelSize(11)
        self.f_tiny.setBold(True)

    @property
    def dpr(self) -> float:
        return self.devicePixelRatioF()

    # ---- layout ---------------------------------------------------------
    def _calc(self):
        W = max(self.viewport().width(), 300)
        self.cols = max(1, self.ed.grid_columns)
        self.cw = max(60, int((W - 2 * self.pad - (self.cols - 1) * self.gap) / self.cols))
        self.inset = 8 if self.cw >= 110 else 5
        self.tw = self.cw - 2 * self.inset
        self.th = int(self.tw * 1.42)
        self.show_meta = self.cw >= 150
        self.show_edit = self.tw >= 130
        text_h = 38 if self.show_meta else 22
        self.ch = self.inset + self.th + 6 + text_h
        self.rowh = self.ch + self.gap
        n = len(self.ed.pages)
        rows = (n + self.cols - 1) // self.cols
        self.total_h = self.pad * 2 + max(0, rows * self.rowh - self.gap) + 12
        vsb, H = self.verticalScrollBar(), self.viewport().height()
        vsb.setRange(0, max(0, self.total_h - H))
        vsb.setPageStep(H)

    def pos(self, idx):
        return (self.pad + (idx % self.cols) * (self.cw + self.gap),
                self.pad + (idx // self.cols) * self.rowh)

    def relayout(self):
        self.uid_page = {p.uid: p for p in self.ed.pages}
        self._calc()
        self.viewport().update()

    def refresh_visible(self):
        self.viewport().update()

    refresh_card_uid = lambda self, _uid=None: self.viewport().update()  # noqa: E731

    def reset_cache(self):
        self.cache.clear()
        self.cache_bytes = 0
        self.failed.clear()
        self.pending.clear()
        self.viewport().update()

    def on_theme(self):
        self.viewport().update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._calc()

    def scroll_to_idx(self, idx):
        if self.rowh <= 1:
            return
        _x, y = self.pos(idx)
        vsb = self.verticalScrollBar()
        y0 = vsb.value()
        if y < y0 or y + self.ch > y0 + self.viewport().height():
            vsb.setValue(max(0, y - self.pad))

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.ed.set_columns(self.ed.grid_columns + (-1 if e.angleDelta().y() > 0 else 1))
            e.accept()
        else:
            super().wheelEvent(e)

    # ---- thumbnails -----------------------------------------------------
    def _thumb_key(self, page):
        return (page.uid, page.mtime, self.tw, self.th)

    def _thumb(self, page):
        key = self._thumb_key(page)
        pm = self.cache.get(key)
        if pm is not None:
            self.cache.move_to_end(key)
            return pm
        if key not in self.failed and key not in self.pending:
            self.pending.add(key)
            try:
                self.ed.executor.submit(self._thumb_job, key, page.path, self.ed.gen, self.dpr)
            except RuntimeError:
                pass
        return None

    def _thumb_job(self, key, path, gen, dpr):
        if gen != self.ed.gen or key not in self.wanted:
            self.ed.results.put(("thumb_skip", key))
            return
        try:
            img = make_thumb(path, key[2], key[3], dpr)
        except Exception:  # noqa: BLE001
            img = None
        self.ed.results.put(("thumb", key, img))

    def on_thumb(self, kind, key, img=None):
        self.pending.discard(key)
        if kind == "thumb_skip":
            if key in self.wanted:
                self.viewport().update()
            return
        if img is None:
            self.failed.add(key)
        else:
            self.cache[key] = QPixmap.fromImage(img)
            self.cache_bytes += img.width() * img.height() * 4
            while self.cache_bytes > 160 * 1024 * 1024 and len(self.cache) > 1:
                _k, old = self.cache.popitem(last=False)
                self.cache_bytes -= old.width() * old.height() * 4
        if key in self.wanted:
            self.viewport().update()

    # ---- painting -------------------------------------------------------
    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        pages = self.ed.pages
        if not pages or self.cw <= 0:
            return
        H, y0 = self.viewport().height(), self.verticalScrollBar().value()
        r0 = max(0, int((y0 - self.pad) // self.rowh) - 1)
        r1 = int((y0 + H - self.pad) // self.rowh) + 1
        lo, hi = r0 * self.cols, min(len(pages), (r1 + 1) * self.cols)
        self.wanted = {(pages[i].uid, pages[i].mtime, self.tw, self.th) for i in range(lo, hi)}
        p.translate(0, -y0)
        for i in range(lo, hi):
            self._paint_card(p, pages[i], i)
        p.translate(0, y0)
        if self.dragging:
            self._paint_drag(p, y0)

    def _rr(self, p, rect, radius, fill, outline=None, width=0):
        p.setPen(QPen(QColor(outline), width) if outline else Qt.NoPen)
        p.setBrush(QColor(fill) if fill else Qt.NoBrush)
        p.drawRoundedRect(rect, radius, radius)

    def _paint_card(self, p, page, idx):
        x, y = self.pos(idx)
        uid = page.uid
        selmode = self.ed.sel_count > 0
        hover = self.hover_uid == uid and not self.dragging
        dragged = uid in self.drag_uids
        outline, ow = None, 0
        if page.selected:
            fill, outline, ow = theme.SECONDARY_CONT, theme.PRIMARY, 2
        elif dragged:
            fill = theme.SURFACE_LOW
        elif hover:
            fill = blend(theme.SURFACE_HIGH, theme.ON_SURFACE, .07)
        else:
            fill = theme.SURFACE_HIGH
        half = ow / 2
        self._rr(p, QRectF(x + half, y + half, self.cw - ow, self.ch - ow), 16, fill, outline, ow)
        if dragged:
            return
        tx, ty = x + self.inset, y + self.inset
        trect = QRectF(tx, ty, self.tw, self.th)
        path = QPainterPath()
        path.addRoundedRect(trect, 10, 10)
        p.save()
        p.setClipPath(path)
        p.fillRect(trect, QColor(theme.SURFACE_HIGHEST))
        pm = self._thumb(page)
        if pm is not None:
            dr = pm.devicePixelRatio() or 1.0
            w, h = pm.width() / dr, pm.height() / dr
            p.drawPixmap(QRectF(tx + (self.tw - w) / 2, ty + (self.th - h) / 2, w, h).toRect(), pm)
        elif self._thumb_key(page) in self.failed:
            p.setPen(QColor(theme.ON_SURFACE_VAR))
            p.setFont(self.f_small)
            p.drawText(trect, Qt.AlignCenter, "Can't preview")
        p.restore()

        m = 6
        if hover or selmode or page.selected:
            self._paint_badge(p, QRectF(tx + m, ty + m, 24, 24), page.selected)
        if hover:
            bs = 30
            self._paint_scrim_btn(p, QRectF(tx + self.tw - m - bs, ty + m, bs, bs), "trash")
            if self.show_edit:
                self._paint_scrim_btn(p, QRectF(tx + self.tw - 2 * m - 2 * bs, ty + m, bs, bs), "edit")

        fx, fh, fy = tx + m, 20, ty + self.th - m - 20
        p.setFont(self.f_tiny)
        fm = QFontMetrics(self.f_tiny)
        flag_style = theme.flag_style()
        for fl in sorted(page.flags, key=FLAG_ORDER.index)[: (2 if self.tw < 150 else 3)]:
            bgc, fgc = flag_style[fl]
            pw = fm.horizontalAdvance(fl) + 14
            if fx + pw > tx + self.tw - m:
                break
            col = QColor(bgc)
            col.setAlphaF(.96)
            self._rr(p, QRectF(fx, fy, pw, fh), fh / 2, col)
            p.setPen(QColor(fgc))
            p.drawText(QRectF(fx, fy, pw, fh), Qt.AlignCenter, fl)
            fx += pw + 4

        p.setFont(self.f_body)
        p.setPen(QColor(theme.ON_SURFACE))
        name = elide_name(QFontMetrics(self.f_body), page.name, self.cw - 2 * self.inset)
        p.drawText(QRectF(tx, ty + self.th + 4, self.cw - 2 * self.inset, 20),
                   Qt.AlignLeft | Qt.AlignVCenter, name)
        if self.show_meta:
            meta = f"{page.w}×{page.h} · {fmt_size(page.size)}" if page.w else fmt_size(page.size)
            p.setFont(self.f_small)
            p.setPen(QColor(theme.ON_SURFACE_VAR))
            p.drawText(QRectF(tx, ty + self.th + 24, self.cw - 2 * self.inset, 16),
                       Qt.AlignLeft | Qt.AlignVCenter, meta)

    def _paint_badge(self, p, rect, selected):
        if selected:
            self._rr(p, rect, 12, theme.PRIMARY)
            draw_icon(p, "check", rect.adjusted(5, 5, -5, -5), theme.ON_PRIMARY, 2.6)
        else:
            self._rr(p, rect.adjusted(1, 1, -1, -1), 11, QColor(0, 0, 0, 110), "#FFFFFF", 2)

    def _paint_scrim_btn(self, p, rect, icon):
        self._rr(p, rect, rect.width() / 2, QColor(0, 0, 0, 150))
        draw_icon(p, icon, rect.adjusted(7, 7, -7, -7), "#FFFFFF", 2.0)

    def _paint_drag(self, p, y0):
        cx, cy = self._last[0], self._last[1]
        # drop indicator
        n = len(self.ed.pages)
        k = self.drop_index if self.drop_index is not None else 0
        if k < n:
            x, y = self.pos(k)
            bx = x - self.gap // 2
        else:
            x, y = self.pos(n - 1)
            bx = x + self.cw + self.gap // 2
        self._rr(p, QRectF(bx - 2, y - y0, 4, self.ch), 2, theme.PRIMARY)
        # ghost under the pointer
        p.save()
        p.setOpacity(.85)
        gr = QRectF(cx - self.tw / 2, cy - y0 - self.th / 2, self.tw, self.th)
        path = QPainterPath()
        path.addRoundedRect(gr, 10, 10)
        p.setClipPath(path)
        p.fillRect(gr, QColor(theme.SURFACE_HIGHEST))
        if self._ghost is not None:
            dr = self._ghost.devicePixelRatio() or 1.0
            w, h = self._ghost.width() / dr, self._ghost.height() / dr
            p.drawPixmap(QRectF(gr.x() + (self.tw - w) / 2, gr.y() + (self.th - h) / 2, w, h).toRect(),
                         self._ghost)
        p.restore()
        if len(self.drag_pages) > 1:
            b = QRectF(gr.right() - 20, gr.top() - 8, 28, 28)
            self._rr(p, b, 14, theme.PRIMARY)
            p.setPen(QColor(theme.ON_PRIMARY))
            p.setFont(self.f_body)
            p.drawText(b, Qt.AlignCenter, str(len(self.drag_pages)))

    # ---- hit testing & mouse -------------------------------------------
    def hit(self, cx, cy):
        pages = self.ed.pages
        if self.rowh <= 1:
            return None, None
        col = int((cx - self.pad) // (self.cw + self.gap))
        row = int((cy - self.pad) // self.rowh)
        if col < 0 or col >= self.cols or row < 0:
            return None, None
        idx = row * self.cols + col
        if idx >= len(pages):
            return None, None
        x, y = self.pos(idx)
        if not (x <= cx <= x + self.cw and y <= cy <= y + self.ch):
            return None, None
        rx, ry = cx - (x + self.inset), cy - (y + self.inset)
        if 0 <= rx <= self.tw and 0 <= ry <= self.th:
            m, b = 6, 30
            if m <= rx <= m + 24 and m <= ry <= m + 24:
                return idx, "check"
            if m <= ry <= m + b:
                if self.tw - m - b <= rx <= self.tw - m:
                    return idx, "delete"
                if self.show_edit and self.tw - 2 * m - 2 * b <= rx <= self.tw - 2 * m - b:
                    return idx, "edit"
            return idx, "thumb"
        return idx, "card"

    def _content(self, e):
        pt = e.position()
        return pt.x(), pt.y() + self.verticalScrollBar().value()

    def mouseMoveEvent(self, e):
        x, y = self._content(e)
        if self.press:
            self._on_drag(e, x, y)
            return
        idx, _zone = self.hit(x, y)
        uid = self.ed.pages[idx].uid if idx is not None else None
        if uid != self.hover_uid:
            self.hover_uid = uid
            self.viewport().update()
        self.viewport().setCursor(Qt.PointingHandCursor if uid is not None else Qt.ArrowCursor)

    def leaveEvent(self, _e):
        if self.press or self.dragging:
            return
        if self.hover_uid is not None:
            self.hover_uid = None
            self.viewport().update()

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        self.setFocus()
        x, y = self._content(e)
        idx, zone = self.hit(x, y)
        self.press = None if idx is None else dict(idx=idx, zone=zone, x=e.position().x(),
                                                    y=e.position().y(), mods=e.modifiers())

    def _on_drag(self, e, cx, cy):
        p = self.press
        if not self.dragging:
            if p["zone"] in ("check", "delete", "edit"):
                return
            if abs(e.position().x() - p["x"]) + abs(e.position().y() - p["y"]) < 8:
                return
            self._begin_drag(p["idx"])
        self._last = (cx, cy)
        self._update_drag()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        p, self.press = self.press, None
        if self.dragging:
            self._end_drag()
            return
        if not p:
            return
        x, y = self._content(e)
        idx, zone = self.hit(x, y)
        if idx != p["idx"] or zone != p["zone"]:
            return
        pages, ed, mods = self.ed.pages, self.ed, p["mods"]
        if zone == "check":
            ed.toggle_select(idx)
        elif zone == "delete":
            ed.delete_pages([pages[idx]])
        elif zone == "edit":
            ed.edit_page(pages[idx])
        elif mods & Qt.ControlModifier:
            ed.toggle_select(idx)
        elif mods & Qt.ShiftModifier:
            ed.select_range(idx)
        elif ed.sel_count > 0:
            ed.toggle_select(idx)
        else:
            ed.open_preview(idx)

    # ---- drag to reorder ------------------------------------------------
    def _begin_drag(self, idx):
        pages = self.ed.pages
        page = pages[idx]
        if page.selected and self.ed.sel_count > 1:
            self.drag_pages = [p for p in pages if p.selected]
        else:
            self.drag_pages = [page]
        self.drag_uids = {p.uid for p in self.drag_pages}
        self.dragging = True
        self.hover_uid = None
        self._ghost = self.cache.get(self._thumb_key(page))
        self.viewport().setCursor(Qt.ClosedHandCursor)
        self.scroll_timer.start(40)

    def _update_drag(self):
        cx, cy = self._last
        self.drop_index = self._drop_index(cx, cy)
        self.viewport().update()

    def _drop_index(self, cx, cy):
        n = len(self.ed.pages)
        row = int((cy - self.pad) // self.rowh)
        row = max(0, min(row, (n - 1) // self.cols))
        if cx < self.pad + self.cw / 2:
            c = 0
        else:
            c = min(self.cols, int((cx - self.pad - self.cw / 2) // (self.cw + self.gap)) + 1)
        return min(row * self.cols + c, n)

    def _autoscroll(self):
        if not self.dragging:
            self.scroll_timer.stop()
            return
        vsb = self.verticalScrollBar()
        ey = self._last[1] - vsb.value()
        H = self.viewport().height()
        if ey < 40:
            vsb.setValue(vsb.value() - 30)
        elif ey > H - 40:
            vsb.setValue(vsb.value() + 30)
        else:
            return
        self._last = (self._last[0], self._last[1] + (-30 if ey < 40 else 30))
        self._update_drag()

    def _end_drag(self):
        self.scroll_timer.stop()
        k, moving = self.drop_index, self.drag_pages
        self.dragging = False
        self.viewport().setCursor(Qt.ArrowCursor)
        self.drag_pages, self.drag_uids = [], set()
        self.drop_index = None
        self._ghost = None
        if k is not None:
            self.ed.move_pages(moving, k)
        self.viewport().update()
