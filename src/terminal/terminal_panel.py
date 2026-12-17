"""
TerminalPanel – QWidget that embeds xterm.js via QWebEngineView.

One panel = one SSH session. The panel is kept alive in MainWindow._terminal_panels
even when the right panel switches to another mode (session persistence).
"""

from __future__ import annotations

import json
import logging
import os
import sys

from PyQt6.QtCore import QSize, QUrl, pyqtSignal
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from src.terminal.web_channel_bridge import TerminalWebBridge

logger = logging.getLogger(__name__)


class TerminalPage(QWebEnginePage):
    """
    The terminal page loads once and never navigates away.

    A file dropped onto the terminal made Chromium open it in place of the
    page: the session could no longer be reached, without a Reconnect button.
    Links go through the bridge to the browser, so no navigation is needed.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loaded = False
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.NavigateOnDropEnabled, False)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame) -> bool:
        # setHtml() arrives as one navigation to a data: URL; nothing after it.
        if is_main_frame and not self._loaded and url.scheme() == "data":
            self._loaded = True
            return True
        logger.debug("TerminalPage: navigation refused: %s", url.scheme())
        return False

def _assets_dir() -> str:
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "assets", "terminal")
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "assets", "terminal",
    )


class TerminalPanel(QWidget):
    """
    Wraps QWebEngineView + QWebChannel to display an xterm.js terminal
    connected to a paramiko SSH session via TerminalBridgeServer.

    Signals:
        reconnect_requested(conn_id): user pressed the Reconnect button in JS.
    """

    reconnect_requested = pyqtSignal(str)
    font_size_changed = pyqtSignal(int)

    def __init__(self, bridge_server, conn_id: str, conn, theme: str = "dark", parent=None,
                 font_size: int = 13):
        super().__init__(parent)
        self._bridge_server = bridge_server
        self._conn_id = conn_id
        self._conn = conn
        self._theme = theme
        self._font_size = font_size

        self._view = QWebEngineView(self)
        self._page = TerminalPage(self._view)
        self._view.setPage(self._page)

        self._channel = QWebChannel(self._page)
        self._bridge = TerminalWebBridge(bridge_server, conn_id, self)
        self._channel.registerObject("bridge", self._bridge)
        self._page.setWebChannel(self._channel)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._view)

        self._bridge.reconnect_requested.connect(
            lambda: self.reconnect_requested.emit(self._conn_id))
        self._bridge.font_size_changed.connect(self._on_font_size_changed)

    @property
    def session_key(self) -> str:
        return self._conn_id

    def _on_font_size_changed(self, size: int) -> None:
        self._font_size = size
        self.font_size_changed.emit(size)

    def set_font_size(self, size: int) -> None:
        """Font size from the app (another terminal or the settings)."""
        if size != self._font_size:
            self._font_size = size
            self._page.runJavaScript(f"if (window.setFontSize) window.setFontSize({int(size)});")

    def insert_text(self, text: str, enter: bool = False) -> None:
        """Type *text* into the session like a paste (a command snippet)."""
        self._page.runJavaScript(
            f"if (window.insertText) window.insertText({json.dumps(text)}, {json.dumps(bool(enter))});")
        self._view.setFocus()

    def load_session(self, token: str):
        """Load the xterm.js page for the given session token."""
        port = self._bridge_server.port
        ws_url = f"ws://127.0.0.1:{port}/ws/{token}"

        from src.ui.theme import THEME_COLORS
        colors = THEME_COLORS.get(self._theme, THEME_COLORS["dark"])
        bg = colors["background"]
        fg = colors["text"]
        accent = colors["accent"]
        surface = colors["surface"]

        html = _build_html(ws_url, bg, fg, accent, surface, self._font_size)
        base_url = QUrl.fromLocalFile(_assets_dir() + "/")
        self._page.setHtml(html, base_url)
        logger.debug("TerminalPanel: loaded for conn %s on port %d", self._conn_id, port)

    def sizeHint(self) -> QSize:
        return QSize(620, 400)

    def is_alive(self) -> bool:
        return self._bridge_server.is_session_alive(self._conn_id)

    def close_session(self):
        """Intentionally close the SSH session without showing the disconnect overlay."""
        self._page.runJavaScript("if (window.closeSession) window.closeSession();")
        self._bridge_server.close_session(self._conn_id)


def _labels() -> str:
    """The texts of search bar and context menu as a JSON object for the page."""
    from src.i18n import tr
    labels = {
        "placeholder": tr("terminal.search.placeholder"),
        "older": tr("terminal.search.older"),
        "newer": tr("terminal.search.newer"),
        "close": tr("terminal.search.close"),
        "none": tr("terminal.search.none"),
        "count": tr("terminal.search.count"),
        "copy": tr("terminal.menu.copy"),
        "paste": tr("terminal.menu.paste"),
        "selectAll": tr("terminal.menu.select_all"),
        "search": tr("terminal.menu.search"),
        "ctrl": tr("terminal.key.ctrl"),
        "shift": tr("terminal.key.shift"),
    }
    # ASCII only and no "</": the object sits inside a <script> element.
    return json.dumps(labels, ensure_ascii=True).replace("</", "<\\/")


def _build_html(ws_url: str, bg: str, fg: str, accent: str, surface: str = "",
                font_size: int = 13) -> str:
    template_path = os.path.join(_assets_dir(), "index.html")
    with open(template_path, "r", encoding="utf-8") as f:
        html = f.read()

    from src.auth_manager import clamp_font_size
    from src.i18n import tr
    html = (
        html
        .replace("{{WS_URL}}", ws_url)
        .replace("{{BG}}", bg)
        .replace("{{SURFACE}}", surface or bg)
        .replace("{{FG}}", fg)
        .replace("{{ACCENT}}", accent)
        .replace("{{MSG_CONNECTING}}", tr("terminal.connecting"))
        .replace("{{MSG_CONNECTED}}", tr("terminal.connected"))
        .replace("{{MSG_DISCONNECTED}}", tr("terminal.disconnected"))
        .replace("{{MSG_RECONNECT}}", tr("terminal.reconnect"))
        .replace("{{LABELS}}", _labels())
        .replace("{{FONT_SIZE}}", str(clamp_font_size(font_size)))
    )
    return html
