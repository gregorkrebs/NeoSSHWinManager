"""
script_fonts.py – Fonts for the scripts the UI font has no glyphs for.

Segoe UI has no CJK glyphs, so Qt takes them from a fallback font. Chinese
and Japanese share most Han characters but draw many of them differently,
and on a Windows that is not set to Japanese the fallback draws kanji in
their Chinese form. While the UI speaks Japanese, a Japanese UI font is
therefore put in front for Han, Hiragana and Katakana, and for the shared
full-width punctuation; Latin text keeps Segoe UI.
"""

from __future__ import annotations

from PyQt6.QtCore import QChar
from PyQt6.QtGui import QFontDatabase

# The first one installed is used; Yu Gothic UI ships with Windows 10 and 11.
JAPANESE_FONTS = ("Yu Gothic UI", "Meiryo UI", "MS UI Gothic")
# Common: full-width punctuation next to Latin text, as in "SSH（ssh.exe）".
SCRIPTS = (QChar.Script.Script_Han, QChar.Script.Script_Hiragana, QChar.Script.Script_Katakana,
           QChar.Script.Script_Common)

_active: str | None = None


def japanese_font() -> str | None:
    """The Japanese UI font used on this computer, or None if none is installed."""
    installed = set(QFontDatabase.families())
    return next((family for family in JAPANESE_FONTS if family in installed), None)


def apply_for_language(lang: str) -> None:
    """Put the Japanese font in front for CJK while *lang* is Japanese, else remove it."""
    global _active
    wanted = japanese_font() if lang == "ja" else None
    if wanted == _active:
        return
    for script in SCRIPTS:
        if _active:
            QFontDatabase.removeApplicationFallbackFontFamily(script, _active)
        if wanted:
            QFontDatabase.addApplicationFallbackFontFamily(script, wanted)
    _active = wanted
