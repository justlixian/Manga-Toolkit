"""Monochrome Android-style palettes, live light/dark switching, and the Qt stylesheet.

Colour names (SURFACE, PRIMARY, ...) are module-level and always hold the *current* theme, so
custom-painted widgets just read `theme.PRIMARY` while painting. set_theme() also tells every
listener, which is how the app re-applies the stylesheet and repaints.
"""
from __future__ import annotations

import os
import tempfile

THEMES = {
    "light": {
        "SURFACE": "#FAFAFA", "SURFACE_LOW": "#F4F4F4", "SURFACE_C": "#EEEEEE",
        "SURFACE_HIGH": "#E8E8E8", "SURFACE_HIGHEST": "#E2E2E2",
        "ON_SURFACE": "#1B1B1B", "ON_SURFACE_VAR": "#474747",
        "OUTLINE": "#777777", "OUTLINE_VAR": "#C6C6C6",
        "PRIMARY": "#303030", "ON_PRIMARY": "#FFFFFF",
        "PRIMARY_CONT": "#D0D0D0", "ON_PRIMARY_CONT": "#111111",
        "SECONDARY_CONT": "#DADADA", "ON_SECONDARY_CONT": "#1E1E1E",
        "ERROR": "#B3261E", "ERROR_CONT": "#F9DEDC", "ON_ERROR_CONT": "#410E0B",
        "GOOD": "#2E6B2E", "WARN": "#8A6D00",
        "INV_SURFACE": "#303030", "INV_ON_SURFACE": "#F0F0F0", "INV_PRIMARY": "#D0D0D0",
    },
    "dark": {
        "SURFACE": "#121212", "SURFACE_LOW": "#181818", "SURFACE_C": "#1E1E1E",
        "SURFACE_HIGH": "#262626", "SURFACE_HIGHEST": "#303030",
        "ON_SURFACE": "#E3E3E3", "ON_SURFACE_VAR": "#C6C6C6",
        "OUTLINE": "#8E8E8E", "OUTLINE_VAR": "#444444",
        "PRIMARY": "#F0F0F0", "ON_PRIMARY": "#1A1A1A",
        "PRIMARY_CONT": "#4A4A4A", "ON_PRIMARY_CONT": "#EAEAEA",
        "SECONDARY_CONT": "#3A3A3A", "ON_SECONDARY_CONT": "#E6E6E6",
        "ERROR": "#F2B8B5", "ERROR_CONT": "#8C1D18", "ON_ERROR_CONT": "#F9DEDC",
        "GOOD": "#A8DB8F", "WARN": "#E6C65C",
        "INV_SURFACE": "#E3E3E3", "INV_ON_SURFACE": "#1B1B1B", "INV_PRIMARY": "#4A4A4A",
    },
}

# Suspect-page pills on thumbnails (background, text) per theme.
FLAGS = {
    "dark": {"Duplicate": ("#8C1D18", "#F9DEDC"), "Blank": ("#555555", "#F0F0F0"),
             "Small": ("#3F3F3F", "#E6E6E6"), "Odd size": ("#3F3F3F", "#E6E6E6"),
             "Spread": ("#2A2A2A", "#D4D4D4")},
    "light": {"Duplicate": ("#F9DEDC", "#410E0B"), "Blank": ("#BEBEBE", "#1E1E1E"),
              "Small": ("#D2D2D2", "#1E1E1E"), "Odd size": ("#D2D2D2", "#1E1E1E"),
              "Spread": ("#E6E6E6", "#303030")},
}

_name = ""
_listeners: list = []


def current() -> str:
    return _name


def flag_style() -> dict:
    return FLAGS[_name]


def add_listener(fn) -> None:
    """fn(theme_name) runs on every switch."""
    _listeners.append(fn)


def set_theme(name: str) -> None:
    global _name
    _name = name
    globals().update(THEMES[name])
    for fn in _listeners:
        fn(name)


def system_theme() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return "light" if winreg.QueryValueEx(k, "AppsUseLightTheme")[0] else "dark"
    except Exception:  # noqa: BLE001
        return "light"


def blend(base: str, over: str, a: float) -> str:
    b, o = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (base, over))
    return "#%02x%02x%02x" % tuple(round(b[i] + (o[i] - b[i]) * a) for i in range(3))


def assets_dir(name: str | None = None) -> str:
    return os.path.join(tempfile.gettempdir(), "MangaToolkit_assets", name or _name)


