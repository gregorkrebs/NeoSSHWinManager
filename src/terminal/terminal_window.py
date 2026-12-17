"""
terminal_window.py – the integrated terminal of one host in a window of its own.

Settings → Terminal → "Show the integrated terminal": "In a window of its own".
MainWindow keeps the sessions (_terminal_conn_tabs, _terminal_panels) as for
the right panel; the window only shows their panels, with the same tab bar,
"New session" and "End session". Closing the window ends its sessions, which
MainWindow does after asking (close_requested).
"""

from __future__ import annotations

import base64

from PyQt6.QtCore import QByteArray, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from src.i18n import tr
from src.ui.frameless_window import FramelessMainWindow

_GEOMETRY_KEY = "terminal_window_geometry"


class TerminalWindow(FramelessMainWindow):
    new_session_requested = pyqtSignal(str)       # conn_id
    end_session_requested = pyqtSignal(str)       # conn_id
    tab_requested = pyqtSignal(str, str)          # conn_id, session key
    close_requested = pyqtSignal(str)             # conn_id: the user closes the window
    snippets_requested = pyqtSignal(str, object)  # conn_id, the button (menu position)

    def __init__(self, conn_id: str, title: str, theme: str = "dark") -> None:
        super().__init__(None)                    # top level: its own taskbar entry
        self._conn_id = conn_id
        self._allow_close = False
        self._tab_keys: list[str] = []
        self.setWindowTitle(title)

        area = QWidget()
        area.setObjectName("terminalArea")
        layout = QVBoxLayout(area)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._tab_bar = QWidget()
        self._tab_bar.setObjectName("terminalTabBar")
        self._tab_layout = QHBoxLayout(self._tab_bar)
        self._tab_layout.setContentsMargins(4, 4, 4, 0)
        self._tab_layout.setSpacing(2)
        self._tab_layout.addStretch()
        self._tab_bar.setVisible(False)
        layout.addWidget(self._tab_bar)

        self._stack = QStackedWidget()
        self._stack.setObjectName("terminalStack")
        layout.addWidget(self._stack, stretch=1)

        bar = QWidget()
        bar.setObjectName("terminalEndBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 6, 12, 6)
        bl.setSpacing(8)
        self.snippets_btn = QPushButton(tr("snippets.button"))
        self.snippets_btn.setObjectName("secondaryBtn")
        self.snippets_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snippets_btn.clicked.connect(
            lambda: self.snippets_requested.emit(self._conn_id, self.snippets_btn))
        bl.addWidget(self.snippets_btn)
        bl.addStretch()
        new_btn = QPushButton(tr("terminal.new_session"))
        new_btn.setObjectName("secondaryBtn")
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.clicked.connect(lambda: self.new_session_requested.emit(self._conn_id))
        bl.addWidget(new_btn)
        end_btn = QPushButton(tr("terminal.end_session"))
        end_btn.setObjectName("dangerBtn")
        end_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        end_btn.clicked.connect(lambda: self.end_session_requested.emit(self._conn_id))
        bl.addWidget(end_btn)
        layout.addWidget(bar)

        self.setCentralWidget(area)
        self.set_app_theme(theme)
        self.resize(980, 620)
        self._restore_geometry()

    @property
    def conn_id(self) -> str:
        return self._conn_id

    # ── panels and tabs ──────────────────────────────────────────────────────

    def add_panel(self, panel: QWidget) -> None:
        self._stack.addWidget(panel)

    def has_panel(self, panel: QWidget) -> bool:
        return self._stack.indexOf(panel) >= 0

    def remove_panel(self, panel: QWidget) -> bool:
        if not self.has_panel(panel):
            return False
        self._stack.removeWidget(panel)
        return True

    def show_panel(self, panel: QWidget) -> None:
        if self.has_panel(panel):
            self._stack.setCurrentWidget(panel)

    def set_tabs(self, keys: list[str], active: str | None) -> None:
        """One button per session, numbered as in the right panel."""
        self._tab_keys = list(keys)
        while self._tab_layout.count() > 1:
            item = self._tab_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for n, key in enumerate(keys, start=1):
            btn = QPushButton(tr("terminal.session_tab").format(n=n))
            btn.setObjectName("terminalTabBtn")
            btn.setCheckable(True)
            btn.setChecked(key == active)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked, k=key: self.tab_requested.emit(self._conn_id, k))
            self._tab_layout.insertWidget(n - 1, btn)
        self._tab_bar.setVisible(len(keys) > 1)

    def session_count(self) -> int:
        return len(self._tab_keys)

    # ── closing ──────────────────────────────────────────────────────────────

    def force_close(self) -> None:
        """Close without asking (its sessions are ended, or the app quits)."""
        self._allow_close = True
        self.close()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_geometry()
        if not self._allow_close:
            # MainWindow asks and ends the sessions; it calls force_close(),
            # whose close() Qt ignores while this close is under way, so
            # the answer is read from _allow_close afterwards.
            self.close_requested.emit(self._conn_id)
        if self._allow_close:
            event.accept()
        else:
            event.ignore()

    # ── size and position, the same for every terminal window ────────────────

    def _restore_geometry(self) -> None:
        from src.config import read_ui_value
        value = read_ui_value(_GEOMETRY_KEY)
        if isinstance(value, str) and value:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(value)))
            except (ValueError, TypeError):
                pass

    def _save_geometry(self) -> None:
        from src.config import write_ui_value
        try:
            write_ui_value(_GEOMETRY_KEY, base64.b64encode(bytes(self.saveGeometry())).decode())
        except OSError:
            pass
