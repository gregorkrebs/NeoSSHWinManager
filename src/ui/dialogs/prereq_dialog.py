"""
prereq_dialog.py – WinFsp or SSHFS-Win is missing: install them from here.

Shown by main.py after the login. Two ways side by side, since either can
fail on a given PC (no access to GitHub, no winget):

  * "Install now" downloads the official setups, checks their signature and
    starts them with their normal setup windows (src/prereq_installer.py).
  * "Open in PowerShell" opens PowerShell with the winget command typed in;
    the user only presses Enter.

The dialog checks every two seconds whether both are there, so it also
notices an installation done elsewhere. Accepted = both installed, the app
starts; Rejected = the user quits.
"""

import html
import threading

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

from src.app_logger import logger
from src.i18n import tr
from src.prereq_installer import (
    COMPONENTS, SetupError, install_with_setups, missing_components,
    open_powershell, winget_available, winget_command,
)
from src.ui.frameless_dialog import FramelessDialog
from src.ui.plain_label import PlainLabel

_POLL_MS = 2000
# Link texts of the download pages (also used by the outdated-WinFsp notice).
_DOWNLOAD_KEYS = {"winfsp": "prereq.dialog.download_winfsp", "sshfs_win": "prereq.dialog.download_sshfs"}


class SetupDialog(FramelessDialog):
    """
    Base of the dialogs that run the official setups: the scrolling frame,
    the progress of a run in a thread, and a window as tall as its content.
    Subclasses place _setup_state and _progress_bar and implement _on_finished().
    """

    # stage ("download" | "verify" | "install"), component name, percent
    _progress = pyqtSignal(str, str, int)
    # error text ("" = all setups ran), restart wanted
    _finished = pyqtSignal(str, bool)

    def __init__(self, parent=None, theme: str = "dark"):
        super().__init__(parent)
        self._busy = False
        self.set_dialog_theme(theme)
        self.setObjectName("dialogSurface")
        self.setMinimumWidth(600)
        self.setModal(True)
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setFixedHeight(4)
        self._progress_bar.setVisible(False)
        self._setup_state = _note_label()
        self._progress.connect(self._on_progress)
        self._finished.connect(self._on_finished)

    def _build_frame(self) -> tuple[QVBoxLayout, QHBoxLayout]:
        """The scrolling content and, below it, the bar with the buttons."""
        root = QVBoxLayout(self._fdlg_content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # Everything but the buttons scrolls when the screen is too low for it.
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The app palette stays dark in the light theme; show the dialog's own background.
        self._scroll.viewport().setAutoFillBackground(False)
        inner = QWidget()
        self._scroll.setWidget(inner)
        root.addWidget(self._scroll)
        outer = QVBoxLayout(inner)
        outer.setContentsMargins(20, 20, 20, 6)
        outer.setSpacing(14)
        btn_bar = QWidget()
        btn_bar.setObjectName("dialogBtnBar")
        btn_l = QHBoxLayout(btn_bar)
        btn_l.setContentsMargins(20, 12, 20, 20)
        btn_l.setSpacing(10)
        btn_l.addStretch()
        root.addWidget(btn_bar)
        return outer, btn_l

    def _note(self, label: QLabel, text: str):
        """Show *text* under a way's buttons; the window grows to fit it."""
        if label.text() == text and label.isVisibleTo(self) == bool(text):
            return
        label.setText(text)
        label.setVisible(bool(text))
        self._fit_height()

    def _fit_height(self):
        """
        As tall as the content at the current width, but never taller than
        the screen: then the content scrolls and the buttons stay visible.
        (adjustSize() measures wrapped labels at a narrower width and left
        a gap.)
        """
        # Widgets just hidden or reworded: let the layouts take that in now
        # (it would happen at the next event loop pass) before measuring.
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        width = max(self.width(), self.minimumWidth())
        inner = self._scroll.widget()
        want = inner.heightForWidth(width)
        if want < 0:
            want = inner.sizeHint().height()
        box = QDialog.layout(self)
        self._set_scroll_height(want)
        total = box.sizeHint().height()
        screen = self.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        if avail is not None and total > int(avail.height() * 0.95):
            cap = int(avail.height() * 0.95)
            self._set_scroll_height(max(120, want - (total - cap)))
            total = box.sizeHint().height()
        box.activate()      # takes the new minimum height now, or resize() stops at the old one
        self.resize(width, total)
        if avail is not None and self.isVisible():
            frame = self.frameGeometry()
            if frame.bottom() > avail.bottom():
                self.move(frame.x(), max(avail.top(), avail.bottom() - frame.height() + 1))

    def _set_scroll_height(self, height: int):
        self._scroll.setFixedHeight(height)
        # The outer layouts keep the old size until the next pass; drop it.
        self._fdlg_content.layout().invalidate()
        self._fdlg_content.updateGeometry()
        QDialog.layout(self).invalidate()

    # ── A run of the setups ──────────────────────────────────────────────

    def _run_setups(self, components, before_install=None):
        """Run the setups in a thread; _on_finished() gets the outcome."""
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        self._progress_bar.setVisible(True)

        def report(stage, component, percent):
            self._progress.emit(stage, component.name, percent)

        def work():
            error, reboot = "", False
            try:
                reboot = install_with_setups(components, report, before_install)
            except SetupError as e:
                error = tr(e.key, **e.params)
            except Exception as e:  # never leave the dialog stuck in "busy"
                logger.error(f"Setup failed: {e}")
                error = tr("prereq.setup.unexpected", error=str(e))
            self._finished.emit(error, reboot)

        threading.Thread(target=work, daemon=True).start()

    def _on_progress(self, stage: str, name: str, percent: int):
        if stage == "download":
            self._note(self._setup_state, tr("prereq.setup.downloading", name=name))
            self._progress_bar.setRange(0, 100)
            self._progress_bar.setValue(max(0, percent))
        elif stage == "verify":
            self._note(self._setup_state, tr("prereq.setup.verifying", name=name))
        else:
            self._note(self._setup_state, tr("prereq.setup.running", name=name))
            self._progress_bar.setRange(0, 0)   # busy: the setup has no progress for us

    def _on_finished(self, error: str, reboot: bool):
        raise NotImplementedError


class PrereqDialog(SetupDialog):

    def __init__(self, parent=None, theme: str = "dark", status_fn=None):
        super().__init__(parent, theme)
        if status_fn is None:
            from src.sshfs_controller import SSHFSController
            status_fn = SSHFSController.get_install_status
        self._status_fn = status_fn
        self._status = status_fn()
        self._reboot = False
        self._ready = False

        self.setWindowTitle(tr("prereq.dialog.title"))
        self._build_ui()
        self._apply_status()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(_POLL_MS)

    # ── UI ───────────────────────────────────────────────────────────────

    def _build_ui(self):
        outer, btn_l = self._build_frame()

        hero = QFrame()
        hero.setObjectName("dialogHeroCard")
        hero_l = QVBoxLayout(hero)
        hero_l.setContentsMargins(22, 20, 22, 20)
        hero_l.setSpacing(8)
        self._title = PlainLabel(tr("prereq.dialog.heading"))
        self._title.setObjectName("dialogTitle")
        self._title.setWordWrap(True)
        hero_l.addWidget(self._title)
        self._lead = PlainLabel(tr("prereq.dialog.lead"))
        self._lead.setObjectName("dialogLead")
        self._lead.setWordWrap(True)
        hero_l.addWidget(self._lead)
        self._state_labels = {}
        for component in COMPONENTS:
            lbl = PlainLabel()
            self._state_labels[component.key] = lbl
            hero_l.addWidget(lbl)
        outer.addWidget(hero)

        # Way 1: the official setups
        self._setup_card = QFrame()
        self._setup_card.setObjectName("dialogSectionCard")
        setup_l = QVBoxLayout(self._setup_card)
        setup_l.setContentsMargins(22, 18, 22, 18)
        setup_l.setSpacing(8)
        setup_title = PlainLabel(tr("prereq.setup.title"))
        setup_title.setObjectName("ctrlRowLabel")
        setup_l.addWidget(setup_title)
        setup_hint = PlainLabel(tr("prereq.setup.hint"))
        setup_hint.setObjectName("dialogLead")
        setup_hint.setWordWrap(True)
        setup_l.addWidget(setup_hint)
        setup_row = QHBoxLayout()
        setup_row.setSpacing(12)
        self._setup_btn = QPushButton(tr("prereq.setup.button"))
        self._setup_btn.setObjectName("primaryBtn")
        self._setup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._setup_btn.clicked.connect(self._start_setups)
        setup_row.addWidget(self._setup_btn)
        setup_row.addStretch()
        setup_l.addLayout(setup_row)
        setup_l.addWidget(self._progress_bar)
        setup_l.addWidget(self._setup_state)
        outer.addWidget(self._setup_card)

        # Way 2: winget in PowerShell
        self._winget_card = QFrame()
        self._winget_card.setObjectName("dialogSectionCard")
        winget_l = QVBoxLayout(self._winget_card)
        winget_l.setContentsMargins(22, 18, 22, 18)
        winget_l.setSpacing(8)
        winget_title = PlainLabel(tr("prereq.winget.title"))
        winget_title.setObjectName("ctrlRowLabel")
        winget_l.addWidget(winget_title)
        winget_hint = PlainLabel(tr("prereq.winget.hint"))
        winget_hint.setObjectName("dialogLead")
        winget_hint.setWordWrap(True)
        winget_l.addWidget(winget_hint)
        self._command = PlainLabel()
        self._command.setObjectName("prereqCommand")
        self._command.setWordWrap(True)
        self._command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # A command reads left to right in every language.
        self._command.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._command.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        winget_l.addWidget(self._command)
        winget_row = QHBoxLayout()
        winget_row.setSpacing(10)
        self._ps_btn = QPushButton(tr("prereq.winget.open"))
        self._ps_btn.setObjectName("primaryBtn")
        self._ps_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ps_btn.clicked.connect(self._open_powershell)
        winget_row.addWidget(self._ps_btn)
        self._copy_btn = QPushButton(tr("prereq.winget.copy"))
        self._copy_btn.setObjectName("secondaryBtn")
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_command)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.setInterval(2000)
        self._copy_timer.timeout.connect(lambda: self._copy_btn.setText(tr("prereq.winget.copy")))
        winget_row.addWidget(self._copy_btn)
        winget_row.addStretch()
        winget_l.addLayout(winget_row)
        self._winget_state = _note_label()
        winget_l.addWidget(self._winget_state)
        outer.addWidget(self._winget_card)
        if not winget_available():
            self._ps_btn.setEnabled(False)
            self._note(self._winget_state, tr("prereq.winget.missing"))

        # Way 3: the download pages
        self._manual = QLabel()
        self._manual.setObjectName("hintLabel")
        self._manual.setWordWrap(True)
        self._manual.setTextFormat(Qt.TextFormat.RichText)
        self._manual.setOpenExternalLinks(True)
        self._manual.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        outer.addWidget(self._manual)

        self._quit_btn = QPushButton(tr("prereq.dialog.exit"))
        self._quit_btn.setObjectName("secondaryBtn")
        self._quit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._quit_btn.clicked.connect(self.reject)
        btn_l.addWidget(self._quit_btn)
        self._continue_btn = QPushButton(tr("prereq.continue"))
        self._continue_btn.setObjectName("primaryBtn")
        self._continue_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._continue_btn.clicked.connect(self.accept)
        self._continue_btn.setVisible(False)
        btn_l.addWidget(self._continue_btn)

    # ── State ────────────────────────────────────────────────────────────

    def _missing(self):
        return missing_components(self._status)

    def _apply_status(self):
        for component in COMPONENTS:
            lbl = self._state_labels[component.key]
            if self._status.get(component.key):
                lbl.setObjectName("prereqStateOk")
                lbl.setText("✓  " + tr("prereq.state.ok", name=component.name))
            else:
                lbl.setObjectName("prereqStateMissing")
                lbl.setText("✗  " + tr("prereq.state.missing", name=component.name))
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)

        missing = self._missing()
        if missing:
            # One command per line on screen; copied and typed in as one line.
            self._command.setText(winget_command(missing).replace("; ", ";\n"))
            from src.ui.theme import is_light
            color = "#0077b6" if is_light(self._fdlg_theme) else "#7ddfff"
            links = " · ".join(
                f'<a href="{c.page}" style="color: {color};">{html.escape(tr(_DOWNLOAD_KEYS[c.key]))}</a>'
                for c in missing)
            self._manual.setText(html.escape(tr("prereq.manual")) + " " + links)
            self._fit_height()
        elif not self._busy:
            self._show_ready()

    def _show_ready(self):
        if self._ready:
            return
        self._ready = True
        self._timer.stop()
        self._title.setText(tr("prereq.ready.heading"))
        lead = tr("prereq.ready.lead")
        if self._reboot:
            lead += "\n\n" + tr("prereq.setup.reboot")
        self._lead.setText(lead)
        self._setup_card.setVisible(False)
        self._winget_card.setVisible(False)
        self._manual.setVisible(False)
        self._continue_btn.setVisible(True)
        self._continue_btn.setDefault(True)
        self._continue_btn.setFocus()
        self._fit_height()

    def _poll(self):
        try:
            status = self._status_fn()
        except Exception as e:  # a failed check must not close the dialog
            logger.warning(f"Prerequisite check failed: {e}")
            return
        if status != self._status:
            self._status = status
            self._apply_status()

    # ── Way 1: setups ────────────────────────────────────────────────────

    def _start_setups(self):
        missing = self._missing()
        if self._busy or not missing:
            return
        self._busy = True
        self._setup_btn.setEnabled(False)
        self._ps_btn.setEnabled(False)
        self._quit_btn.setEnabled(False)
        self._run_setups(missing)

    def _on_finished(self, error: str, reboot: bool):
        self._busy = False
        self._reboot = self._reboot or reboot
        self._progress_bar.setVisible(False)
        self._progress_bar.setRange(0, 100)
        self._setup_btn.setEnabled(True)
        self._ps_btn.setEnabled(winget_available())
        self._quit_btn.setEnabled(True)
        self._note(self._setup_state, error)
        self._poll()
        if not self._missing():
            self._show_ready()
        elif not error:
            # Every setup ended without an error, yet a program is missing:
            # the setup was installed elsewhere or the check cannot see it.
            self._note(self._setup_state, tr("prereq.setup.still_missing"))

    # ── Way 2: winget ────────────────────────────────────────────────────

    def _open_powershell(self):
        missing = self._missing()
        if not missing:
            return
        try:
            open_powershell(winget_command(missing), tr("prereq.winget.ps_hint"))
        except (OSError, ValueError) as e:
            logger.error(f"PowerShell could not be started: {e}")
            self._note(self._winget_state, tr("prereq.winget.ps_failed", error=str(e)))
            return
        self._note(self._winget_state, tr("prereq.winget.opened"))

    def _copy_command(self):
        missing = self._missing()
        if not missing:
            return
        QApplication.clipboard().setText(winget_command(missing))
        self._copy_btn.setText(tr("prereq.winget.copied"))
        self._copy_timer.start()

    # ── Qt ───────────────────────────────────────────────────────────────

    def reject(self):
        # While a setup runs, closing would leave it without anyone waiting
        # for it; the setup window itself can be cancelled.
        if self._busy:
            return
        self._timer.stop()
        super().reject()

    def accept(self):
        self._timer.stop()
        super().accept()


def _note_label() -> QLabel:
    lbl = PlainLabel()
    lbl.setObjectName("dialogLead")
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lbl.setVisible(False)
    return lbl
