"""imaging.py - image work that runs on worker threads (Pillow in, QImage out; no widgets here)."""
from __future__ import annotations

from PIL import Image, ImageStat
from PySide6.QtGui import QImage

try:
    RESAMPLE_HQ = Image.Resampling.LANCZOS
    RESAMPLE_BOX = Image.Resampling.BOX
except AttributeError:  # very old Pillow
    RESAMPLE_HQ = Image.LANCZOS
    RESAMPLE_BOX = Image.BOX


def to_rgb(im):
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        back = Image.new("RGBA", im.size, (255, 255, 255, 255))
        back.alpha_composite(im)
        return back.convert("RGB")
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def to_qimage(im, dpr: float = 1.0) -> QImage:
    """RGB PIL image -> QImage that owns its pixels (safe to hand to the GUI thread)."""
    qi = QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()
    qi.setDevicePixelRatio(dpr)
    return qi


def make_thumb(path, tw, th, dpr=1.0):
    """Thumbnail that fits tw x th logical pixels (rendered at device resolution)."""
    pw, ph = max(1, int(tw * dpr)), max(1, int(th * dpr))
    with Image.open(path) as im:
        try:
            im.draft("RGB", (pw * 2, ph * 2))
        except Exception:  # noqa: BLE001
            pass
        im = to_rgb(im)
        im.thumbnail((pw, ph))
    return to_qimage(im, dpr)


def make_preview(path, mw, mh, dpr=1.0):
    pw, ph = max(1, int(mw * dpr)), max(1, int(mh * dpr))
    with Image.open(path) as im:
        im = to_rgb(im)
        im.thumbnail((pw, ph), RESAMPLE_HQ)
    return to_qimage(im, dpr)


def analyze_image(path):
    """Returns (width, height, grayscale stddev on a 32x32 reduction, 64-bit dHash)."""
    with Image.open(path) as im:
        w, h = im.size
        try:
            im.draft("L", (160, 160))
        except Exception:  # noqa: BLE001
            pass
        g = im.convert("L")
    small = g.resize((32, 32), RESAMPLE_BOX)
    std = ImageStat.Stat(small).stddev[0]
    px = list(g.resize((9, 8), RESAMPLE_BOX).getdata())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
    return w, h, std, bits
