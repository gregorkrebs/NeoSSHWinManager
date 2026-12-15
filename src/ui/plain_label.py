"""
plain_label.py – Labels and tooltips for text the app does not control.

Qt labels and tooltips guess whether a text is HTML. File names, messages and
system details from a server, or the names in an imported file, must never be
read that way: an image reference in them makes Windows contact the host it
names and send the user's login response there (NTLM), without any click.

PlainLabel shows every text as it is, so it is the label to use throughout the
app. The few labels that need markup (links, release notes) use QLabel with an
explicit setTextFormat(); tests/test_plain_text.py keeps it that way.
"""

from __future__ import annotations

import html

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel


class PlainLabel(QLabel):
    """QLabel that never interprets its text as HTML."""

    def __init__(self, *args, **kwargs) -> None:
        # The format is set before the text, so nothing is ever parsed.
        text = None
        if args and isinstance(args[0], str):
            text, args = args[0], args[1:]
        elif "text" in kwargs:
            text = kwargs.pop("text")
        super().__init__(*args, **kwargs)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if text is not None:
            self.setText(text)


def plain_tooltip(text: str) -> str:
    """
    The text for setToolTip() / ToolTipRole, shown literally.

    Tooltips have no text format to set; one that contains markup characters
    is escaped instead.
    """
    if "<" not in text and "&" not in text:
        return text
    return f'<span style="white-space:pre">{html.escape(text)}</span>'
