"""
host_key_request_dialog.py – Ask what to do about a host key that NEO SSHFS-Win refused.

Shows the drive that was not connected, the known and the new fingerprint, and
offers: accept the new key, reject it, or decide later. Closing the dialog,
Escape and Enter all mean "later"; accepting always takes a click.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout

from src.i18n import tr
from src.neo_hostkeys import HostKeyRequest
from src.ui.frameless_dialog import FramelessDialog
from src.ui.plain_label import PlainLabel

ACCEPT, REJECT, LATER = "accept", "reject", "later"


def unc_path(mount: str) -> str:
    """The launcher hands NEO SSHFS-Win the path with one leading backslash
    (\\sshfs.kr\\...); show it as it is typed in Explorer or net use."""
    if mount.startswith("\\") and not mount.startswith("\\\\"):
        return "\\" + mount
    return mount


def request_text(request: HostKeyRequest) -> str:
    new = f"{request.fingerprint} ({request.key_type})" if request.key_type else request.fingerprint
    return tr("hostkey_request.body", name=request.name, drive=request.drive or "–",
              mount=unc_path(request.mount) or "–", known="\n".join(request.known) or "–",
              fingerprint=new)


class HostKeyRequestDialog(FramelessDialog):

    @classmethod
    def ask(cls, parent, request: HostKeyRequest) -> str:
        """ACCEPT, REJECT or LATER."""
        dlg = cls(parent, request)
        dlg.exec()
        return dlg.choice

    def __init__(self, parent, request: HostKeyRequest):
        super().__init__(parent)
        self.choice = LATER
        self.setModal(True)
        self.setWindowTitle(tr("hostkey_request.title"))
        self.setMinimumWidth(460)
        self.setObjectName("dialogSurface")

        layout = QVBoxLayout(self._fdlg_content)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        row = QHBoxLayout()
        row.setSpacing(16)
        from src.ui.dialog_utils import MESSAGE_ICONS, dialog_icon, message_color
        row.addWidget(dialog_icon(MESSAGE_ICONS["warning"], message_color("warning", self._fdlg_theme)),
                      0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(8)
        title = PlainLabel(tr("hostkey_request.title"))
        title.setObjectName("msgTitle")
        col.addWidget(title)
        text = PlainLabel(request_text(request))
        text.setObjectName("msgText")
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(text)
        row.addLayout(col, stretch=1)
        layout.addLayout(row)
        layout.addSpacing(4)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self._later_btn = self._button(tr("hostkey_request.later"), "secondaryBtn", LATER)
        self._reject_btn = self._button(tr("hostkey_request.reject"), "secondaryBtn", REJECT)
        self._accept_btn = self._button(tr("hostkey_request.accept"), "dangerBtn", ACCEPT)
        for btn in (self._later_btn, self._reject_btn, self._accept_btn):
            buttons.addWidget(btn)
        layout.addLayout(buttons)
        self._later_btn.setDefault(True)
        self._later_btn.setFocus()

    def _button(self, text: str, style: str, choice: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName(style)
        btn.setMinimumHeight(32)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setAutoDefault(False)
        btn.clicked.connect(lambda: self._choose(choice))
        return btn

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()
