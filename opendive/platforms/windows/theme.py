"""Light and dark look of the window. The style sheet is written in light colours; dark ones are looked up here."""
from __future__ import annotations

import re

DARK = {"#1D1D1F": "#F3F3F5", "#1E7E34": "#74D08B", "#3A3A3E": "#FFFFFF", "#5F5F65": "#BDBDC3", "#6E6E73": "#A6A6AD",
        "#A5A5AA": "#74747B", "#B23A1C": "#FF9478", "#BFE0C7": "#2F5A3B", "#C5221F": "#FF8A80", "#C9C7C5": "#55555B",
        "#CFCDCB": "#55555B", "#D4D2D0": "#4C4C52", "#D9D7D5": "#4C4C52", "#DFDDDB": "#303034", "#E2E0DE": "#2E2E32",
        "#E4E2E0": "#38383C", "#E7E5E3": "#38383C", "#E9E7E5": "#404045", "#E9F5EC": "#1F3526", "#ECEAE8": "#18181A",
        "#ECEAE9": "#38383C", "#EFEEED": "#262629", "#F2F1F0": "#38383C", "#F6F5F4": "#1E1E21", "#FFB7A5": "#8A3B28",
        "#FFE3DB": "#5A2F24", "#FFFFFF": "#2A2A2E"}
dark = False


def paint(text: str) -> str:
    """A colour or a whole style sheet, as it looks now."""
    return re.sub(r"#[0-9A-F]{6}", lambda m: DARK.get(m[0], m[0]), text) if dark else text


def windows_is_dark() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return not winreg.QueryValueEx(k, "AppsUseLightTheme")[0]
    except (ImportError, OSError):
        return False


def apply(app, choice: str, qss: str) -> None:
    """choice: system | light | dark"""
    global dark
    from PySide6.QtCore import Qt

    dark = choice == "dark" or choice != "light" and windows_is_dark()
    if hasattr(app.styleHints(), "setColorScheme"):              # also the title bar, menus and message boxes
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    app.setStyleSheet(paint(qss))
