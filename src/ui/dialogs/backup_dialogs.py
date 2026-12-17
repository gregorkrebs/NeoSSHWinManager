"""Password question of the encrypted backup (see src/backup.py)."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from src.i18n import tr
from src.ui.plain_label import PlainLabel


class BackupPasswordDialog(QDialog):
    """
    One password field to open a backup, two (with a minimum length) to
    make one. password() after exec().
    """

    def __init__(self, parent, title: str, lead: str, confirm: bool, min_length: int = 10):
        super().__init__(parent)
        self.setObjectName("dialogSurface")
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self._confirm = confirm
        self._min = min_length

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(8)
        head = PlainLabel(title)
        head.setObjectName("dialogTitle")
        v.addWidget(head)
        text = PlainLabel(lead)
        text.setObjectName("dialogLead")
        text.setWordWrap(True)
        v.addWidget(text)
        v.addSpacing(4)
        v.addWidget(PlainLabel(tr("backup.password")))
        self._first = QLineEdit()
        self._first.setObjectName("formInput")
        self._first.setEchoMode(QLineEdit.EchoMode.Password)
        v.addWidget(self._first)
        self._second = QLineEdit()
        self._second.setObjectName("formInput")
        self._second.setEchoMode(QLineEdit.EchoMode.Password)
        if confirm:
            v.addWidget(PlainLabel(tr("backup.password_again")))
            v.addWidget(self._second)
        self._error = PlainLabel("")
        self._error.setObjectName("hintLabel")
        self._error.setWordWrap(True)
        self._error.setStyleSheet("color: #e5534b;")
        v.addWidget(self._error)

        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton(tr("dialog.cancel"))
        cancel.setObjectName("secondaryBtn")
        cancel.clicked.connect(self.reject)
        ok = QPushButton(tr("dialog.ok"))
        ok.setObjectName("primaryBtn")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        for b in (cancel, ok):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)
        v.addLayout(row)
        self._first.setFocus()

    def password(self) -> str:
        return self._first.text()

    def accept(self) -> None:
        pw = self._first.text()
        if not pw:
            return
        if self._confirm:
            if len(pw) < self._min:
                self._error.setText(tr("backup.error.short", min=self._min))
                return
            if pw != self._second.text():
                self._error.setText(tr("backup.error.mismatch"))
                return
        super().accept()
