"""
winfsp_update_dialog.py – The installed WinFsp has known security holes:
update it from here.

"Update now" downloads the official setup, checks it and opens it, as the
dialog for missing programs does (src/prereq_installer.py). Every connected
drive runs on WinFsp, so the app's own drives are disconnected first: only
once the setup is downloaded and checked, and the setup does not start while
one of them is still connected. They are connected again as soon as the setup
has ended, also when it was cancelled.

The real setup (2.1 to 2.2) ends every WinFsp drive that is still connected,
without asking; drives of other programs stay gone, which the text says.

Whether the update worked is read from the installed WinFsp, not from the
setup's exit code. The download page and "Later" stay as the other ways.
"""

import time
from typing import Callable

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QFrame, QPushButton, QVBoxLayout

from src.app_logger import logger
from src.i18n import tr
from src.prereq_installer import WINFSP, SetupError
from src.ui.dialogs.prereq_dialog import SetupDialog
from src.ui.plain_label import PlainLabel

# A drive that is just being connected is waited for, up to this long.
_CONNECTING_TRIES = 60
_CONNECTING_WAIT = 0.5


class WinfspUpdateDialog(SetupDialog):

    # Hosts whose drives were disconnected for the setup and can come back.
    reconnect = pyqtSignal(list)
    # The worker thread asks the main thread for the drives; it waits for the
    # answer, which is put into the list it sends. "object", as Qt would hand
    # over a copy of a "list".
    _drives_wanted = pyqtSignal(object)

    def __init__(self, version: str, parent=None, theme: str = "dark",
                 drives: Callable[[], tuple[dict[str, str], bool]] = lambda: ({}, False),
                 disconnect: Callable[[str], object] | None = None,
                 outdated: Callable[[], str] | None = None, notice: bool = True):
        """
        *drives*: {host id: letter} of the connected drives, and whether one
        is being connected or disconnected right now (main thread).
        *disconnect*: disconnects a letter, returns a MountResult (worker).
        *outdated*: the installed version if it is outdated, else "".
        *notice*: shown by itself at the start, so it says that it will not
        come again; opened from the settings it does not.
        """
        super().__init__(parent, theme)
        if outdated is None:
            from src.sshfs_controller import outdated_winfsp as outdated
        self._drives = drives
        self._disconnect = disconnect
        self._outdated = outdated
        self._disconnected: list[str] = []

        self.setWindowTitle(tr("prereq.outdated.title"))
        text = tr("prereq.outdated.text", version=version)
        self._build_ui(text if notice else text.rpartition("\n\n")[0])
        self._drives_wanted.connect(self._answer_drives, Qt.ConnectionType.BlockingQueuedConnection)
        self._fit_height()

    def _build_ui(self, text: str):
        outer, btn_l = self._build_frame()
        hero = QFrame()
        hero.setObjectName("dialogHeroCard")
        hero_l = QVBoxLayout(hero)
        hero_l.setContentsMargins(22, 20, 22, 20)
        hero_l.setSpacing(8)
        self._title = PlainLabel(tr("prereq.outdated.title"))
        self._title.setObjectName("dialogTitle")
        self._title.setWordWrap(True)
        hero_l.addWidget(self._title)
        self._lead = PlainLabel(text)
        self._lead.setObjectName("dialogLead")
        self._lead.setWordWrap(True)
        hero_l.addWidget(self._lead)
        outer.addWidget(hero)

        self._card = QFrame()
        self._card.setObjectName("dialogSectionCard")
        card_l = QVBoxLayout(self._card)
        card_l.setContentsMargins(22, 18, 22, 18)
        card_l.setSpacing(8)
        hint = PlainLabel(tr("prereq.update.hint"))
        hint.setObjectName("dialogLead")
        hint.setWordWrap(True)
        card_l.addWidget(hint)
        card_l.addWidget(self._progress_bar)
        card_l.addWidget(self._setup_state)
        outer.addWidget(self._card)

        def button(text, name, slot):
            btn = QPushButton(text)
            btn.setObjectName(name)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            btn_l.addWidget(btn)
            return btn
        self._later_btn = button(tr("prereq.outdated.later"), "secondaryBtn", self.reject)
        self._page_btn = button(tr("prereq.dialog.download_winfsp"), "secondaryBtn", self._open_page)
        self._update_btn = button(tr("prereq.update.button"), "primaryBtn", self._start)
        self._update_btn.setDefault(True)
        self._ok_btn = button(tr("dialog.ok"), "primaryBtn", self.accept)
        self._ok_btn.setVisible(False)

    def _open_page(self):
        QDesktopServices.openUrl(QUrl(WINFSP.page))

    # ── Update ───────────────────────────────────────────────────────────

    def _start(self):
        if self._busy:
            return
        self._busy = True
        for btn in (self._later_btn, self._page_btn, self._update_btn):
            btn.setEnabled(False)
        self._run_setups([WINFSP], self._disconnect_drives)

    def _answer_drives(self, answer: list):
        try:
            answer.append(self._drives())
        except Exception as e:  # an empty answer stops the update
            logger.error(f"WinFsp update: the connected drives are unknown: {e}")

    def _disconnect_drives(self):
        """Worker thread, right before the setup starts."""
        drives = {}
        for _ in range(_CONNECTING_TRIES):
            answer = []
            self._drives_wanted.emit(answer)
            if not answer:
                raise RuntimeError("connected drives unknown")
            drives, connecting = answer[0]
            if not connecting:
                break
            time.sleep(_CONNECTING_WAIT)
        if not drives:
            return
        self._progress.emit("disconnect", "", -1)
        left = []
        for host_id, letter in drives.items():
            result = self._disconnect(letter)
            if getattr(result, "success", False):
                self._disconnected.append(host_id)
            else:
                logger.warning(f"WinFsp update: {letter} not disconnected: {getattr(result, 'message', '')}")
                left.append(letter)
        if left:
            raise SetupError("prereq.update.disconnect_failed", drives=", ".join(sorted(left)))

    def _on_progress(self, stage: str, name: str, percent: int):
        if stage == "disconnect":
            self._note(self._setup_state, tr("prereq.update.disconnecting"))
            self._progress_bar.setRange(0, 0)
        else:
            super()._on_progress(stage, name, percent)

    def _on_finished(self, error: str, reboot: bool):
        self._busy = False
        self._progress_bar.setVisible(False)
        self._progress_bar.setRange(0, 100)
        for btn in (self._later_btn, self._page_btn, self._update_btn):
            btn.setEnabled(True)
        disconnected, self._disconnected = self._disconnected, []
        # Until the restart the old driver may be gone and the new one not
        # loaded: the drives stay disconnected then.
        if disconnected and not reboot:
            self.reconnect.emit(disconnected)

        version = self._outdated()
        if not version:
            self._show_done(reboot)
        elif error:
            self._note(self._setup_state, error)
        elif reboot:
            self._note(self._setup_state, tr("prereq.setup.reboot"))
        else:
            self._note(self._setup_state, tr("prereq.update.still_old", version=version))

    def _show_done(self, reboot: bool):
        self.setWindowTitle(tr("prereq.update.done.title"))
        self._title.setText(tr("prereq.update.done.title"))
        text = tr("prereq.update.done.text")
        if reboot:
            text += "\n\n" + tr("prereq.setup.reboot")
        self._lead.setText(text)
        self._card.setVisible(False)
        for btn in (self._later_btn, self._page_btn, self._update_btn):
            btn.setVisible(False)
        self._ok_btn.setVisible(True)
        self._ok_btn.setDefault(True)
        self._ok_btn.setFocus()
        self._fit_height()

    def reject(self):
        # Closing while a setup runs would leave the drives disconnected; the
        # setup window itself can be cancelled.
        if not self._busy:
            super().reject()
