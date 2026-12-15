"""
What the app shows when single-user mode is on but its automatic login fails.

The account's password lives only in Windows Credential Manager. When that
entry is gone (the data was copied to another PC, Windows was reinstalled,
Credential Manager was cleared) nobody knows the password, so the normal
login dialog only invited guessing. This dialog says what happened and
offers to try again (after restoring the entry) or to start over with an
empty connection list, keeping the old database file.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QVBoxLayout

from src.i18n import tr
from src.ui.dialogs.styled_message_box import StyledMessageBox
from src.ui.frameless_dialog import FramelessDialog
from src.ui.plain_label import PlainLabel

RETRY = "retry"
START_OVER = "start_over"


class SingleUserRecoveryDialog(FramelessDialog):

    @classmethod
    def ask(cls, folder: str) -> Optional[str]:
        """RETRY, START_OVER (confirmed) or None to quit."""
        while True:
            dlg = cls(folder)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            if dlg.choice == RETRY:
                return RETRY
            if StyledMessageBox.question(
                    None, tr("single.lost.start_over"), tr("single.lost.confirm", folder=folder),
                    yes_text=tr("single.lost.start_over"), no_text=tr("dialog.cancel"),
                    destructive=True):
                return START_OVER

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self.choice: Optional[str] = None
        self.setModal(True)
        self.setWindowTitle(tr("single.lost.title"))
        self.setMinimumWidth(480)
        self.setObjectName("dialogSurface")

        layout = QVBoxLayout(self._fdlg_content)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        title = PlainLabel(tr("single.lost.title"))
        title.setObjectName("msgTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        text = PlainLabel(tr("single.lost.body", folder=folder))
        text.setObjectName("msgText")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(text)

        row = QHBoxLayout()
        quit_btn = self._button(tr("tray.quit"), "secondaryBtn", self.reject)
        row.addWidget(quit_btn)
        row.addStretch()
        row.addWidget(self._button(tr("single.lost.start_over"), "dangerBtn",
                                   lambda: self._choose(START_OVER)))
        retry = self._button(tr("single.lost.retry"), "primaryBtn", lambda: self._choose(RETRY))
        retry.setDefault(True)
        row.addWidget(retry)
        layout.addLayout(row)

    def _button(self, text: str, name: str, slot) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName(name)
        btn.setMinimumHeight(32)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(slot)
        return btn

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()
