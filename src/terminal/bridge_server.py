"""
WebSocket ↔ Paramiko SSH bridge server for the integrated xterm.js terminal.

Security properties:
- SSH passwords are used only inside paramiko.SSHClient.connect() and wiped afterward.
- The WebSocket carries only raw terminal I/O (stdin/stdout/stderr); no credentials ever.
- Session tokens are UUID4, single-use: consumed on first WebSocket connection.
- Server binds exclusively to 127.0.0.1 on an OS-assigned ephemeral port.
- Host keys are checked inside the handshake (HostKeyVerifier): unknown keys are
  shown to the user with the fingerprint of the key actually presented.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    import paramiko

# Maximum WebSocket message size: 256 KB
_MAX_WS_MSG_BYTES = 256 * 1024

# Pending tokens expire after 60 seconds if never consumed by a WebSocket connection
_TOKEN_EXPIRY_SEC = 60.0


@dataclass
class TerminalSession:
    conn_id: str
    client: "paramiko.SSHClient"
    channel: "paramiko.Channel"
    websocket: object | None = None
    forwarder_task: asyncio.Task | None = None


@dataclass
class _PendingToken:
    conn_id: str
    created_at: float = field(default_factory=time.monotonic)


class TerminalBridgeServer:
    """
    Runs an asyncio websockets server in a daemon thread.

    Call start() once after creation, stop() on application exit.
    All public methods that create/close sessions are called from the Qt main thread
    and schedule coroutines into self._loop.
    """

    def __init__(self):
        self._sessions: dict[str, TerminalSession] = {}
        self._pending_tokens: dict[str, _PendingToken] = {}  # token → _PendingToken
        self._port: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server = None

        # Qt signal-compatible callback for TOFU host-key dialog.
        # Set by MainWindow: callable(host, port, fingerprint) → bool (accepted)
        self.host_key_verify_callback: object | None = None
        # session key -> why create_session_token() returned None, for the
        # cases the user has to know about (a changed or declined host key).
        self._connect_errors: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        self._loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _run():
            asyncio.set_event_loop(self._loop)
            self._loop.run_until_complete(self._serve(ready))
            self._loop.run_forever()

        self._thread = threading.Thread(target=_run, daemon=True, name="TerminalBridge")
        self._thread.start()
        ready.wait(timeout=10)

    def stop(self):
        if self._loop is None:
            return
        # Close SSH channels synchronously first so _recv_channel executor
        # threads unblock (select timeout is 0.2 s) before the loop stops.
        for session in list(self._sessions.values()):
            try:
                session.channel.close()
            except Exception:
                pass
            try:
                session.client.close()
            except Exception:
                pass
        self._sessions.clear()
        self._loop.call_soon_threadsafe(self._loop.stop)

    @property
    def port(self) -> int:
        return self._port

    # ------------------------------------------------------------------
    # Session management (called from Qt main thread)
    # ------------------------------------------------------------------

    def create_session_token(self, conn_id: str, conn) -> str | None:
        """
        Opens an SSH connection using conn's credentials and returns a single-use
        WebSocket token. Returns None on connection failure.

        conn is a Connection dataclass with fields:
          host, port, user (ssh_user), auth_method, password, key_path, putty_key_path
        """
        import paramiko

        host = conn.host or ""
        port = int(conn.port or 22)
        user = getattr(conn, "user", "") or getattr(conn, "ssh_user", "") or ""
        auth_method = getattr(conn, "auth_method", "password")
        password = getattr(conn, "password", "") or ""
        key_path = getattr(conn, "key_path", "") or ""

        from src.i18n import tr
        from src.sftp_client import (
            HostKeyChanged, HostKeyRejected, HostKeyVerifier, SftpClientError, load_putty_key,
        )
        from src.ui.host_key_utils import default_known_hosts

        self._connect_errors.pop(conn_id, None)

        # The key is checked inside the handshake: the fingerprint the user is
        # asked about is the key this very connection presented, and that is
        # the key that gets saved.
        verifier = HostKeyVerifier(host, port, default_known_hosts(),
                                   self.host_key_verify_callback)
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(verifier)
        common = dict(port=port, username=user, timeout=15,
                      transport_factory=verifier.transport_factory)

        try:
            if auth_method == "key" and key_path:
                client.connect(host, key_filename=key_path, **common)
            elif auth_method == "key" and getattr(conn, "putty_key_path", ""):
                # paramiko reads no .ppk files: src/ppk.py converts the key.
                client.connect(host, pkey=load_putty_key(conn.putty_key_path), **common)
            elif auth_method in ("password", "ask") and password:
                client.connect(host, password=password, **common)
            else:
                logger.error("Terminal: unsupported auth_method=%s or missing credentials", auth_method)
                client.close()
                return None
        except (HostKeyRejected, HostKeyChanged) as e:
            logger.warning("Terminal: host key not trusted for %s:%d – %s", host, port, e)
            self._connect_errors[conn_id] = (
                tr("fb.hostkey.changed", host=e.host, fingerprint=e.fingerprint, path=e.known_hosts)
                if isinstance(e, HostKeyChanged)
                else tr("fb.hostkey.rejected", host=e.host, fingerprint=e.fingerprint))
            client.close()
            return None
        except SftpClientError as e:           # a .ppk that cannot be used
            logger.error("Terminal: %s", e)
            self._connect_errors[conn_id] = str(e)
            client.close()
            return None
        except paramiko.AuthenticationException as e:
            logger.error("Terminal: authentication failed for %s@%s:%d – %s", user, host, port, e)
            client.close()
            return None
        except Exception as e:
            logger.error("Terminal: SSH connect error for %s:%d – %s", host, port, e)
            client.close()
            return None
        finally:
            password = ""

        try:
            channel = client.invoke_shell(term="xterm-256color", width=80, height=24)
            channel.setblocking(False)
        except Exception as e:
            logger.error("Terminal: could not open a shell on %s:%d – %s", host, port, e)
            client.close()
            return None

        # Keepalive every 30 s — prevents server-side idle disconnect regardless of data flow
        transport = client.get_transport()
        if transport:
            transport.set_keepalive(30)

        session = TerminalSession(conn_id=conn_id, client=client, channel=channel)
        self._sessions[conn_id] = session

        token = str(uuid.uuid4())
        self._pending_tokens[token] = _PendingToken(conn_id=conn_id)
        logger.debug("Terminal: session created for %s, token %s", conn_id, token[:8] + "…")
        return token

    def take_connect_error(self, conn_id: str) -> str:
        """Why the last create_session_token(conn_id) failed ("" = no details), once."""
        return self._connect_errors.pop(conn_id, "")

    def close_session(self, conn_id: str):
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._close_session_async(conn_id), loop=self._loop)
            )

    def resize_session(self, conn_id: str, cols: int, rows: int):
        session = self._sessions.get(conn_id)
        if session and session.channel and not session.channel.closed:
            try:
                session.channel.resize_pty(width=cols, height=rows)
            except Exception as e:
                logger.debug("Terminal: resize error for %s: %s", conn_id, e)

    def is_session_alive(self, conn_id: str) -> bool:
        session = self._sessions.get(conn_id)
        if session is None:
            return False
        return not session.channel.closed


    # ------------------------------------------------------------------
    # Internal asyncio coroutines
    # ------------------------------------------------------------------

    async def _serve(self, ready_event: threading.Event):
        # The asyncio implementation (websockets >= 13); the legacy
        # (websocket, path) handler API is gone in websockets 14.
        from websockets.asyncio.server import serve

        server = await serve(
            self._ws_handler,
            "127.0.0.1",
            0,
            max_size=_MAX_WS_MSG_BYTES,
            ping_interval=30,
            # No timeout: while a paste waits for the shell, the connection is
            # not read, the answer to a ping is not seen either, and the
            # session was closed. A web view that is gone closes its socket.
            ping_timeout=None,
        )
        self._server = server
        self._port = server.sockets[0].getsockname()[1]
        logger.info("Terminal bridge listening on 127.0.0.1:%d", self._port)
        ready_event.set()
        # Start periodic cleanup of expired pending tokens
        asyncio.ensure_future(self._cleanup_expired_tokens())

    async def _cleanup_expired_tokens(self):
        """Periodically remove pending tokens that were never consumed, closing
        the associated SSH connection to avoid resource leaks."""
        while True:
            await asyncio.sleep(30)
            now = time.monotonic()
            expired = [
                token for token, pt in list(self._pending_tokens.items())
                if now - pt.created_at > _TOKEN_EXPIRY_SEC
            ]
            for token in expired:
                pt = self._pending_tokens.pop(token, None)
                if pt:
                    logger.info("Terminal: expiring unused token for conn_id=%s", pt.conn_id)
                    await self._close_session_async(pt.conn_id)

    async def _ws_handler(self, websocket):
        # Extract token from path: /ws/{token}
        path = websocket.request.path if websocket.request else ""
        parts = path.strip("/").split("/")
        if len(parts) != 2 or parts[0] != "ws":
            await websocket.close(1008, "Invalid path")
            return

        token = parts[1]
        pending = self._pending_tokens.pop(token, None)
        if pending is None:
            logger.warning("Terminal: unknown or already-used token %s", token[:8] + "…")
            await websocket.close(1008, "Invalid token")
            return
        # Check token has not expired (belt-and-suspenders alongside cleanup task)
        if time.monotonic() - pending.created_at > _TOKEN_EXPIRY_SEC:
            logger.warning("Terminal: expired token rejected for conn_id=%s", pending.conn_id)
            await self._close_session_async(pending.conn_id)     # nobody can use it any more
            await websocket.close(1008, "Token expired")
            return
        conn_id = pending.conn_id

        session = self._sessions.get(conn_id)
        if session is None:
            await websocket.close(1011, "Session not found")
            return

        session.websocket = websocket
        logger.debug("Terminal: WebSocket connected for %s", conn_id)

        # Start SSH→WS forwarder
        forwarder = asyncio.ensure_future(self._ssh_to_ws(session))
        session.forwarder_task = forwarder

        try:
            # WS→SSH. Keystrokes and pasted text arrive as binary frames and go
            # to the shell unchanged; text frames are control messages only.
            # (Up to 1.7.2 a text frame that parsed as JSON with a "type" key
            # was swallowed, so pasting such JSON never reached the shell.)
            async for message in websocket:
                if session.channel.closed:
                    break
                if isinstance(message, str):
                    self._handle_control(conn_id, message)
                    continue
                try:
                    if not await self._send_to_shell(session.channel, websocket, message):
                        break
                except Exception as e:
                    logger.debug("Terminal: WS→SSH send error: %s", e)
                    break
        except Exception as e:
            logger.debug("Terminal: WebSocket receive error: %s", e)
        finally:
            forwarder.cancel()
            logger.debug("Terminal: WebSocket disconnected for %s", conn_id)

    @staticmethod
    async def _send_to_shell(channel, websocket, data: bytes) -> bool:
        """
        Send input to the shell; False once the session or the tab is closed.

        The channel does not block: while the SSH window is full (a program
        that does not read its input yet), send() raises socket.timeout.
        sendall() passed that on after part of the data, and a large paste
        ended the session. Here the rest waits until the program reads again.

        In a worker thread all the same: during a key exchange send() waits,
        which would stop every session.
        """
        from websockets.protocol import State
        loop = asyncio.get_running_loop()
        done, pause = 0, 0.01
        while done < len(data):
            if channel.closed or websocket.state is not State.OPEN:
                return False
            try:
                sent = await loop.run_in_executor(None, channel.send, data[done:done + 65536])
            except TimeoutError:                # socket.timeout: the window is full
                await asyncio.sleep(pause)
                pause = min(pause * 2, 0.25)
                continue
            if sent <= 0:                       # paramiko: the channel is closed
                return False
            done += sent
            pause = 0.01
        return True

    def _handle_control(self, conn_id: str, message: str) -> None:
        """A control message from xterm.js, e.g. {"type": "resize", ...}."""
        try:
            ctrl = json.loads(message)
        except ValueError:
            return
        if not isinstance(ctrl, dict) or ctrl.get("type") != "resize":
            return
        try:
            cols, rows = int(ctrl.get("cols", 0)), int(ctrl.get("rows", 0))
        except (TypeError, ValueError):
            return
        if 0 < cols <= 1000 and 0 < rows <= 1000:
            self.resize_session(conn_id, cols, rows)

    async def _ssh_to_ws(self, session: TerminalSession):
        """
        Forward the shell's output to the WebSocket.

        Every session reads in a thread of its own. Up to 1.8.0 the reads ran
        in asyncio's default executor (min(32, CPUs + 4) threads), and an
        idle shell held its thread for good: with more terminal tabs than
        that, new tabs stayed blank until another session printed something.
        """
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        # At most 64 chunks in flight: a slow WebSocket holds the reader back
        # instead of piling up output in memory.
        slots = threading.Semaphore(64)
        stop = threading.Event()

        def reader() -> None:
            while True:
                data = self._recv_channel(session.channel, stop)
                while not slots.acquire(timeout=0.5):
                    if stop.is_set():
                        return
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, data)
                except RuntimeError:            # the loop is gone
                    return
                if data is None:
                    return

        threading.Thread(target=reader, daemon=True,
                         name=f"terminal-reader-{session.conn_id}").start()
        try:
            while True:
                data = await queue.get()
                slots.release()
                if data is None:
                    break
                if session.websocket:
                    try:
                        await session.websocket.send(data)
                    except Exception:
                        break
        finally:
            stop.set()
        # The shell has ended (exit, server or network gone). Close the socket
        # after its last output, so the page shows "Session closed" and
        # "Reconnect" at once. Up to 1.8.0 nothing closed it: the terminal
        # looked frozen until the next key press.
        if session.websocket is not None:
            try:
                await session.websocket.close(1000, "Session ended")
            except Exception:
                pass

    @staticmethod
    def _recv_channel(channel, stop: threading.Event | None = None) -> bytes | None:
        import select
        while True:
            if stop is not None and stop.is_set():
                return None
            # Closed does not mean read: what the server sent last (why it
            # ends the session, "exit" output) is still in the buffer.
            if channel.closed and not channel.recv_ready():
                return None
            r, _, _ = select.select([channel], [], [], 0.2)
            if r:
                try:
                    data = channel.recv(4096)
                    return data if data else None
                except Exception:
                    return None

    async def _close_session_async(self, conn_id: str):
        # An unused token of this session would expire later and then close
        # whatever session has the key by that time.
        for token, pending in list(self._pending_tokens.items()):
            if pending.conn_id == conn_id:
                self._pending_tokens.pop(token, None)
        session = self._sessions.pop(conn_id, None)
        if session is None:
            return
        if session.forwarder_task:
            session.forwarder_task.cancel()
        try:
            session.channel.close()
        except Exception:
            pass
        try:
            session.client.close()
        except Exception:
            pass
        logger.debug("Terminal: session %s closed", conn_id)
