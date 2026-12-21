"""
policy_banner.py – The notice for a version that should be updated.

Shown above the main window's content and in the update window when the signed
update policy names the running version (see src/update_policy.py). The text
from the policy is shown as plain text only (PlainLabel): it comes from a file
on the internet and must never be read as HTML.

"unsupported" can be hidden for the session, "insecure" stays until the update.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout

from src.i18n import tr
from src.ui.plain_label import PlainLabel
from src.update_policy import Notice

# Background, border: readable on the light and the dark theme.
_COLORS = {
    "unsupported": ("rgba(245, 158, 11, 0.14)", "rgba(245, 158, 11, 0.55)"),
    "insecure": ("rgba(239, 68, 68, 0.16)", "rgba(239, 68, 68, 0.70)"),
}


def notice_title(level: str) -> str:
    return tr("policy.insecure.title") if level == "insecure" else tr("policy.unsupported.title")


def notice_text(notice: Notice) -> str:
    """The policy's own text, or the app's general one if it has none."""
    if notice.message:
        return notice.message
    return tr("policy.insecure.text") if notice.level == "insecure" else tr("policy.unsupported.text")


class PolicyBanner(QFrame):
    update_requested = pyqtSignal()
    dismissed = pyqtSignal()

    def __init__(self, notice: Notice, parent=None, *, with_actions: bool = True):
        super().__init__(parent)
        self.notice = notice
        self.setObjectName("policyBanner")
        background, border = _COLORS.get(notice.level, _COLORS["unsupported"])
        self.setStyleSheet(
            f"#policyBanner {{ background-color: {background}; border: 1px solid {border};"
            " border-radius: 8px; }"
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(12)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title_label = PlainLabel(notice_title(notice.level))
        self.title_label.setStyleSheet("font-weight: 700; font-size: 13px;")
        self.title_label.setWordWrap(True)
        texts.addWidget(self.title_label)
        self.text_label = PlainLabel(notice_text(notice))
        self.text_label.setStyleSheet("font-size: 12px;")
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.text_label)
        row.addLayout(texts, stretch=1)

        self.update_btn = None
        self.hide_btn = None
        if not with_actions:
            return

        if notice.level != "insecure":
            self.hide_btn = QPushButton(tr("policy.btn.hide"))
            self.hide_btn.setObjectName("secondaryBtn")
            self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.hide_btn.clicked.connect(self.dismissed.emit)
            row.addWidget(self.hide_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.update_btn = QPushButton(tr("policy.btn.update"))
        self.update_btn.setObjectName("primaryBtn")
        self.update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_btn.clicked.connect(self.update_requested.emit)
        row.addWidget(self.update_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
