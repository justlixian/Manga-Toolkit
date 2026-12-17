"""icons.py - the stroke icons (24-unit grid) drawn with QPainter, plus a few image assets for QSS."""
from __future__ import annotations

import math
import os
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap

import theme

def _arc(cx, cy, r, a0, a1, n=24):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]


ICONS = {
    "folder": [[(3, 7), (9.5, 7), (11.5, 9.5), (21, 9.5), (21, 19), (3, 19), (3, 7)]],
    "files": [[(6, 3), (14, 3), (19, 8), (19, 21), (6, 21), (6, 3)], [(14, 3), (14, 8), (19, 8)]],
    "check": [[(5, 12.5), (10, 17.5), (19, 7)]],
    "close": [[(6, 6), (18, 18)], [(18, 6), (6, 18)]],
    "arrow_r": [[(5, 12), (19, 12)], [(13, 6), (19, 12), (13, 18)]],
    "trash": [[(4, 7), (20, 7)], [(9, 7), (9, 4), (15, 4), (15, 7)],
              [(6, 7), (7, 20), (17, 20), (18, 7)], [(10, 11), (10, 16)], [(14, 11), (14, 16)]],
    "edit": [[(4, 20), (5.2, 15), (16, 3.8), (20.2, 8), (9, 19.2), (4, 20)], [(14, 6), (18, 10)]],
    "menu": [[(4, 6), (20, 6)], [(4, 12), (20, 12)], [(4, 18), (20, 18)]],
    "chev_l": [[(15, 5), (8, 12), (15, 19)]],
    "chev_r": [[(9, 5), (16, 12), (9, 19)]],
    "plus": [[(12, 5), (12, 19)], [(5, 12), (19, 12)]],
    "minus": [[(5, 12), (19, 12)]],
    "flag": [[(6, 3), (6, 21)], [(6, 4), (18, 4), (15, 8.5), (18, 13), (6, 13)]],
    "undo": [[(8, 5), (4, 9), (8, 13)],
             [(4, 9), (14, 9)] + _arc(14, 13.5, 4.5, -90, 90)[1:] + [(8, 18)]],
    "refresh": [_arc(12, 12, 7.5, -30, 255, 32), [(19, 4), (19, 8.5), (14.5, 8.5)]],
    "help": [_arc(12, 12, 9, 0, 360, 48), _arc(12, 9.7, 2.9, 180, 400, 24) + [(12, 13.3), (12, 14.6)],
             [(12, 17.6), (12, 17.7)]],
    "circle": [_arc(12, 12, 8, 0, 360, 48)],
    "check_circle": [_arc(12, 12, 9, 0, 360, 48), [(8, 12.5), (11, 15.5), (16, 9)]],
    "alert": [[(12, 4), (21, 20), (3, 20), (12, 4)], [(12, 10), (12, 14)], [(12, 17), (12, 17.2)]],
    "image": [[(4, 5), (20, 5), (20, 19), (4, 19), (4, 5)], [(4, 16), (9, 11), (13, 15), (15, 13), (20, 18)]],
    "chev_d": [[(6, 9), (12, 15), (18, 9)]],
}


def _dpr() -> float:
    scr = QGuiApplication.primaryScreen()
    return scr.devicePixelRatio() if scr else 1.0


def draw_icon(p: QPainter, name: str, rect: QRectF, color: str, width: float = 2.0) -> None:
    """Paint icon `name` into `rect` (any size) on an existing painter."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(rect.width() / 24.0, rect.height() / 24.0)
    pen = QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    for stroke in ICONS[name]:
        path = QPainterPath(QPointF(*stroke[0]))
        for pt in stroke[1:]:
            path.lineTo(QPointF(*pt))
        p.drawPath(path)
    p.restore()


@lru_cache(maxsize=512)
def pixmap(name: str, size: int, color: str, dpr: float = 0.0) -> QPixmap:
    dpr = dpr or _dpr()
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    draw_icon(p, name, QRectF(0, 0, size, size), color)
    p.end()
    return pm


def icon(name: str, color: str, disabled: str, size: int = 20) -> QIcon:
    ic = QIcon()
    ic.addPixmap(pixmap(name, size, color), QIcon.Normal)
    ic.addPixmap(pixmap(name, size, disabled), QIcon.Disabled)
    return ic


def ensure_assets() -> None:
    """Small PNGs the stylesheet refers to (drop-down arrow, tree check boxes), per theme."""
    for name, t in theme.THEMES.items():
        d = theme.assets_dir(name)
        os.makedirs(d, exist_ok=True)
        pm = pixmap("chev_d", 16, t["ON_SURFACE_VAR"], 2.0)
        pm.save(os.path.join(d, "chevron.png"))
        for state in ("on", "off"):
            n = 36
            img = QPixmap(n, n)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            box = QRectF(4, 4, n - 8, n - 8)
            if state == "on":
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(t["PRIMARY"]))
                p.drawRoundedRect(box, 6, 6)
                draw_icon(p, "check", QRectF(7, 7, n - 14, n - 14), t["ON_PRIMARY"], 2.4)
            else:
                p.setPen(QPen(QColor(t["OUTLINE"]), 3))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(box.adjusted(1, 1, -1, -1), 6, 6)
            p.end()
            img.save(os.path.join(d, f"check-{state}.png"))
