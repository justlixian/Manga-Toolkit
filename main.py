"""Manga Toolkit - run this file (or build.bat for a single exe)."""
import sys


def main():
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    import settings
    import theme
    from ui import icons

    app = QApplication(sys.argv)
    app.setApplicationName("Manga Toolkit")
    font = QFont()
    font.setFamilies(["Roboto", "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Noto Sans",
                      "DejaVu Sans"])
    font.setPixelSize(14)
    app.setFont(font)

    cfg = settings.load_config()
    name = cfg.get("theme") if cfg.get("theme") in theme.THEMES else theme.system_theme()
    theme.set_theme(name)
    icons.ensure_assets()
    app.setStyleSheet(theme.qss())

    from app import MainWindow
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
