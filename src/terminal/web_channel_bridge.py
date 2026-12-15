"""
QWebChannel bridge object exposed to xterm.js for terminal resize signals.
"""

from __future__ import annotations
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot


class TerminalWebBridge(QObject):
    """
    Exposed to JavaScript via QWebChannel as 'bridge'.

    xterm.js calls bridge.resize(cols, rows) when the terminal dimensions
    change, and bridge.reconnect() when the user presses "Reconnect".
    """

    reconnect_requested = pyqtSignal()

    def __init__(self, bridge_server, conn_id: str, parent=None):
        super().__init__(parent)
        self._bridge_server = bridge_server
        self._conn_id = conn_id

    @pyqtSlot(int, int)
    def resize(self, cols: int, rows: int):
        if cols > 0 and rows > 0:
            self._bridge_server.resize_session(self._conn_id, cols, rows)

    @pyqtSlot()
    def reconnect(self):
        # The page used to send resize(-1, -1) and Python replaced resize()
        # to catch it, but QWebChannel calls the registered slot, so the
        # button did nothing.
        self.reconnect_requested.emit()
