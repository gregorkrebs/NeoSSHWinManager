"""
QWebChannel bridge object exposed to xterm.js for terminal resize signals.
"""

from __future__ import annotations
from PyQt6.QtCore import QObject, QUrl, pyqtSignal, pyqtSlot


def web_url(uri: str) -> QUrl | None:
    """uri as an http(s) address with a host, else None."""
    url = QUrl(uri, QUrl.ParsingMode.StrictMode)
    if url.isValid() and url.scheme().lower() in ("http", "https") and url.host():
        return url
    return None


def shown_address(url: QUrl) -> str:
    """
    The address as it is sent: host names in Punycode, so a look-alike host
    ("pаypal.com" with a Cyrillic а) cannot pass for the real one. Breaks are
    allowed every 60 characters, a long address would widen the dialog.
    """
    text = bytes(url.toEncoded()).decode("ascii", "replace")
    return "\u200b".join(text[i:i + 60] for i in range(0, len(text), 60))


class TerminalWebBridge(QObject):
    """
    Exposed to JavaScript via QWebChannel as 'bridge'.

    xterm.js calls bridge.resize(cols, rows) when the terminal dimensions
    change, bridge.reconnect() when the user presses "Reconnect",
    bridge.openUrl(uri) when an address in the output is clicked,
    bridge.openLink(uri) for a hyperlink (OSC 8), copyText() and
    clipboardText() for copy and paste (the page has no clipboard rights of
    its own) and fontSizeChanged() after Ctrl +/-/0 or Ctrl+wheel.
    """

    reconnect_requested = pyqtSignal()
    font_size_changed = pyqtSignal(int)

    def __init__(self, bridge_server, conn_id: str, parent=None):
        super().__init__(parent)
        self._bridge_server = bridge_server
        self._conn_id = conn_id

    @pyqtSlot(int, int)
    def resize(self, cols: int, rows: int):
        if cols > 0 and rows > 0:
            self._bridge_server.resize_session(self._conn_id, cols, rows)

    @pyqtSlot(str)
    def openUrl(self, uri: str):
        """A link clicked in the terminal: http(s) only, in the default browser."""
        from PyQt6.QtGui import QDesktopServices
        url = web_url(uri)
        if url is not None:
            QDesktopServices.openUrl(url)

    @pyqtSlot(str)
    def openLink(self, uri: str):
        """
        A hyperlink (OSC 8) clicked in the terminal. Unlike a printed address,
        its text can differ from where it leads, so the address is shown first.
        """
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtWidgets import QWidget
        from src.i18n import tr
        from src.ui.dialogs.styled_message_box import StyledMessageBox
        url = web_url(uri)
        if url is None:
            return
        parent = self.parent() if isinstance(self.parent(), QWidget) else None
        if StyledMessageBox.question(
                parent, tr("terminal.open_link.title"),
                tr("terminal.open_link.body").format(url=shown_address(url)),
                yes_text=tr("terminal.open_link.open"), no_text=tr("dialog.cancel")):
            QDesktopServices.openUrl(url)

    @pyqtSlot(str)
    def copyText(self, text: str):
        if text:
            from PyQt6.QtGui import QGuiApplication
            QGuiApplication.clipboard().setText(text)

    @pyqtSlot(result=str)
    def clipboardText(self) -> str:
        from PyQt6.QtGui import QGuiApplication
        return QGuiApplication.clipboard().text() or ""

    @pyqtSlot(int)
    def fontSizeChanged(self, size: int):
        from src.auth_manager import clamp_font_size
        self.font_size_changed.emit(clamp_font_size(size))

    @pyqtSlot()
    def reconnect(self):
        # The page used to send resize(-1, -1) and Python replaced resize()
        # to catch it, but QWebChannel calls the registered slot, so the
        # button did nothing.
        self.reconnect_requested.emit()