def qss() -> str:
    """The whole application stylesheet for the current theme."""
    t = THEMES[_name]
    S, SC, ON, VAR = t["SURFACE"], t["SURFACE_C"], t["ON_SURFACE"], t["ON_SURFACE_VAR"]
    P, ONP, OUT, OV = t["PRIMARY"], t["ON_PRIMARY"], t["OUTLINE"], t["OUTLINE_VAR"]
    SEC, ONSEC = t["SECONDARY_CONT"], t["ON_SECONDARY_CONT"]
    PC, ONPC = t["PRIMARY_CONT"], t["ON_PRIMARY_CONT"]
    EC, ONEC = t["ERROR_CONT"], t["ON_ERROR_CONT"]
    off_bg, off_fg = blend(S, ON, .12), blend(S, ON, .38)
    a = assets_dir().replace("\\", "/")

    def btn(kind, bg, fg, border="transparent"):
        return f"""
QPushButton[kind="{kind}"] {{ background: {bg}; color: {fg}; border: 1px solid {border}; }}
QPushButton[kind="{kind}"]:hover {{ background: {blend(bg if bg != 'transparent' else S, fg, .08)}; }}
QPushButton[kind="{kind}"]:pressed {{ background: {blend(bg if bg != 'transparent' else S, fg, .14)}; }}
QPushButton[kind="{kind}"]:disabled {{ background: {off_bg if bg != 'transparent' else 'transparent'};
    color: {off_fg}; border: 1px solid {off_bg if border != 'transparent' else 'transparent'}; }}"""

    def tbtn(kind, bg, fg):
        return f"""
QToolButton[kind="{kind}"] {{ background: {bg}; color: {fg}; }}
QToolButton[kind="{kind}"]:hover {{ background: {blend(bg if bg != 'transparent' else S, fg, .10)}; }}
QToolButton[kind="{kind}"]:pressed {{ background: {blend(bg if bg != 'transparent' else S, fg, .16)}; }}
QToolButton[kind="{kind}"]:disabled {{ background: {off_bg if bg != 'transparent' else 'transparent'}; }}"""

    return f"""
* {{ font-size: 14px; outline: 0; }}
QWidget {{ background: transparent; color: {ON}; }}
QMainWindow, QDialog, QMessageBox, QWidget#root {{ background: {S}; }}
QLabel {{ background: transparent; }}
QLabel#muted {{ color: {VAR}; font-size: 12px; }}
QLabel#headline {{ font-size: 24px; }}
QLabel#title {{ font-size: 18px; }}
QLabel#appTitle {{ font-size: 20px; font-weight: 600; }}
QFrame#card {{ background: {SC}; border-radius: 16px; }}
QFrame#panel {{ background: {SC}; border-radius: 24px; }}
QFrame#outlined {{ background: {S}; border: 1px solid {OV}; border-radius: 12px; }}
QFrame#divider {{ background: {OV}; border: none; min-height: 1px; max-height: 1px; }}

QPushButton {{ background: {SEC}; color: {ONSEC}; border: 1px solid transparent; border-radius: 20px;
    min-height: 38px; max-height: 38px; padding: 0 22px; font-weight: 600; }}
QPushButton[compact="true"] {{ min-height: 30px; max-height: 30px; padding: 0 12px; border-radius: 8px; }}
{btn("filled", P, ONP)}{btn("tonal", SEC, ONSEC)}{btn("outlined", "transparent", P, OUT)}
{btn("text", "transparent", P)}{btn("danger", EC, ONEC)}
QPushButton[kind="fab"] {{ background: {PC}; color: {ONPC}; border-radius: 16px; min-height: 54px;
    max-height: 54px; padding: 0 26px; }}
QPushButton[kind="fab"]:hover {{ background: {blend(PC, ONPC, .08)}; }}
QPushButton[kind="segment"] {{ background: transparent; color: {ON}; border: 1px solid {OUT};
    border-radius: 19px; }}
QPushButton[kind="segment"]:checked {{ background: {SEC}; color: {ONSEC}; }}
QPushButton[kind="segment"]:hover {{ background: {blend(S, ON, .08)}; }}
QPushButton[kind="segment"]:checked:hover {{ background: {blend(SEC, ONSEC, .08)}; }}
QPushButton[kind="segment"]:disabled {{ color: {off_fg}; border-color: {off_bg}; }}

QToolButton {{ border: none; border-radius: 20px; min-width: 40px; max-width: 40px;
    min-height: 40px; max-height: 40px; background: transparent; }}
QToolButton[compact="true"] {{ border-radius: 17px; min-width: 34px; max-width: 34px;
    min-height: 34px; max-height: 34px; }}
{tbtn("standard", "transparent", VAR)}{tbtn("tonal", SEC, ONSEC)}{tbtn("filled", P, ONP)}
{tbtn("danger", EC, ONEC)}

QLineEdit {{ background: transparent; border: 1px solid {OUT}; border-radius: 8px; padding: 0 12px;
    min-height: 38px; selection-background-color: {PC}; selection-color: {ONPC}; }}
QLineEdit:focus {{ border: 2px solid {P}; padding: 0 11px; }}
QLineEdit:disabled {{ color: {off_fg}; border-color: {off_bg}; }}

QComboBox {{ background: {SC}; border: 1px solid {OUT}; border-radius: 19px; padding: 0 12px 0 18px;
    min-height: 36px; font-weight: 600; }}
QComboBox:hover {{ background: {blend(SC, ON, .06)}; }}
QComboBox::drop-down {{ border: none; width: 30px; }}
QComboBox::down-arrow {{ image: url({a}/chevron.png); width: 16px; height: 16px; }}
QComboBox QAbstractItemView {{ background: {t["SURFACE_HIGH"]}; border: 1px solid {OV}; padding: 6px;
    selection-background-color: {SEC}; selection-color: {ONSEC}; outline: 0; }}
QComboBox QAbstractItemView::item {{ min-height: 36px; padding-left: 10px; border-radius: 8px; }}

QTabWidget::pane {{ border: none; border-top: 1px solid {OV}; top: -1px; }}
QTabWidget::tab-bar {{ alignment: left; }}
QTabBar::tab {{ background: transparent; color: {VAR}; padding: 11px 20px; margin-right: 2px;
    border-bottom: 2px solid transparent; font-weight: 600; }}
QTabBar::tab:selected {{ color: {ON}; border-bottom: 2px solid {P}; }}
QTabBar::tab:hover {{ background: {blend(S, ON, .06)}; }}

QProgressBar {{ background: {OV}; border: none; border-radius: 2px; min-height: 4px; max-height: 4px;
    color: transparent; }}
QProgressBar::chunk {{ background: {P}; border-radius: 2px; }}

QScrollBar:vertical {{ width: 14px; background: transparent; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {blend(S, ON, .30)}; border-radius: 4px; min-height: 40px;
    margin: 0 3px; }}
QScrollBar::handle:vertical:hover {{ background: {blend(S, ON, .45)}; }}
QScrollBar:horizontal {{ height: 14px; background: transparent; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {blend(S, ON, .30)}; border-radius: 4px; min-width: 40px;
    margin: 3px 0; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QTreeView, QListWidget, QTextEdit, QPlainTextEdit {{ background: {S}; border: 1px solid {OV};
    border-radius: 12px; padding: 4px; selection-background-color: {SEC}; selection-color: {ONSEC}; }}
QTextEdit, QPlainTextEdit {{ padding: 8px; font-family: "Cascadia Mono", Consolas, Menlo,
    "DejaVu Sans Mono", monospace; font-size: 13px; }}
QPlainTextEdit[readOnly="true"] {{ background: {SC}; }}
QTreeView::item {{ min-height: 34px; padding: 0 4px; border-radius: 6px; }}
QTreeView::item:selected, QListWidget::item:selected {{ background: {SEC}; color: {ONSEC}; }}
QListWidget::item {{ min-height: 34px; padding-left: 8px; border-radius: 6px; }}
QTreeView::indicator {{ width: 18px; height: 18px; }}
QTreeView::indicator:unchecked {{ image: url({a}/check-off.png); }}
QTreeView::indicator:checked {{ image: url({a}/check-on.png); }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {S}; color: {VAR}; border: none; border-bottom: 1px solid {OV};
    padding: 8px 6px; font-weight: 600; }}

QMenu {{ background: {t["SURFACE_HIGH"]}; border: 1px solid {OV}; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 8px 26px; border-radius: 6px; }}
QMenu::item:selected {{ background: {SEC}; color: {ONSEC}; }}
QMenu::item:disabled {{ color: {off_fg}; }}
QMenu::separator {{ height: 1px; background: {OV}; margin: 4px 8px; }}
QFrame#helpcard {{ background: {t["SURFACE_HIGH"]}; border: 1px solid {OV}; border-radius: 20px; }}
QLabel#chip {{ background: {SEC}; color: {ONSEC}; border-radius: 8px; padding: 4px 11px; font-weight: 600; }}
QFrame#snack {{ background: {t["INV_SURFACE"]}; border-radius: 12px; }}
QFrame#snack QLabel {{ color: {t["INV_ON_SURFACE"]}; }}
QFrame#snack QPushButton {{ background: transparent; color: {t["INV_PRIMARY"]}; border: none;
    min-height: 30px; max-height: 30px; padding: 0 12px; border-radius: 8px; }}
QFrame#snack[error="true"] {{ background: {EC}; }}
QFrame#snack[error="true"] QLabel {{ color: {ONEC}; }}
QFrame#selbar {{ background: {t["SURFACE_HIGH"]}; border-radius: 28px; }}
QFrame#pill {{ border: 1px solid {OUT}; border-radius: 20px; }}
QToolTip {{ background: {t["INV_SURFACE"]}; color: {t["INV_ON_SURFACE"]}; border: none;
    padding: 5px 10px; }}
"""
