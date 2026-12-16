"""
WebSocket side of the terminal bridge (src/terminal/bridge_server.py).

Terminal input travels as binary frames and reaches the shell unchanged;
text frames are control messages only. Up to 1.7.2 input was sent as text
and anything that parsed as JSON with a "type" key was swallowed, so pasting
such JSON into the terminal never reached the server.
"""

import os
import socket
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from websockets.sync.client import connect  # noqa: E402

from src.terminal.bridge_server import TerminalBridgeServer, TerminalSession, _PendingToken  # noqa: E402


class _FakeChannel:
    """Enough of a paramiko channel: select()-able, records what it gets."""

    def __init__(self):
        self._ours, self._theirs = socket.socketpair()
        self.sent = bytearray()
        self.resized = []
        self.closed = False

    def fileno(self):
        return self._ours.fileno()

    def recv(self, n):
        return self._ours.recv(n)

    def send(self, data):
        self.sent.extend(data)
        return len(data)

    def resize_pty(self, width, height):
        self.resized.append((width, height))

    def close(self):
        self.closed = True
        self._ours.close()
        self._theirs.close()


class _FakeClient:
    def close(self):
        pass


@pytest.fixture
def bridge():
    server = TerminalBridgeServer()
    server.start()
    channel = _FakeChannel()
    server._sessions["c#1"] = TerminalSession(conn_id="c#1", client=_FakeClient(), channel=channel)
    server._pending_tokens["tok"] = _PendingToken(conn_id="c#1")
    yield server, channel
    server.stop()


def _until(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_pasted_json_reaches_the_shell(bridge):
    server, channel = bridge
    paste = b'{"type": "service", "name": "web"}\r'
    with connect(f"ws://127.0.0.1:{server.port}/ws/tok") as ws:
        ws.send(paste)
        assert _until(lambda: bytes(channel.sent) == paste)


def test_text_frames_are_control_messages_only(bridge):
    server, channel = bridge
    with connect(f"ws://127.0.0.1:{server.port}/ws/tok") as ws:
        ws.send('{"type": "resize", "cols": 120, "rows": 40}')
        ws.send("ls -la\r")                      # not input: never typed
        ws.send('{"type": "resize", "cols": 99999, "rows": 40}')
        ws.send(b"x")
        assert _until(lambda: bytes(channel.sent) == b"x")
    assert channel.resized == [(120, 40)]
    assert bytes(channel.sent) == b"x"


def test_shell_output_reaches_the_page(bridge):
    server, channel = bridge
    with connect(f"ws://127.0.0.1:{server.port}/ws/tok") as ws:
        channel._theirs.sendall(b"hello")
        assert ws.recv(timeout=5) == b"hello"


def test_token_is_single_use(bridge):
    server, _channel = bridge
    with connect(f"ws://127.0.0.1:{server.port}/ws/tok"):
        pass
    with connect(f"ws://127.0.0.1:{server.port}/ws/tok") as ws:
        with pytest.raises(Exception):
            ws.recv(timeout=5)


def test_page_sends_input_as_binary_frames():
    path = os.path.join(os.path.dirname(__file__), "..", "assets", "terminal", "index.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    assert "encoder.encode(data)" in html
    assert "ws.send(data)" not in html


def test_many_idle_sessions_do_not_starve_a_new_one():
    # Every idle shell held a thread of asyncio's default executor
    # (min(32, CPUs + 4)); the next tab stayed blank.
    from concurrent.futures import ThreadPoolExecutor
    server = TerminalBridgeServer()
    server.start()
    # A tiny default executor makes the old behaviour fail fast.
    server._loop.call_soon_threadsafe(server._loop.set_default_executor,
                                      ThreadPoolExecutor(max_workers=2))
    channels, sockets = [], []
    try:
        for i in range(6):
            ch = _FakeChannel()
            channels.append(ch)
            server._sessions[f"c{i}"] = TerminalSession(conn_id=f"c{i}", client=_FakeClient(),
                                                        channel=ch)
            server._pending_tokens[f"t{i}"] = _PendingToken(conn_id=f"c{i}")
            sockets.append(connect(f"ws://127.0.0.1:{server.port}/ws/t{i}"))
        time.sleep(0.5)                          # all of them idle
        channels[-1]._theirs.sendall(b"prompt$ ")
        assert sockets[-1].recv(timeout=5) == b"prompt$ "
        sockets[-1].send(b"ls\r")                # input still works with busy readers
        assert _until(lambda: bytes(channels[-1].sent) == b"ls\r")
    finally:
        for ws in sockets:
            ws.close()
        server.stop()


def test_large_paste_is_sent_in_pieces_and_links_open_in_the_browser():
    path = os.path.join(os.path.dirname(__file__), "..", "assets", "terminal", "index.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    assert "const CHUNK = 64 * 1024;" in html and "bytes.subarray(i, i + CHUNK)" in html
    assert "bridge.openUrl(uri)" in html


def test_open_url_accepts_web_links_only(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWidgets import QApplication
    from src.terminal.web_channel_bridge import TerminalWebBridge
    app = QApplication.instance() or QApplication([])  # noqa: F841
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    b = TerminalWebBridge(None, "c")
    for uri in ("https://example.org/x", "http://10.0.0.1:8080/", "file:///C:/Windows/system32/calc.exe",
                "javascript:alert(1)", "\\\\attacker\\share", "ms-settings:", "https://"):
        b.openUrl(uri)
    assert opened == ["https://example.org/x", "http://10.0.0.1:8080/"]
