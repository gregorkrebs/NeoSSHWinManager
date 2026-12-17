"""
worker.py – Asynchronous workers for background tasks.
"""

from PyQt6.QtCore import QThread, pyqtSignal
from src.sshfs_controller import SSHFSController, MountResult
from src.config import Connection


class MountWorker(QThread):
    """
    Worker thread to handle mount operations without blocking the UI.
    """
    finished = pyqtSignal(str, MountResult)  # conn_id, result

    def __init__(self, conn: Connection, controller: SSHFSController,
                 disable_cache: bool = False, ignore_config: bool = False,
                 reconnect: bool = True):
        super().__init__()
        self.conn = conn
        self.controller = controller
        self.disable_cache = disable_cache
        self.ignore_config = ignore_config
        self.reconnect = reconnect

    def run(self):
        try:
            result = self.controller.mount(
                self.conn, disable_cache=self.disable_cache,
                ignore_config=self.ignore_config, reconnect=self.reconnect,
            )
            self.finished.emit(self.conn.id, result)
        except Exception as e:
            self.finished.emit(self.conn.id, MountResult(False, f"Thread Error: {str(e)}"))


class UnmountWorker(QThread):
    """
    Worker thread to handle unmount operations without blocking the UI.
    """
    finished = pyqtSignal(str, MountResult)  # conn_id, result

    def __init__(self, conn_id: str, drive_letter: str, controller: SSHFSController):
        super().__init__()
        self.conn_id = conn_id
        self.drive_letter = drive_letter
        self.controller = controller

    def run(self):
        try:
            result = self.controller.unmount(self.drive_letter)
            self.finished.emit(self.conn_id, result)
        except Exception as e:
            self.finished.emit(self.conn_id, MountResult(False, f"Thread Error: {str(e)}"))


class TerminalConnectWorker(QThread):
    """
    Worker thread to establish the SSH session behind an embedded xterm.js
    terminal tab without blocking the UI. paramiko's connect() only bounds
    the TCP/banner phase with its `timeout` argument — the auth phase can
    still block for its own auth_timeout (default 30 s), which previously
    froze the whole window since bridge_server.create_session_token() was
    called directly on the Qt main thread.
    """
    finished = pyqtSignal(str, object)  # session_key, token (str) or None

    def __init__(self, bridge_server, session_key: str, conn, initial_input: str | None = None):
        super().__init__()
        self.bridge_server = bridge_server
        self.session_key = session_key
        self.conn = conn
        self.initial_input = initial_input

    def run(self):
        try:
            token = self.bridge_server.create_session_token(self.session_key, self.conn)
            if token and self.initial_input:
                self._send_initial_input()
        except Exception:
            token = None
        self.finished.emit(self.session_key, token)

    def _send_initial_input(self) -> None:
        """
        Type initial_input (e.g. a cd into the file browser's folder) into the
        new shell. The channel is already non-blocking, so send in a short
        retry loop; the shell reads it once its prompt is up. Never raises: a
        terminal without the cd is still a working terminal.
        """
        import socket
        import time
        session = getattr(self.bridge_server, "_sessions", {}).get(self.session_key)
        channel = getattr(session, "channel", None)
        if channel is None:
            return
        data = self.initial_input.encode("utf-8")
        deadline = time.monotonic() + 3.0
        while data and time.monotonic() < deadline:
            try:
                sent = channel.send(data)
                data = data[sent:]
            except socket.timeout:
                time.sleep(0.05)
            except Exception:
                return


class CallWorker(QThread):
    """Runs fn() in a thread; done(result, error) on the main thread, one of them None."""
    done = pyqtSignal(object, object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            result = self._fn()
        except Exception as e:                    # handed to the caller, shown there
            self.done.emit(None, e)
            return
        self.done.emit(result, None)
