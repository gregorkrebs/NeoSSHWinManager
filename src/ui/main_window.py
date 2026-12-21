"""
main_window.py – The primary application window for NEO SSH-Win Manager.
"""

from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QLabel, QPushButton, QScrollArea,
    QApplication, QSystemTrayIcon, QDialog,
    QLineEdit, QSpinBox, QComboBox, QCheckBox, QFrame,
    QFileDialog, QRadioButton, QDialogButtonBox, QMenu,
    QSplitter, QSplitterHandle, QSizePolicy, QStackedWidget, QGridLayout
)
from PyQt6.QtGui import QFont, QFontMetrics, QIcon, QPainter, QPixmap, QColor, QPen, QBrush, QShortcut, QKeySequence
from PyQt6.QtCore import Qt, QTimer, pyqtSlot, QSize, pyqtSignal, QRectF, QEvent
import os
import sys
from PyQt6 import sip
import ctypes
import ctypes.wintypes
import json
import subprocess
from urllib.parse import quote

from src.auth_manager import Session, UserConnectionManager
from src.sshfs_controller import SSHFSController, _is_safe_label
from src.ssh_args import is_valid_host
from src.config import (
    Connection, AppSettings, PROTOCOL_FTP, PROTOCOL_FTPS, PROTOCOL_SFTP,
    default_port,
)
from src.ui.connection_card import ConnectionCard
from src.ui.system_tray import SystemTray
from src.ui.debug_window import DebugWindow
from src.app_logger import logger
from src.ui.worker import MountWorker, UnmountWorker, TerminalConnectWorker
from src.ui.dialogs.styled_message_box import StyledInputDialog, StyledMessageBox
from src.ui.frameless_dialog import FramelessDialog
from src.ui.frameless_window import FramelessMainWindow
from src.ui.icons import icon as svg_icon, pixmap as svg_pixmap, pixmap_with_text as svg_pixmap_text
from src.ui.node_network import NodeFieldBackdrop, set_background_enabled
from src.help_links import CONNECTION_FORM, open_help
from src.tips import TipContext, pick_tip
from src.ui.theme import (
    DEFAULT_ACCENT, accent_tone, current_accent, current_accent_text, dark_tone, is_light,
    normalize_hex, text_on_accent,
)
from src.ui.widgets.no_wheel import NoWheelComboBox, NoWheelSpinBox
from src.ui.widgets.stepper import Stepper
from src.i18n import tr, current_language, available_languages, set_language, is_rtl, LANGUAGE_NAMES
from src.channel import display_name
from src.ui.plain_label import PlainLabel
from src.utils.system_programs import system_program
from PyQt6.QtCore import QThread


def _apply_layout_direction() -> None:
    """Mirror the UI for right-to-left languages (Arabic)."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is not None:
        app.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight
        )

# Right-panel mode constants
_PANEL_NONE     = "none"
_PANEL_INFO     = "info"
_PANEL_SYSINFO  = "sysinfo"
_PANEL_EDIT     = "edit"
_PANEL_SETTINGS = "settings"
_PANEL_ADD      = "add"
_PANEL_USERS    = "users"
_PANEL_PROFILE  = "profile"
_PANEL_TERMINAL = "terminal"
_PANEL_CLI_HISTORY = "cli_history"
_PANEL_FILES    = "files"         # the file browser page

# Sidebar icon of the file browser: the host panel's folder with "FTP" in it.
_SB_FILES_ICON = "folder-ftp"
_SB_FILES_ICON_SIZE = 22

try:
    with open(os.path.join(os.path.dirname(__file__), "..", "version.txt"), "r", encoding="utf-8") as f:
        APP_VERSION = f.read().strip()
except Exception:
    APP_VERSION = "?"

# Height of the header rows on both sides of the splitter: 52 px
# (#connectionsHeader and #rightPanelHeader in the stylesheet) plus their
# 1 px bottom border.
_HEADER_HEIGHT = 53


class _PillHandle(QSplitterHandle):
    """Splitter handle that paints a centred pill indicator. A band at the
    top carries the header row across, so the two headers read as one bar
    instead of showing the window colour in the gap between them."""
    def __init__(self, orientation, parent):
        super().__init__(orientation, parent)
        self._band = QWidget(self)
        self._band.setObjectName("splitterHeaderBand")
        self._band.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._band.setGeometry(0, 0, self.width(), _HEADER_HEIGHT)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        pill_w, pill_h = 4, 36
        x = (w - pill_w) // 2
        y = (h - pill_h) // 2
        pill = QColor(accent_tone("#00b4d8"))
        pill.setAlpha(55)
        painter.setPen(QPen(QColor(0, 0, 0, 0)))
        painter.setBrush(QBrush(pill))
        painter.drawRoundedRect(x, y, pill_w, pill_h, pill_w, pill_w)
        painter.end()


class _FilterLineEdit(QLineEdit):
    """The connection filter field. Esc belongs to it rather than to the
    window's Esc shortcut, and is reported through escape_pressed."""
    escape_pressed = pyqtSignal()

    def event(self, e):  # noqa: D401
        if e.type() == QEvent.Type.ShortcutOverride and e.key() == Qt.Key.Key_Escape:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        super().keyPressEvent(e)


class _PillSplitter(QSplitter):
    """QSplitter that uses _PillHandle for its divider."""
    def createHandle(self) -> QSplitterHandle:  # noqa: N802
        return _PillHandle(self.orientation(), self)


class _TemplateDropdown(QFrame):
    """
    Popup panel listing available templates.
    Each row shows the template host/name plus a trash button to delete it.
    Emits template_selected(Connection) or template_deleted(str conn_id).
    """
    template_selected = pyqtSignal(object)  # Connection
    template_deleted  = pyqtSignal(str)     # conn_id

    def __init__(self, templates: list, theme: str, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("templateDropdownFrame")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._build(templates, theme)

    def _build(self, templates: list, theme: str):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(2)
        for conn in templates:
            label_text = conn.name or conn.host
            row_w = QWidget()
            row_w.setObjectName("templateDropdownRow")
            row_w.setCursor(Qt.CursorShape.PointingHandCursor)
            hl = QHBoxLayout(row_w)
            hl.setContentsMargins(8, 6, 6, 6)
            hl.setSpacing(6)

            lbl = PlainLabel(label_text)
            lbl.setObjectName("templateDropdownLabel")
            lbl.setCursor(Qt.CursorShape.PointingHandCursor)
            hl.addWidget(lbl, stretch=1)

            trash_btn = QPushButton()
            trash_btn.setObjectName("rpHeaderBtn")
            trash_btn.setFixedSize(QSize(28, 28))
            trash_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            trash_btn.setToolTip(tr("addedit.template.delete.title"))
            from src.ui.icons import icon as svg_icon
            trash_btn.setIcon(svg_icon("trash", "#ef4444", 13))
            trash_btn.setIconSize(QSize(13, 13))

            _conn = conn  # capture for closure
            trash_btn.clicked.connect(lambda _checked, c=_conn: self._on_delete(c))
            lbl.mousePressEvent = lambda ev, c=_conn: self._on_select(c)

            hl.addWidget(trash_btn)
            outer.addWidget(row_w)

    def _on_select(self, conn):
        self.hide()
        self.template_selected.emit(conn)

    def _on_delete(self, conn):
        self.hide()
        self.template_deleted.emit(conn.id)

    def showEvent(self, event):
        super().showEvent(event)
        if self.parent():
            parent = self.parent()
            self.setFixedWidth(max(parent.width(), 200))


class _AuthMethodDialog(FramelessDialog):
    """Frameless auth chooser for password vs. key login."""

    def __init__(self, parent, conn_name: str, *, has_key: bool, prefer_key: bool):
        super().__init__(parent)
        self.setModal(True)
        self.setObjectName("dialogSurface")
        self.setWindowTitle(tr("addedit.auth.ask.title"))
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self._fdlg_content)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        prompt = PlainLabel(tr("addedit.auth.ask.prompt", name=conn_name))
        prompt.setWordWrap(True)
        layout.addWidget(prompt)

        self._rb_pw = QRadioButton(tr("addedit.auth.password"))
        self._rb_key = QRadioButton(tr("addedit.auth.key"))
        self._rb_key.setEnabled(has_key)

        if has_key and prefer_key:
            self._rb_key.setChecked(True)
        else:
            self._rb_pw.setChecked(True)

        layout.addWidget(self._rb_pw)
        layout.addWidget(self._rb_key)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)

        ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setObjectName("primaryBtn")
        cancel_btn = btns.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setObjectName("secondaryBtn")

        layout.addWidget(btns)

    def selected_auth_method(self) -> str:
        return "password" if self._rb_pw.isChecked() else "key"


class _BrowserHosts:
    """The file browser's view of the saved connections ("Connect" menu)."""

    def __init__(self, window: "MainWindow") -> None:
        self._window = window

    def connections(self) -> list:
        return self._window._mgr.get_connections()        # no templates, list order

    def prepare(self, conn_id: str):
        """The connection with credentials (may ask for a password), or None."""
        window = self._window
        conn = window._mgr.get_by_id(conn_id)
        if conn is None:
            return None
        return window._prepare_auth(conn, parent=window)


class MainWindow(FramelessMainWindow):

    def __init__(self):
        super().__init__()
        self._user = Session.current()
        self._mgr = UserConnectionManager(self._user)
        # Ensure UI language is always initialized from persisted user settings,
        # even when MainWindow is launched outside the main.py startup path.
        try:
            set_language(self._mgr.get_settings().language)
            _apply_layout_direction()
        except Exception:
            pass
        from src.ui.theme import set_current_accent
        _s = self._mgr.get_settings()
        set_current_accent(getattr(_s, "accent_color", ""), getattr(_s, "accent_text_color", ""))
        set_background_enabled(getattr(_s, "background_network", True))
        # (theme, accent) the widgets were last painted in, see _apply_settings_object()
        self._applied_look = (_s.theme or "dark", current_accent(),
                              bool(getattr(_s, "allow_shared_drive_letters", False)))
        self._controller = SSHFSController()
        self._cards: dict[str, ConnectionCard] = {}
        self._selected_id: str | None = None
        self._workers: dict[str, QThread] = {}
        self._delete_after_unmount: set[str] = set()  # hosts to delete once disconnected
        self._terminal_connect_workers: dict[str, TerminalConnectWorker] = {}
        self._terminal_pending_conn: dict[str, object] = {}
        self._terminal_connecting: set[str] = set()  # conn_ids with a connect in flight
        self._terminal_replaces: dict[str, str] = {}  # new session key → tab it takes over (reconnect)
        self._terminal_targets: dict[str, str] = {}   # connecting session key → "panel" | "window"
        self._terminal_windows: dict[str, object] = {}  # conn_id → TerminalWindow
        self._file_browser = None               # the file browser page (all hosts), built on first use
        self._fb_settings = None                # its settings (see _file_browser_settings())
        self._panel_mode: str = _PANEL_NONE
        self._panel_conn_id: str | None = None   # which connection the panel belongs to
        self._ef_initial_snapshot: dict | None = None
        self._settings_initial_snapshot: dict | None = None
        self._leave_guard_active = False
        self._saving_in_progress = False
        self._shortcuts: list[QShortcut] = []
        self._tip_history: list[str] = []      # ids of the tips shown, oldest first
        self._explicit_quit = False
        
        # Debug mode settings

        # Integrated terminal (xterm.js)
        self._bridge_server = None
        # Asks host-key questions for worker threads (terminal connect, SSHFS
        # mount) on the main thread; also used by confirm_host_key().
        from src.filebrowser.threads import MainThreadInvoker
        from src.ui.host_key_utils import set_host_key_prompt
        self._terminal_invoker = MainThreadInvoker(self)
        set_host_key_prompt(self._terminal_tofu_callback)
        self._terminal_panels: dict[str, object] = {}       # session_key → TerminalPanel
        self._terminal_conn_tabs: dict[str, list] = {}       # conn_id → [session_key, ...]
        self._terminal_active_tab: dict[str, str] = {}       # conn_id → active session_key
        self._terminal_session_counter: dict[str, int] = {}  # conn_id → next session index

        self.setObjectName("MainWindow")
        self.setWindowTitle(display_name() + " v" + APP_VERSION)
        self.setMinimumSize(820, 520)
        self.resize(1100, 640)

        def get_resource_path(relative_path):
            import sys
            if hasattr(sys, '_MEIPASS'):
                return os.path.join(sys._MEIPASS, relative_path)
            return os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                relative_path
            )

        for icon_file in ("app_icon.ico", "app_icon.png"):
            icon_path = get_resource_path(os.path.join("assets", icon_file))
            if os.path.exists(icon_path):
                self.setWindowIcon(QIcon(icon_path))
                break

        self._build_ui()
        self._setup_tray()
        self._refresh_list()
        self._apply_debug_mode()
        self._setup_ipc()
        QTimer.singleShot(0, self._start_terminal_bridge)

        # Setup keyboard shortcut for debug mode toggle (F2)
        debug_shortcut = QShortcut(QKeySequence("F2"), self)
        debug_shortcut.activated.connect(self._debug_widget_under_mouse)
        self._shortcuts.append(debug_shortcut)
        self._install_shortcuts()

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_mount_states)
        self._poll_timer.start(self._mgr.get_settings().check_interval_seconds * 1000)

        # Host keys that NEO SSHFS-Win refused for \\sshfs drives (see _check_hostkey_requests)
        from src import neo_hostkeys
        self._hostkey_folder = neo_hostkeys.request_folder()
        self._hostkey_stamp = None
        self._hostkey_seen: set = set()
        self._hostkey_worker = None
        self._hostkey_asking = False
        QTimer.singleShot(3000, self._check_hostkey_requests)

        self._check_prerequisites()
        QTimer.singleShot(2000, self._auto_reconnect_mounts)
        QTimer.singleShot(0, lambda: self._apply_titlebar_color(self._mgr.get_settings().theme or "dark"))
        QTimer.singleShot(0, lambda: self._update_header_btn_icons(self._mgr.get_settings().theme or "dark"))

        import src.app_logger as _log_mod
        _em = _log_mod.log_emitter
        if _em is not None:
            _em.new_record.connect(self._on_log_record_for_status)

        logger.info("NEO SSH-Win Manager gestartet.")

    # ------------------------------------------------------------------
    # CLI Access / IPC
    # ------------------------------------------------------------------

    def _setup_ipc(self):
        import threading
        from src.ipc_security import pipe_name
        self._ipc_pipe_name = pipe_name()
        self._ipc_running = True
        self._ipc_thread = threading.Thread(target=self._ipc_listener, daemon=True)
        self._ipc_thread.start()

    def _ipc_listener(self):
        import time

        # SECURITY FIX (FINDING-01): Rate limiting state — tracked per connecting PID.
        # Max 10 failed/invalid requests per PID per 60-second window.
        _ipc_rate: dict = {}   # pid → {"count": int, "window_start": float}
        _IPC_MAX_FAILS = 10
        _IPC_WINDOW_SEC = 60.0

        def _check_rate(pid: int) -> bool:
            """Return True if this PID is within the allowed request rate."""
            now = time.monotonic()
            entry = _ipc_rate.get(pid, {"count": 0, "window_start": now})
            if now - entry["window_start"] > _IPC_WINDOW_SEC:
                entry = {"count": 0, "window_start": now}
            entry["count"] += 1
            _ipc_rate[pid] = entry
            return entry["count"] <= _IPC_MAX_FAILS

        def _read_full_message(pipe_handle):
            """Reads one complete message from a message-mode pipe.

            A single ReadFile call with a fixed buffer silently mangles any
            message larger than that buffer (Win32 message-mode pipes signal
            this via ReadFile returning False with ERROR_MORE_DATA, not via
            an error the JSON parser would explain) — the caller would just
            see a truncated payload fail to parse, with no request ever
            handled. cli_log entries carry command output and can exceed the
            old fixed 64KB assumption, so this loops until the message is
            fully drained. Returns None on a genuine read failure.
            """
            ERROR_MORE_DATA = 234
            MAX_MESSAGE_BYTES = 2 * 1024 * 1024  # Sicherheitsnetz gegen Endlos-Clients
            chunk = ctypes.create_string_buffer(65536)
            read = ctypes.wintypes.DWORD()
            data = bytearray()
            while True:
                ok = ctypes.windll.kernel32.ReadFile(pipe_handle, chunk, 65536, ctypes.byref(read), None)
                data.extend(chunk.raw[:read.value])
                if ok:
                    return bytes(data)
                if ctypes.windll.kernel32.GetLastError() != ERROR_MORE_DATA:
                    return None
                if len(data) > MAX_MESSAGE_BYTES:
                    return None

        from src import ipc_security

        # Owner-only DACL, built once: the pipe carries SSH passwords. Without
        # it there is no IPC at all — the default DACL is not good enough.
        try:
            sa = ipc_security.owner_only_security_attributes()
        except Exception as e:
            logger.error(f"IPC: Sicherheitsbeschreibung fehlgeschlagen: {e}")
            sa = None
        if sa is None:
            logger.error("IPC: Pipe wird nicht angelegt (keine Owner-only-DACL) — CLI-Zugriff deaktiviert.")
            return

        # Every instance must be ours: one request is served at a time and its
        # instance is closed before the next one is created, so each new
        # instance is the first of its name. If another process took the name
        # in between, we do not join its pipe (ERROR_ACCESS_DENIED) and keep
        # retrying until it is gone. Up to 1.8.1 only the very first instance
        # had FILE_FLAG_FIRST_PIPE_INSTANCE.
        squat_logged = False
        while self._ipc_running:
            try:
                open_mode = ipc_security.SERVER_OPEN_MODE | ipc_security.FILE_FLAG_FIRST_PIPE_INSTANCE
                pipe = ctypes.windll.kernel32.CreateNamedPipeW(
                    self._ipc_pipe_name, open_mode, ipc_security.SERVER_PIPE_MODE,
                    5, 1048576, 1048576, 5000, ctypes.byref(sa),
                )
                if pipe == -1:
                    if not squat_logged:
                        logger.warning("IPC: Pipe-Name ist bereits belegt — warte, bis er frei wird.")
                        squat_logged = True
                    time.sleep(1)
                    continue
                squat_logged = False
                # Always closed, also after an error: with FIRST_PIPE_INSTANCE a
                # leaked instance of our own would block every later one.
                try:
                    ctypes.windll.kernel32.ConnectNamedPipe(pipe, None)
                    if not self._ipc_running:
                        break

                    # Determine connecting PID for rate limiting
                    connecting_pid = 0
                    try:
                        pid_val = ctypes.wintypes.ULONG()
                        ctypes.windll.kernel32.GetNamedPipeClientProcessId(
                            pipe, ctypes.byref(pid_val)
                        )
                        connecting_pid = pid_val.value
                    except Exception:
                        pass

                    raw = _read_full_message(pipe)
                    if raw is not None:
                        try:
                            request = json.loads(raw.decode('utf-8'))
                            if request.get("action") == "cli_connect":
                                # SECURITY FIX (FINDING-01): Rate limit by PID
                                if not _check_rate(connecting_pid):
                                    logger.warning(
                                        f"IPC: Rate-Limit erreicht für PID {connecting_pid} — "
                                        "Anfrage abgelehnt."
                                    )
                                    response = {
                                        "success": False,
                                        "error": "Rate-Limit erreicht. Bitte warten."
                                    }
                                else:
                                    conn = self._mgr.get_by_cli_key(request.get("key", ""))
                                    if conn:
                                        # Password auth must work over --connect-cli too — that's
                                        # the whole point of the feature (explicit product decision,
                                        # revisiting FINDING-01's original blanket omission). Sending
                                        # it over this pipe is safe in the same way the key_path was
                                        # already considered safe: CreateNamedPipeW above uses
                                        # ipc_security.owner_only_security_attributes(), which restricts
                                        # the pipe to the current user's SID only, so only this same
                                        # account's own processes can ever connect (and clients check
                                        # that the server is ours, too); the 64-byte cli_access_key
                                        # is itself a strong bearer secret gating this response; and
                                        # _check_rate() above throttles repeated attempts per PID.
                                        response = {"success": True, "connection": {
                                            "id": conn.id, "name": conn.name,
                                            "host": conn.host, "user": conn.user,
                                            "port": conn.port, "remote_path": conn.remote_path,
                                            "auth_method": conn.auth_method,
                                            "key_path": conn.key_path,
                                            "password": conn.password,
                                        }}
                                    else:
                                        response = {"success": False, "error": "Ungültiger Access Key."}
                            elif request.get("action") == "get_askpass":
                                # Hardened SSH_ASKPASS: Exchange token for password
                                from src.askpass_manager import consume_token
                                token = request.get("token", "")
                                password = consume_token(token)
                                if password is not None:
                                    response = {"success": True, "password": password}
                                else:
                                    response = {"success": False, "error": "Invalid or expired token."}
                            elif request.get("action") == "cli_log":
                                # CLI-Verlauf: gleiche Key-Prüfung und Rate-Limit wie
                                # cli_connect. Verschlüsselung passiert bewusst hier
                                # (GUI-Prozess) — der CLI-Prozess besitzt den enc_key
                                # nie, das Passwort läuft über denselben, DACL-
                                # beschränkten Pipe-Kanal schon heute im Klartext.
                                if not _check_rate(connecting_pid):
                                    logger.warning(
                                        f"IPC: Rate-Limit erreicht für PID {connecting_pid} — "
                                        "cli_log abgelehnt."
                                    )
                                    response = {"success": False, "error": "Rate-Limit erreicht. Bitte warten."}
                                else:
                                    conn = self._mgr.get_by_cli_key(request.get("key", ""))
                                    if conn:
                                        entry = request.get("entry") or {}
                                        self._mgr.add_cli_history(
                                            conn.id,
                                            kind=entry.get("kind", "exec"),
                                            command=entry.get("command"),
                                            output=entry.get("output", ""),
                                            exit_code=entry.get("exit_code"),
                                            started_at=entry.get("started_at", ""),
                                            ended_at=entry.get("ended_at"),
                                            truncated=bool(entry.get("truncated", False)),
                                        )
                                        response = {"success": True}
                                    else:
                                        response = {"success": False, "error": "Ungültiger Access Key."}
                            else:
                                response = {"success": False, "error": "Unbekannte Aktion."}
                            res = json.dumps(response).encode('utf-8')
                            written = ctypes.wintypes.DWORD()
                            ctypes.windll.kernel32.WriteFile(pipe, res, len(res), ctypes.byref(written), None)
                            ctypes.windll.kernel32.FlushFileBuffers(pipe)
                        except Exception as e:
                            logger.error(f"IPC Request Fehler: {e}")
                finally:
                    ctypes.windll.kernel32.DisconnectNamedPipe(pipe)
                    ctypes.windll.kernel32.CloseHandle(pipe)
            except Exception as e:
                logger.error(f"IPC Listener Fehler: {e}")
                time.sleep(1)

    def _stop_ipc(self):
        self._ipc_running = False

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # The notice of the update policy goes on top (apply_update_policy).
        self._root_layout = root
        self._policy_banner = None
        self._policy_holder = None
        self._policy_hidden = False

        # Hosts the app mounted: {conn_id: letter actually used} (persisted for
        # auto-reconnect; '' for records from older versions).
        self._active_mounts: dict[str, str] = {}
        # Last resolved mount state: {conn_id: letter} (see _compute_mounted).
        self._mounted_letters: dict[str, str] = {}
        # Letter a running mount worker mounts on, per conn_id.
        self._mount_targets: dict[str, str] = {}
        self._letter_retry: set[str] = set()   # one automatic retry per mount
        self._password_retry: set[str] = set()  # key refused, now trying the password
        self._load_active_mounts()
        self._containers: dict[str, object] = {}

        # Outer body: sidebar (always visible) + main content stack
        body = QWidget()
        body_h = QHBoxLayout(body)
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(0)
        body_h.addWidget(self._build_sidebar())

        # Stack page 0: connections list + resizable right panel
        self._right_panel_widget = self._build_right_panel()
        self._body_splitter = _PillSplitter(Qt.Orientation.Horizontal)
        self._body_splitter.setObjectName("bodySplitter")
        self._body_splitter.setHandleWidth(14)
        self._body_splitter.setOpaqueResize(False)
        self._body_splitter.addWidget(self._build_connections_panel())
        self._body_splitter.addWidget(self._right_panel_widget)
        self._body_splitter.setCollapsible(0, False)
        self._body_splitter.setCollapsible(1, False)
        self._body_splitter.setSizes([420, 620])
        self._body_splitter.splitterMoved.connect(self._clamp_splitter_40)

        # Stack page 1: full-screen panel (settings, users)
        self._fullscreen_widget = self._build_fullscreen_panel()

        # Stack page 2: the file browser (created on first use, then kept so
        # connections and transfers survive switching pages)
        self._files_page = QWidget()
        files_l = QVBoxLayout(self._files_page)
        files_l.setContentsMargins(0, 0, 0, 0)
        files_l.setSpacing(0)

        self._main_stack = QStackedWidget()
        self._main_stack.addWidget(self._body_splitter)   # index 0
        self._main_stack.addWidget(self._fullscreen_widget)  # index 1
        self._main_stack.addWidget(self._files_page)      # index 2
        self._main_stack.currentChanged.connect(self._on_main_page_changed)

        body_h.addWidget(self._main_stack, stretch=1)

        root.addWidget(body, stretch=1)
        root.addWidget(self._build_status_bar())
        self._show_right_panel_placeholder()

    def _sidebar_btn(self, icon_name: str, slot=None, *, active: bool = False, btn_type: str = "") -> QPushButton:
        btn = QPushButton()
        btn.setObjectName("sidebarBtn")
        btn.setFixedSize(QSize(42, 42))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if active:
            btn.setProperty("active", "true")
        if btn_type:
            btn.setProperty("btn_type", btn_type)
        theme = (self._mgr.get_settings().theme or "dark")
        if btn_type == "danger":
            color = "#ef4444" if not is_light(theme) else "#b91c1c"
        elif btn_type == "warning":
            color = "#f59e0b"
        elif active:
            # Bright accent shade for active navigation icons in every theme.
            color = accent_tone("#00b4d8")
        else:
            color = "#aab4c4" if not is_light(theme) else "#2f4051"
        self._set_sidebar_icon(btn, icon_name, color)
        if slot:
            btn.clicked.connect(slot)
        return btn

    @staticmethod
    def _set_sidebar_icon(btn: QPushButton, icon_name: str, color: str) -> None:
        if icon_name == _SB_FILES_ICON:
            # Drawn a bit larger than the others so the "FTP" stays legible.
            size = _SB_FILES_ICON_SIZE
            btn.setIcon(QIcon(svg_pixmap_text("folder", color, size, "FTP")))
        else:
            size = 18
            btn.setIcon(svg_icon(icon_name, color, size))
        btn.setIconSize(QSize(size, size))

    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(60)
        v = QVBoxLayout(sidebar)
        v.setContentsMargins(8, 10, 8, 10)
        v.setSpacing(8)
        v.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self._sb_home_btn = self._sidebar_btn("cloud", active=True)
        self._sb_home_btn.clicked.connect(self._nav_home)
        v.addWidget(self._sb_home_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self._sb_users_btn = None
        if Session.is_admin():
            self._sb_users_btn = self._sidebar_btn("users", self._on_user_management)
            v.addWidget(self._sb_users_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        # Profile button for all users (password change, etc.); not in
        # single-user mode, where there is no password to change.
        self._sb_profile_btn = self._sidebar_btn("key", self._on_profile)
        v.addWidget(self._sb_profile_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        self._sync_profile_btn()

        # File browser (SFTP/FTP) for all hosts
        self._sb_files_btn = self._sidebar_btn(_SB_FILES_ICON, self._on_file_browser)
        self._sb_files_btn.setToolTip(tr("sidebar.file_browser"))
        v.addWidget(self._sb_files_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        v.addStretch()

        self._debug_btn = self._sidebar_btn("bug", self._on_debug, btn_type="warning")
        self._debug_btn.setVisible(False)
        v.addWidget(self._debug_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self._about_btn = self._sidebar_btn("info", self._on_about)
        v.addWidget(self._about_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self._sb_settings_btn = self._sidebar_btn("settings", self._on_settings)
        v.addWidget(self._sb_settings_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        logout_btn = self._sidebar_btn("logout", self._on_logout, btn_type="danger")
        v.addWidget(logout_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        return sidebar

    def _set_sidebar_active(self, name: str):
        """Set active state on tracked sidebar buttons. name: 'home'|'settings'|'users'|'profile'|'files'"""
        candidates = [
            ("home",     "cloud",        self._sb_home_btn),
            ("settings", "settings",     self._sb_settings_btn),
            ("users",    "users",        self._sb_users_btn),
            ("profile",  "key",          self._sb_profile_btn),
            ("files",    _SB_FILES_ICON, self._sb_files_btn),
            ("about",    "info",         self._about_btn),
        ]
        for key, icon_name, btn in candidates:
            if btn is None:
                continue
            is_active = key == name
            btn.setProperty("active", "true" if is_active else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            theme = (self._mgr.get_settings().theme or "dark")
            icon_color = accent_tone("#00b4d8") if is_active else ("#aab4c4" if not is_light(theme) else "#2f4051")
            self._set_sidebar_icon(btn, icon_name, icon_color)

    def _build_connections_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("connectionsPanel")
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        header = QWidget()
        header.setObjectName("connectionsHeader")
        header_h = QHBoxLayout(header)
        # No vertical margins: the row is 52 px high and its 30-32 px
        # controls are centred in it. With 12 px above and below they did
        # not fit, sank onto the bottom border and cut off the badge.
        header_h.setContentsMargins(18, 0, 18, 0)
        header_h.setSpacing(8)

        title_wrap = QWidget()
        title_wrap.setObjectName("connectionsTitleWrap")
        title_layout = QVBoxLayout(title_wrap)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(0)
        title_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        title_lbl = PlainLabel(tr("header.connections"))
        title_lbl.setObjectName("connectionsTitle")
        title_layout.addWidget(title_lbl)

        header_h.addWidget(title_wrap)
        header_h.addStretch()

        # Magnifier: opens the filter field below the header
        self._search_btn = QPushButton()
        self._search_btn.setObjectName("headerActionBtn")
        self._search_btn.setFixedSize(QSize(30, 30))
        self._search_btn.setIconSize(QSize(16, 16))
        self._search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._search_btn.setToolTip(tr("search.tooltip"))
        self._search_btn.setAccessibleName(tr("search.tooltip"))
        self._search_btn.clicked.connect(self._toggle_search)
        header_h.addWidget(self._search_btn)

        self._add_btn = QPushButton()
        self._add_btn.setObjectName("headerAddBtn")
        self._add_btn.setFixedSize(QSize(32, 32))
        self._add_btn.setIcon(svg_icon("plus", "#aab4c4", 16))
        self._add_btn.setIconSize(QSize(16, 16))
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.setToolTip(tr("main.add_connection"))
        self._add_btn.clicked.connect(self._on_add)
        header_h.addWidget(self._add_btn)

        # Mount/Dismount All Buttons
        self._mount_all_btn = QPushButton()
        self._mount_all_btn.setObjectName("headerActionBtn")
        self._mount_all_btn.setFixedSize(QSize(30, 30))
        self._mount_all_btn.setIcon(svg_icon("cloud", current_accent(), 16))
        self._mount_all_btn.setIconSize(QSize(16, 16))
        self._mount_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mount_all_btn.setToolTip(tr("main.mount_all"))
        self._mount_all_btn.clicked.connect(self._on_mount_all)
        header_h.addWidget(self._mount_all_btn)

        self._dismount_all_btn = QPushButton()
        self._dismount_all_btn.setObjectName("headerActionBtn")
        self._dismount_all_btn.setFixedSize(QSize(30, 30))
        self._dismount_all_btn.setIcon(svg_icon("x", "#ef4444", 16))
        self._dismount_all_btn.setIconSize(QSize(16, 16))
        self._dismount_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._dismount_all_btn.setToolTip(tr("main.dismount_all"))
        self._dismount_all_btn.clicked.connect(self._on_dismount_all)
        header_h.addWidget(self._dismount_all_btn)

        # Groups Filter Combo - centered with same height as badge
        self._groups_combo = NoWheelComboBox()
        self._groups_combo.setObjectName("headerGroupsCombo")
        self._groups_combo.setFixedSize(QSize(self._groups_combo_width(), 30))
        self._groups_combo.setToolTip(tr("main.groups_filter"))
        self._groups_combo.currentIndexChanged.connect(self._on_group_filter_changed)
        header_h.addWidget(self._groups_combo, 0, Qt.AlignmentFlag.AlignVCenter)

        self._badge_lbl = PlainLabel("")
        self._badge_lbl.setObjectName("connectionsBadge")
        self._badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge_lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        header_h.addWidget(self._badge_lbl)

        v.addWidget(header)
        v.addWidget(self._build_filter_bar())

        scroll = QScrollArea()
        scroll.setObjectName("connectionScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._list_container = QWidget()
        self._list_container.setObjectName("connectionList")
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(12, 12, 12, 12)
        self._list_layout.setSpacing(10)
        self._list_layout.addStretch()
        # Cards can be moved by drag and drop (src/ui/card_order.py).
        from src.ui.card_order import CardDragController
        self._card_drag = CardDragController(
            self._list_container, lambda: list(self._containers.items()),
            self._on_card_dropped, current_accent())

        scroll.setWidget(self._list_container)
        v.addWidget(scroll)
        return panel

    def _build_right_panel(self) -> QWidget:
        """Container for the right panel — content is swapped dynamically."""
        panel = QWidget()
        panel.setObjectName("rightPanel")
        panel.setMinimumWidth(10)
        panel.setMaximumWidth(16777215)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # Header row (title + action buttons)
        header = QWidget()
        header.setObjectName("rightPanelHeader")
        hh = QHBoxLayout(header)
        hh.setContentsMargins(18, 0, 18, 0)   # 32 px buttons centred in 52 px
        hh.setSpacing(8)

        title_wrap = QWidget()
        title_wrap.setObjectName("rightPanelTitleWrap")
        title_layout = QVBoxLayout(title_wrap)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(0)
        title_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._right_panel_title = PlainLabel("")
        self._right_panel_title.setObjectName("rightPanelTitle")
        title_layout.addWidget(self._right_panel_title)

        hh.addWidget(title_wrap)
        hh.addStretch()

        # Help (shown with the connection form): the docs at the form
        self._rp_help_btn = QPushButton()
        self._rp_help_btn.setObjectName("rpHeaderBtn")
        self._rp_help_btn.setFixedSize(QSize(32, 32))
        self._rp_help_btn.setIcon(svg_icon("circle-help", "#aab4c4", 16))
        self._rp_help_btn.setIconSize(QSize(16, 16))
        self._rp_help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_help_btn.setToolTip(tr("help.form_tooltip"))
        self._rp_help_btn.setAccessibleName(tr("help.form_tooltip"))
        self._rp_help_btn.clicked.connect(lambda: open_help("connections", CONNECTION_FORM))
        self._rp_help_btn.hide()
        hh.addWidget(self._rp_help_btn)

        # Info button (shown in info mode - opens system info panel)
        self._rp_info_btn = QPushButton("i")
        self._rp_info_btn.setObjectName("cardInfoBtn")
        self._rp_info_btn.setFixedSize(QSize(32, 32))
        self._rp_info_btn.setIconSize(QSize(14, 14))
        self._rp_info_btn.setToolTip(tr("card.tooltip.info"))
        self._rp_info_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_info_btn.clicked.connect(self._on_rp_info_clicked)
        self._rp_info_btn.setVisible(False)
        self._rp_info_btn.setAccessibleName(tr("card.tooltip.info"))
        hh.addWidget(self._rp_info_btn)

        # Edit button (shown in info mode)
        self._rp_edit_btn = QPushButton()
        self._rp_edit_btn.setObjectName("rpHeaderBtn")
        self._rp_edit_btn.setFixedSize(QSize(32, 32))
        self._rp_edit_btn.setIcon(svg_icon("edit", "#aab4c4", 15))
        self._rp_edit_btn.setIconSize(QSize(15, 15))
        self._rp_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_edit_btn.setToolTip(tr("card.tooltip.edit"))
        self._rp_edit_btn.clicked.connect(self._on_rp_edit_clicked)
        self._rp_edit_btn.setVisible(False)
        self._rp_edit_btn.setAccessibleName(tr("card.tooltip.edit"))
        hh.addWidget(self._rp_edit_btn)

        # Terminal button (shown in info/sysinfo mode)
        self._rp_terminal_btn = QPushButton()
        self._rp_terminal_btn.setObjectName("rpHeaderBtn")
        self._rp_terminal_btn.setFixedSize(QSize(32, 32))
        self._rp_terminal_btn.setIcon(svg_icon("terminal", "#aab4c4", 15))
        self._rp_terminal_btn.setIconSize(QSize(15, 15))
        self._rp_terminal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_terminal_btn.setToolTip(tr("card.tooltip.ssh"))
        self._rp_terminal_btn.clicked.connect(self._on_rp_terminal_clicked)
        self._rp_terminal_btn.setVisible(False)
        self._rp_terminal_btn.setAccessibleName(tr("card.tooltip.ssh"))
        hh.addWidget(self._rp_terminal_btn)

        # Mount/Unmount button (shown in info/sysinfo mode)
        self._rp_mount_btn = QPushButton()
        self._rp_mount_btn.setObjectName("rpHeaderBtn")
        self._rp_mount_btn.setFixedSize(QSize(32, 32))
        self._rp_mount_btn.setIconSize(QSize(15, 15))
        self._rp_mount_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_mount_btn.clicked.connect(self._on_rp_mount_clicked)
        self._rp_mount_btn.setVisible(False)
        hh.addWidget(self._rp_mount_btn)

        # Delete button (shown in info/edit mode)
        self._rp_del_btn = QPushButton()
        self._rp_del_btn.setObjectName("rpHeaderBtn")
        self._rp_del_btn.setProperty("btn_type", "danger")
        self._rp_del_btn.setFixedSize(QSize(32, 32))
        # Icon is white on danger background
        self._rp_del_btn.setIcon(svg_icon("trash", "#ffffff", 15))
        self._rp_del_btn.setIconSize(QSize(15, 15))
        self._rp_del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_del_btn.setToolTip(tr("main.delete"))
        self._rp_del_btn.clicked.connect(self._on_delete)
        self._rp_del_btn.setVisible(False)
        self._rp_del_btn.setAccessibleName(tr("main.delete"))
        hh.addWidget(self._rp_del_btn)

        self._rp_save_top_btn = QPushButton()
        self._rp_save_top_btn.setObjectName("rpHeaderSaveBtn")
        self._rp_save_top_btn.setFixedSize(QSize(32, 32))
        self._rp_save_top_btn.setIcon(svg_icon("floppy", "#ffffff", 15))
        self._rp_save_top_btn.setIconSize(QSize(15, 15))
        self._rp_save_top_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_save_top_btn.setToolTip(tr("card.tooltip.save_top"))
        self._rp_save_top_btn.clicked.connect(self._on_rp_save)
        self._rp_save_top_btn.setVisible(False)
        self._rp_save_top_btn.setAccessibleName(tr("card.tooltip.save_top"))
        hh.addWidget(self._rp_save_top_btn)

        self._rp_cancel_top_btn = QPushButton()
        self._rp_cancel_top_btn.setObjectName("rpHeaderBtn")
        self._rp_cancel_top_btn.setFixedSize(QSize(32, 32))
        self._rp_cancel_top_btn.setIcon(svg_icon("x", "#aab4c4", 15))
        self._rp_cancel_top_btn.setIconSize(QSize(15, 15))
        self._rp_cancel_top_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_cancel_top_btn.setToolTip(tr("card.tooltip.cancel_top"))
        self._rp_cancel_top_btn.clicked.connect(self._on_rp_cancel)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setAccessibleName(tr("card.tooltip.cancel_top"))
        hh.addWidget(self._rp_cancel_top_btn)

        # "Open another session" button (only visible in xterm terminal mode)
        self._rp_new_session_btn = QPushButton()
        self._rp_new_session_btn.setObjectName("rpHeaderBtn")
        self._rp_new_session_btn.setFixedSize(QSize(32, 32))
        self._rp_new_session_btn.setIcon(svg_icon("plus", "#aab4c4", 15))
        self._rp_new_session_btn.setIconSize(QSize(15, 15))
        self._rp_new_session_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_new_session_btn.setToolTip(tr("terminal.new_session"))
        self._rp_new_session_btn.clicked.connect(self._on_new_terminal_session)
        self._rp_new_session_btn.setVisible(False)
        hh.addWidget(self._rp_new_session_btn)

        # Close button
        self._rp_close_btn = QPushButton()
        self._rp_close_btn.setObjectName("rpHeaderBtn")
        self._rp_close_btn.setFixedSize(QSize(32, 32))
        self._rp_close_btn.setIcon(svg_icon("x", "#6a7a8a", 15))
        self._rp_close_btn.setIconSize(QSize(15, 15))
        self._rp_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_close_btn.setToolTip(tr("dialog.close"))
        self._rp_close_btn.clicked.connect(self._close_right_panel)
        self._rp_close_btn.setAccessibleName(tr("dialog.close"))
        hh.addWidget(self._rp_close_btn)

        v.addWidget(header)

        # Scrollable content area
        self._rp_scroll = QScrollArea()
        self._rp_scroll.setObjectName("rightPanelScroll")
        self._rp_scroll.setWidgetResizable(True)
        self._rp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._rp_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self._rp_content = QWidget()
        self._rp_content.setObjectName("rightPanelContent")
        self._rp_layout = QVBoxLayout(self._rp_content)
        self._rp_layout.setContentsMargins(0, 0, 0, 0)
        self._rp_layout.setSpacing(0)
        self._rp_scroll.setWidget(self._rp_content)
        v.addWidget(self._rp_scroll, stretch=1)
        # Behind the empty overview and a connection's details; stays put
        # while the details scroll over it.
        self._rp_backdrop = NodeFieldBackdrop(self._rp_scroll.viewport())
        self._rp_backdrop.hide()

        # Terminal area (tab bar + stacked panels + end-session bar)
        # Hidden by default; shown only in _PANEL_TERMINAL mode.
        self._terminal_area = QWidget()
        self._terminal_area.setObjectName("terminalArea")
        ta_layout = QVBoxLayout(self._terminal_area)
        ta_layout.setContentsMargins(0, 0, 0, 0)
        ta_layout.setSpacing(0)

        # Tab bar
        self._terminal_tab_bar = QWidget()
        self._terminal_tab_bar.setObjectName("terminalTabBar")
        self._terminal_tab_bar_layout = QHBoxLayout(self._terminal_tab_bar)
        self._terminal_tab_bar_layout.setContentsMargins(4, 4, 4, 0)
        self._terminal_tab_bar_layout.setSpacing(2)
        self._terminal_tab_bar_layout.addStretch()
        ta_layout.addWidget(self._terminal_tab_bar)

        # Stacked widget for terminal panels
        self._terminal_stack = QStackedWidget()
        self._terminal_stack.setObjectName("terminalStack")
        # Shown while the host in the header has no session (yet): the stack
        # is shared by all hosts, and without this page it kept showing the
        # shell of the host opened before (_show_terminal_of).
        self._terminal_blank = QWidget()
        self._terminal_blank.setObjectName("terminalBlank")
        self._terminal_stack.addWidget(self._terminal_blank)
        ta_layout.addWidget(self._terminal_stack, stretch=1)

        # "End session" bottom bar
        self._terminal_end_bar = QWidget()
        self._terminal_end_bar.setObjectName("terminalEndBar")
        eb = QHBoxLayout(self._terminal_end_bar)
        eb.setContentsMargins(12, 6, 12, 6)
        eb.setSpacing(8)
        self._terminal_snippets_btn = QPushButton(tr("snippets.button"))
        self._terminal_snippets_btn.setObjectName("secondaryBtn")
        self._terminal_snippets_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._terminal_snippets_btn.clicked.connect(
            lambda: self._panel_conn_id and self._show_snippets_menu(
                self._panel_conn_id, self._terminal_snippets_btn))
        eb.addWidget(self._terminal_snippets_btn)
        eb.addStretch()
        self._terminal_end_btn = QPushButton(tr("terminal.end_session"))
        self._terminal_end_btn.setObjectName("dangerBtn")
        self._terminal_end_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._terminal_end_btn.clicked.connect(self._on_end_terminal_session)
        eb.addWidget(self._terminal_end_btn)
        ta_layout.addWidget(self._terminal_end_bar)

        self._terminal_area.setVisible(False)
        v.addWidget(self._terminal_area, stretch=1)

        # Save/Cancel button bar (only visible in edit/add mode)
        self._rp_btn_bar = QWidget()
        self._rp_btn_bar.setObjectName("rpBtnBar")
        bb = QHBoxLayout(self._rp_btn_bar)
        bb.setContentsMargins(12, 8, 12, 12)
        bb.setSpacing(8)
        bb.addStretch()
        self._rp_cancel_btn = QPushButton(tr("dialog.cancel"))
        self._rp_cancel_btn.setObjectName("secondaryBtn")
        self._rp_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_cancel_btn.setToolTip(tr("card.tooltip.cancel_top"))
        self._rp_cancel_btn.clicked.connect(self._on_rp_cancel)
        bb.addWidget(self._rp_cancel_btn)
        self._rp_save_btn = QPushButton(tr("dialog.save"))
        self._rp_save_btn.setObjectName("primaryBtn")
        self._rp_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_save_btn.setToolTip(tr("card.tooltip.save_top"))
        self._rp_save_btn.clicked.connect(self._on_rp_save)
        bb.addWidget(self._rp_save_btn)
        self._rp_btn_bar.setVisible(False)
        v.addWidget(self._rp_btn_bar)

        # Extra action bar for edit mode (in addition to header actions).
        self._rp_edit_btn_bar = QWidget()
        self._rp_edit_btn_bar.setObjectName("rpBtnBar")
        eb = QHBoxLayout(self._rp_edit_btn_bar)
        eb.setContentsMargins(12, 8, 12, 12)
        eb.setSpacing(8)
        self._rp_edit_cancel_btn = QPushButton(tr("dialog.cancel"))
        self._rp_edit_cancel_btn.setObjectName("secondaryBtn")
        self._rp_edit_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_edit_cancel_btn.setToolTip(tr("card.tooltip.cancel_top"))
        self._rp_edit_cancel_btn.clicked.connect(self._on_rp_cancel)
        eb.addWidget(self._rp_edit_cancel_btn)
        self._rp_edit_delete_btn = QPushButton(tr("addedit.button.delete_host"))
        self._rp_edit_delete_btn.setObjectName("dangerBtn")
        self._rp_edit_delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_edit_delete_btn.clicked.connect(self._on_delete)
        eb.addWidget(self._rp_edit_delete_btn)
        eb.addStretch()
        self._rp_edit_save_btn = QPushButton(tr("addedit.button.save_changes"))
        self._rp_edit_save_btn.setObjectName("primaryBtn")
        self._rp_edit_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rp_edit_save_btn.setToolTip(tr("card.tooltip.save_top"))
        self._rp_edit_save_btn.clicked.connect(self._on_rp_save)
        eb.addWidget(self._rp_edit_save_btn)
        self._rp_edit_btn_bar.setVisible(False)
        v.addWidget(self._rp_edit_btn_bar)

        return panel

    def _build_status_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("statusBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 10, 14, 10)
        h.setSpacing(8)

        self._status_dot = PlainLabel("●")
        self._status_dot.setObjectName("statusDot")
        h.addWidget(self._status_dot)

        self._status_lbl = PlainLabel(tr("app.ready"))
        self._status_lbl.setObjectName("statusText")
        h.addWidget(self._status_lbl)

        h.addStretch()

        self._mount_count_lbl = PlainLabel("")
        self._mount_count_lbl.setObjectName("versionLabel")
        h.addWidget(self._mount_count_lbl)

        ver_lbl = PlainLabel("  v" + APP_VERSION)
        ver_lbl.setObjectName("versionLabel")
        h.addWidget(ver_lbl)

        return bar

    def _build_fullscreen_panel(self) -> QWidget:
        """Full-screen content panel used for settings and user management."""
        panel = QWidget()
        panel.setObjectName("fullscreenPanel")
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self._fs_header = QWidget()
        self._fs_header.setObjectName("rightPanelHeader")
        fh = QHBoxLayout(self._fs_header)
        fh.setContentsMargins(16, 0, 16, 0)
        fh.setSpacing(12)

        fs_title_wrap = QWidget()
        fs_title_wrap.setObjectName("rightPanelTitleWrap")
        fs_title_layout = QVBoxLayout(fs_title_wrap)
        fs_title_layout.setContentsMargins(0, 0, 0, 0)
        fs_title_layout.setSpacing(0)
        fs_title_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self._fs_title = PlainLabel()
        self._fs_title.setObjectName("rightPanelTitle")
        fs_title_layout.addWidget(self._fs_title)

        fh.addWidget(fs_title_wrap, 1)

        self._fs_close_btn = QPushButton()
        self._fs_close_btn.setObjectName("rpHeaderBtn")
        self._fs_close_btn.setFixedSize(QSize(32, 32))
        self._fs_close_btn.setIcon(svg_icon("x", "#aab4c4", 15))
        self._fs_close_btn.setIconSize(QSize(15, 15))
        self._fs_close_btn.setToolTip(tr("dialog.close"))
        self._fs_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fs_close_btn.clicked.connect(self._nav_home)
        fh.addWidget(self._fs_close_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._fs_header.setVisible(False)
        v.addWidget(self._fs_header)

        self._fs_scroll = QScrollArea()
        self._fs_scroll.setObjectName("rightPanelScroll")
        self._fs_scroll.setWidgetResizable(True)
        self._fs_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._fs_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._fs_content = QWidget()
        self._fs_content.setObjectName("fullscreenContent")
        self._fs_layout = QVBoxLayout(self._fs_content)
        self._fs_layout.setContentsMargins(0, 0, 0, 0)
        self._fs_layout.setSpacing(0)
        self._fs_scroll.setWidget(self._fs_content)
        v.addWidget(self._fs_scroll, stretch=1)
        # Behind the user management and the profile; stays put while the
        # cards scroll over it.
        self._fs_backdrop = NodeFieldBackdrop(self._fs_scroll.viewport())
        self._fs_backdrop.hide()

        self._fs_btn_bar = QWidget()
        self._fs_btn_bar.setObjectName("rpBtnBar")
        bb = QHBoxLayout(self._fs_btn_bar)
        bb.setContentsMargins(24, 8, 24, 12)
        bb.setSpacing(8)
        bb.addStretch()
        self._fs_cancel_btn = QPushButton(tr("dialog.cancel"))
        self._fs_cancel_btn.setObjectName("secondaryBtn")
        self._fs_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fs_cancel_btn.clicked.connect(self._on_fs_cancel)
        bb.addWidget(self._fs_cancel_btn)
        self._fs_save_btn = QPushButton(tr("dialog.save"))
        self._fs_save_btn.setObjectName("primaryBtn")
        self._fs_save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fs_save_btn.clicked.connect(self._on_fs_save)
        bb.addWidget(self._fs_save_btn)
        self._fs_btn_bar.setVisible(False)
        v.addWidget(self._fs_btn_bar)

        return panel

    def _clear_fs_content(self):
        self._fs_backdrop.hide()
        while self._fs_layout.count():
            item = self._fs_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _set_fullscreen_header(self, kicker: str = "", title: str = "", show_close: bool = True):
        self._fs_title.setText(title)
        self._fs_title.setVisible(bool(title))
        self._fs_close_btn.setVisible(show_close)
        self._fs_header.setVisible(bool(title or show_close))

    def _nav_home(self):
        """Return to connections view and reset sidebar to home."""
        if not self._guard_leave_form():
            return
        self._clear_fs_content()
        self._set_fullscreen_header("", "", False)
        self._main_stack.setCurrentIndex(0)
        self._panel_mode = _PANEL_NONE
        self._panel_conn_id = None
        self._set_sidebar_active("home")
        self._close_right_panel_force()

    def _on_fs_save(self):
        if self._panel_mode == _PANEL_SETTINGS:
            self._save_settings_form()

    def _on_fs_cancel(self):
        self._nav_home()

    # ------------------------------------------------------------------
    # Tray
    # ------------------------------------------------------------------

    def _setup_tray(self):
        self._tray = SystemTray(self, parent=self)
        self._tray.show()

    # ------------------------------------------------------------------
    # Connection list
    # ------------------------------------------------------------------

    def _refresh_list(self):
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._cards.clear()
        self._containers.clear()
        self._selected_id = None

        connections = self._mgr.get_connections()  # Nur normale Verbindungen (keine Templates)
        mounted = self._compute_mounted(connections)
        # Shared letters switched off: flag hosts that still share a letter.
        from src.drive_utils import duplicate_letters, norm_letter
        dupes = (set() if self._mgr.get_settings().allow_shared_drive_letters
                 else duplicate_letters(connections))

        for conn in connections:
            # FTP/FTPS hosts are never mounted — SSHFS speaks SSH only.
            container = self._create_connection_container(conn, conn.id in mounted)
            self._list_layout.insertWidget(self._list_layout.count() - 1, container)
            self._containers[conn.id] = container
            self._cards[conn.id] = container._card
            container._card.set_mounted_letter(mounted.get(conn.id))
            container._card.set_letter_warning(norm_letter(conn.drive_letter) in dupes)

        self._update_status()
        self._tray.update_connections_menu(connections, mounted)
        self._refresh_groups_combo()  # Gruppen-Filter aktualisieren
        self._apply_list_filters()
        # Restore terminal-active indicators on rebuilt cards
        for conn_id in list(self._terminal_conn_tabs.keys()):
            self._update_card_terminal_indicator(conn_id)

    def _on_card_dropped(self, moved: str, before: str | None, after: str | None):
        """A card was dropped in the list: store the new order."""
        from src.ui.card_order import reordered
        order = [c.id for c in self._mgr.get_connections()]
        new = reordered(order, moved, before, after)
        if new != order:
            self._mgr.set_order(new)
            self._refresh_list()

    def _create_connection_container(self, conn, mounted):
        container = QWidget()
        container.setObjectName("connectionContainer")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        card = ConnectionCard(
            conn, mounted=mounted,
            theme=(self._mgr.get_settings().theme or "dark"),
            debug_edit=bool(self._mgr.get_settings().debug_mode),
        )
        card.mount_requested.connect(self._on_mount)
        card.unmount_requested.connect(self._on_unmount)
        card.ssh_requested.connect(self._on_ssh_requested)
        card.open_path_requested.connect(self._on_open_mounted_path)
        card.open_explorer_requested.connect(self._on_open_explorer)
        card.info_requested.connect(self._on_info_requested)
        card.edit_requested.connect(self._open_edit_panel)
        card.context_menu_requested.connect(self._on_card_context_menu)
        card.mousePressEvent = lambda ev, cid=conn.id: self._select_card(cid)
        self._card_drag.attach(card, conn.id)

        layout.addWidget(card)
        container._card = card
        container._conn_id = conn.id
        container._conn = conn
        return container

    # ------------------------------------------------------------------
    # Right panel management
    # ------------------------------------------------------------------

    def _clear_right_panel_content(self):
        """Remove all widgets from the scrollable content area."""
        self._rp_backdrop.hide()
        while self._rp_layout.count():
            item = self._rp_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        # Prevent stale references to deleted Qt widgets from later save/click handlers.
        self._reset_edit_form_refs()

    def _reset_edit_form_refs(self):
        """Clear edit/add form widget references after panel content gets rebuilt."""
        for attr in (
            "_ef_conn", "_ef_name", "_ef_host", "_ef_user", "_ef_path", "_ef_port",
            "_ef_drive", "_ef_auth", "_ef_pw", "_ef_key", "_ef_cli_cb",
            "_ef_cli_widget", "_ef_cli_key", "_ef_cli_copy_btn", "_ef_cli_gen_btn",
            "_ef_putty_key", "_ef_groups", "_ef_notes", "_ef_template_cb",
            "_ef_protocol", "_ef_ftp_widget", "_ef_ftp_implicit",
            "_ef_ftp_implicit_hint", "_ef_ftp_passive", "_ef_ftp_verify",
            "_ef_ftp_verify_hint", "_ef_ftp_plain_warning", "_ef_key_field",
            "_ef_drive_field", "_ef_cli_section", "_ef_putty_widget",
            "_ef_key_browse_btn", "_ef_lock_banner", "_ef_keysetup_btn",
        ):
            setattr(self, attr, None)
        self._ef_mount_locked = False
        self._ef_initial_snapshot = None

    def _ensure_panel_sized(self):
        """Give the right panel a visible size the first time it opens."""
        sizes = self._body_splitter.sizes()
        # If right panel currently has no width, give it a comfortable docked size.
        if len(sizes) == 2 and sizes[1] < 420:
            total = sizes[0] + sizes[1]
            self._body_splitter.setSizes([max(total - 420, 260), 420])

    def _clamp_splitter_40(self, pos: int = 0, index: int = 0) -> None:
        sp = self._body_splitter
        total = sp.widget(0).width() + sp.widget(1).width() + sp.handleWidth()
        if total <= 0:
            return
        min_w = total * 2 // 5
        sizes = sp.sizes()
        if sizes[0] < min_w:
            sp.setSizes([min_w, total - min_w])
        elif sizes[1] < min_w:
            sp.setSizes([total - min_w, min_w])

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_body_splitter"):
            self._clamp_splitter_40()

    def _set_right_panel_header(self, kicker: str = "", title: str = ""):
        self._right_panel_title.setText(title)
        self._right_panel_title.setVisible(bool(title))
        self._rp_help_btn.setVisible(False)     # the connection form shows it again

    def _show_right_panel_placeholder(self):
        """Render the default empty-state panel instead of collapsing the area."""
        self._clear_right_panel_content()
        self._set_right_panel_header()
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(False)
        self._rp_mount_btn.setVisible(False)
        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(False)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(False)
        self._rp_edit_btn_bar.setVisible(False)
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)

        body = QWidget()
        body.setObjectName("rightPanelPlaceholder")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        v = QVBoxLayout(body)
        v.setContentsMargins(18, 18, 18, 18)
        v.setSpacing(12)
        v.addStretch()

        copy = QWidget()
        copy.setObjectName("rightPanelPlaceholderCopy")
        copy.setFixedWidth(360)
        copy_layout = QVBoxLayout(copy)
        copy_layout.setContentsMargins(0, 0, 0, 0)
        copy_layout.setSpacing(10)

        # A tip that fits the user's setup ("Did you know?"), a new one each
        # time the overview comes back, and more on request.
        title = PlainLabel()
        title.setObjectName("rightPanelPlaceholderTitle")
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        copy_layout.addWidget(title)

        msg = PlainLabel()
        msg.setObjectName("rightPanelPlaceholderBody")
        msg.setTextFormat(Qt.TextFormat.PlainText)
        msg.setWordWrap(True)
        msg.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        msg.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        copy_layout.addWidget(msg)

        next_btn = QPushButton(tr("tip.next"))
        next_btn.setObjectName("tipNextBtn")
        next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_layout.addWidget(next_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        def show_tip():
            tip = pick_tip(self._tip_context(), self._tip_history)
            self._tip_history = (self._tip_history + [tip.id])[-20:]
            title.setText(tr(tip.title_key))
            msg.setText(tr(tip.key))

        show_tip()
        next_btn.clicked.connect(show_tip)

        v.addWidget(copy, 0, Qt.AlignmentFlag.AlignHCenter)

        v.addStretch()
        self._rp_layout.addWidget(body, stretch=1)
        self._rp_backdrop.show_field("overview", is_light(self._mgr.get_settings().theme), quiet=copy)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _tip_context(self) -> TipContext:
        """What the tips in the empty overview depend on (see src/tips.py)."""
        settings = self._mgr.get_settings()
        try:
            from src.auth_manager import AuthManager
            single = AuthManager.single_user_mode_enabled()
            admin = Session.is_admin()
            return TipContext.collect(
                settings,
                self._mgr.get_connections(),
                self._mgr.get_templates(),
                self._mgr.get_active_mounts(),
                single_user=single,
                # only asked when it matters: it probes the Credential Manager
                can_go_single=admin and not single and AuthManager.can_enable_single_user_mode(),
                is_admin=admin,
            )
        except Exception as exc:        # a tip is never worth a broken overview
            logger.warning(f"Tip context unavailable: {exc}")
            return TipContext(settings=settings)

    def _close_right_panel(self):
        """Reset the right panel to its placeholder state and deselect."""
        if not self._guard_leave_form():
            return
        self._close_right_panel_force()

    def _close_right_panel_force(self):
        """Close right panel without dirty-check prompt."""
        # Deactivate info btn on previously active card
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        # If leaving terminal mode: hide terminal area but keep sessions alive
        if self._panel_mode == _PANEL_TERMINAL:
            self._detach_terminal_area()

        self._panel_mode = _PANEL_NONE
        self._panel_conn_id = None
        # Also deselect card highlight
        if self._selected_id and self._selected_id in self._cards:
            card = self._cards[self._selected_id]
            card.setProperty("selected", False)
            card.style().unpolish(card)
            card.style().polish(card)
        self._selected_id = None
        self._show_right_panel_placeholder()

    def _open_info_panel(self, conn_id: str):
        """Show connection details (host data / credentials) for the given connection."""
        if (self._panel_mode in (_PANEL_EDIT, _PANEL_ADD)) and (conn_id != self._panel_conn_id):
            if not self._guard_leave_form():
                return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return

        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        self._panel_mode = _PANEL_INFO
        self._panel_conn_id = conn_id

        card = self._cards.get(conn_id)
        is_mounted = card and card.is_mounted

        self._set_right_panel_header(tr("panel.header.details"), conn.name.upper())
        # Edit button: always available; while mounted the form locks the
        # connection fields itself.
        theme = self._mgr.get_settings().theme or "dark"
        edit_icon_color = current_accent() if theme == "light" else "#aab4c4"
        self._rp_edit_btn.setIcon(svg_icon("edit", edit_icon_color, 15))
        self._rp_edit_btn.setVisible(True)
        self._rp_edit_btn.setEnabled(True)
        self._rp_edit_btn.setToolTip(tr("card.tooltip.edit"))
        # Header actions (overview): Sysinfo → Edit → Terminal → Mount → Close.
        # Terminal, sysinfo and mount all need SSH, so they are hidden for FTP.
        is_ftp = bool(conn.is_ftp)
        self._rp_info_btn.setVisible(not is_ftp)
        self._rp_terminal_btn.setVisible(not is_ftp)
        self._rp_mount_btn.setVisible(not is_ftp)
        if not is_ftp:
            self._sync_rp_mount_button(conn_id)

        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(True)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(False)
        self._rp_edit_btn_bar.setVisible(False)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)
        self._build_info_content(conn)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _open_sysinfo_panel(self, conn_id: str):
        """Show system info (SSH stats) for the given connection — always, regardless of mount."""
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            if not self._guard_leave_form():
                return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        # System info is collected over SSH — not available for FTP/FTPS.
        if self._reject_ftp_action(conn, "ftp.ssh_unsupported"):
            return

        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        self._panel_mode = _PANEL_SYSINFO
        self._panel_conn_id = conn_id

        card = self._cards.get(conn_id)
        if card:
            card.set_info_active(True)

        self._set_right_panel_header(tr("panel.header.sysinfo"), conn.name.upper())
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(True)
        self._rp_mount_btn.setVisible(True)
        self._sync_rp_mount_button(conn_id)
        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(True)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(False)
        self._rp_edit_btn_bar.setVisible(False)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)
        self._build_sysinfo_fullpanel(conn)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _build_info_content(self, conn: Connection):
        """Build the read-only info view for the right panel."""
        is_mounted = (conn.id in self._cards and self._cards[conn.id].is_mounted)

        _theme = (self._mgr.get_settings().theme or "dark")
        _val_color = "#ffffff" if not is_light(_theme) else "#1a2332"

        body = QWidget()
        body.setObjectName("rpInfoBody")
        v = QVBoxLayout(body)
        v.setContentsMargins(18, 18, 18, 18)
        v.setSpacing(8)

        def _section(title):
            lbl = PlainLabel(title.upper())
            lbl.setObjectName("rpSectionLabel")
            lbl.setStyleSheet(f"color: {current_accent()}; font-size: 11px;font-weight: 600;text-transform: uppercase; letter-spacing: 1px; padding-top: 4px;")
            return lbl

        def _row(label, value, value_obj_name="rpValue"):
            container = QFrame()
            container.setObjectName("rpInfoField")
            container.setFixedHeight(54)
            vl = QVBoxLayout(container)
            vl.setContentsMargins(16, 8, 16, 8)
            vl.setSpacing(4)
            lbl = PlainLabel(label.upper())
            lbl.setObjectName("rpFieldLabelCaps")
            lbl.setStyleSheet("color: #6a7685; font-size: 11px; font-weight: 500;")
            val = PlainLabel(str(value) if value else "—")
            val.setObjectName(value_obj_name)
            val.setStyleSheet(f"color: {_val_color}; font-size: 14px; font-weight: 400; padding: 0; background: transparent; border: none;")
            vl.addWidget(lbl)
            vl.addWidget(val)
            return container

        def _row_pair(label1, value1, label2, value2, stretch1=2, stretch2=1):
            wrapper = QWidget()
            hl = QHBoxLayout(wrapper)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            hl.addWidget(_row(label1, value1), stretch=stretch1)
            hl.addWidget(_row(label2, value2), stretch=stretch2)
            return wrapper

        v.addLayout(self._build_status_row(conn, is_mounted, _theme))
        v.addSpacing(8)

        # General
        v.addWidget(_section(tr("addedit.section.general")))
        v.addWidget(_row_pair(tr("addedit.label.name"), conn.name,
                              tr("panel.label.protocol"), conn.protocol_label, 2, 1))
        v.addWidget(_row_pair(tr("addedit.label.host"), conn.host,
                              tr("addedit.label.port"), str(conn.port), 2, 1))
        v.addWidget(_row(tr("addedit.label.user"), conn.user))

        # Auth
        v.addSpacing(4)
        v.addWidget(_section(tr("addedit.section.auth")))
        auth_map = {"password": tr("addedit.auth.password"), "key": tr("addedit.auth.key"), "ask": tr("addedit.auth.ask")}
        v.addWidget(_row(tr("addedit.label.method"), auth_map.get(conn.auth_method, conn.auth_method)))
        if conn.auth_method in ("password", "ask") and conn.password:
            v.addWidget(_row(tr("addedit.label.password"), "••••••••"))
        if conn.key_path:
            v.addWidget(_row(tr("addedit.label.key"), conn.key_path))

        # Path & Drive (FTP has no drive letter — show the TLS setup instead)
        v.addSpacing(4)
        v.addWidget(_section(tr("addedit.section.path")))
        if conn.is_ftp:
            v.addWidget(_row(tr("addedit.label.path"), conn.remote_path))
            v.addSpacing(4)
            v.addWidget(_section(tr("addedit.section.ftp")))
            _yes, _no = tr("dialog.yes"), tr("dialog.no")
            if conn.protocol == PROTOCOL_FTPS:
                v.addWidget(_row_pair(
                    tr("addedit.ftp.implicit"), _yes if conn.ftp_implicit_tls else _no,
                    tr("addedit.ftp.verify_cert"), _yes if conn.ftp_verify_cert else _no,
                    1, 1,
                ))
            v.addWidget(_row(tr("addedit.ftp.passive"), _yes if conn.ftp_passive else _no))
        else:
            v.addWidget(_row_pair(tr("addedit.label.path"), conn.remote_path,
                                  tr("addedit.label.drive"), self._effective_letter(conn), 3, 1))

        # CLI
        if conn.cli_access_enabled:
            v.addSpacing(4)
            v.addWidget(_section(tr("addedit.section.cli")))
            v.addWidget(_row(tr("addedit.cli.label"), tr("addedit.cli.enable") + " ✓"))
            history_btn = QPushButton(tr("addedit.cli.view_history"))
            history_btn.setObjectName("secondaryBtn")
            history_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            history_btn.clicked.connect(lambda _checked, cid=conn.id: self._open_cli_history_panel(cid))
            v.addWidget(history_btn)

        if conn.notes:
            v.addSpacing(4)
            v.addWidget(_section(tr("addedit.section.notes")))
            notes_box = QFrame()
            notes_box.setObjectName("rpInfoField")
            nv = QVBoxLayout(notes_box)
            nv.setContentsMargins(16, 10, 16, 10)
            notes_val = PlainLabel(conn.notes)
            notes_val.setObjectName("rpValue")
            notes_val.setWordWrap(True)
            notes_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            notes_val.setStyleSheet(f"color: {_val_color}; font-size: 14px; background: transparent; border: none;")
            nv.addWidget(notes_val)
            v.addWidget(notes_box)

        v.addStretch()
        self._rp_layout.addWidget(body)
        # every connection gets a network of its own behind its details
        self._rp_backdrop.show_field(f"host:{conn.id}", is_light(_theme))

    def _build_status_row(self, conn: Connection, is_mounted: bool, theme: str) -> QHBoxLayout:
        """Status pill + folder buttons, shared by the info panel and the edit form.

        - Status pill: green when mounted; a click opens the drive in Explorer,
          same as the drive letter in the list.
        - Explorer folder (SFTP only): grey while unmounted, a click mounts;
          green when mounted, a click opens the drive in Explorer.
        - FTP folder (always shown): opens the built-in file browser, which
          works with or without a mount.
        """
        green = "#00d464" if not is_light(theme) else "#007a3d"
        grey = "#8a9aa8"
        accent = accent_tone("#00b4d8") if not is_light(theme) else current_accent()

        def _on_left_click(widget, callback):
            def _handler(ev):
                if ev.button() == Qt.MouseButton.LeftButton:
                    callback()
            widget.mousePressEvent = _handler

        status_row = QHBoxLayout()
        status_row.setSpacing(12)

        status_container = QFrame()
        status_container.setObjectName("rpStatusContainer")
        rgb = "0, 212, 100" if is_mounted else "106, 122, 138"
        status_container.setStyleSheet(f"""
            QFrame#rpStatusContainer {{
                background-color: rgba({rgb}, 0.15);
                border: 1px solid rgba({rgb}, 0.3);
                border-radius: 8px;
            }}
        """)
        status_layout = QHBoxLayout(status_container)
        status_layout.setContentsMargins(12, 6, 16, 6)
        status_layout.setSpacing(6)
        state_color = "#00d464" if is_mounted else grey
        dot = QWidget()
        dot.setFixedSize(6, 6)
        dot.setStyleSheet(f"background-color: {state_color}; border-radius: 3px;")
        status_layout.addWidget(dot)
        status_text = PlainLabel(tr("panel.status.connected") if is_mounted else tr("panel.status.disconnected"))
        status_text.setStyleSheet(f"color: {state_color}; font-weight: 600; font-size: 13px;")
        status_layout.addWidget(status_text)
        if is_mounted:
            status_container.setCursor(Qt.CursorShape.PointingHandCursor)
            status_container.setToolTip(tr("card.tooltip.open_path"))
            _on_left_click(status_container, lambda cid=conn.id: self._on_open_explorer(cid))
        status_row.addWidget(status_container)
        status_row.addStretch()

        folders = QHBoxLayout()
        folders.setSpacing(4)
        if not conn.is_ftp:
            explorer_lbl = PlainLabel()
            explorer_lbl.setPixmap(svg_pixmap("folder", green if is_mounted else grey, 30))
            explorer_lbl.setFixedSize(QSize(42, 30))
            explorer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            explorer_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
            explorer_lbl.setToolTip(
                tr("card.tooltip.open_path") if is_mounted else tr("card.tooltip.mount_off")
            )
            _on_left_click(explorer_lbl, lambda cid=conn.id: self._on_status_folder_clicked(cid))
            folders.addWidget(explorer_lbl)

        browser_lbl = PlainLabel()
        browser_lbl.setPixmap(svg_pixmap_text("folder", accent, 30, "FTP"))
        browser_lbl.setFixedSize(QSize(42, 30))
        browser_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        browser_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        browser_lbl.setToolTip(
            tr("card.tooltip.ftp_browser", proto=conn.protocol_label) if conn.is_ftp
            else tr("card.tooltip.sftp_browser")
        )
        _on_left_click(
            browser_lbl, lambda cid=conn.id: self._open_sftp_browser(cid, mounted_only=False)
        )
        folders.addWidget(browser_lbl)
        status_row.addLayout(folders)
        return status_row

    def _on_status_folder_clicked(self, conn_id: str):
        """Explorer folder in the status row: mount, or open the mounted drive."""
        card = self._cards.get(conn_id)
        if card and card.is_mounted:
            self._on_open_explorer(conn_id)
            return
        # A successful mount switches an open edit form to the info panel, so
        # ask first when that would drop unsaved changes.
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD) and not self._guard_leave_form():
            return
        self._on_mount(conn_id)

    def _build_sysinfo_fullpanel(self, conn: Connection):
        """Fill the right panel content area with SystemInfoPanel (mounted state)."""
        from src.ui.system_info_panel import SystemInfoPanel
        try:
            sip = SystemInfoPanel(conn, parent=self._rp_content, settings=self._mgr.get_settings())
        except AttributeError:
            sip = SystemInfoPanel(conn, parent=self._rp_content)
        sip.setObjectName("sysinfoFullPanel")
        self._rp_layout.addWidget(sip)
        self._current_info_panel = sip

    def _open_cli_history_panel(self, conn_id: str):
        """Show the CLI history (Befehle + Sitzungen via NeoSSHWinManager-cli.exe) for a host."""
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            if not self._guard_leave_form():
                return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        # CLI-Zugriff existiert ohnehin nur für SSH-Hosts (im Edit-Formular
        # für FTP ausgeblendet) — Guard trotzdem der Konsistenz mit den
        # anderen SSH-only-Panels halber.
        if self._reject_ftp_action(conn, "ftp.ssh_unsupported"):
            return

        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        self._panel_mode = _PANEL_CLI_HISTORY
        self._panel_conn_id = conn_id

        card = self._cards.get(conn_id)
        if card:
            card.set_info_active(True)

        self._set_right_panel_header(tr("panel.header.clihistory"), conn.name.upper())
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(True)
        self._rp_mount_btn.setVisible(True)
        self._sync_rp_mount_button(conn_id)
        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(True)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(False)
        self._rp_edit_btn_bar.setVisible(False)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)
        self._build_cli_history_fullpanel(conn)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _build_cli_history_fullpanel(self, conn: Connection):
        """Fill the right panel content area with CliHistoryPanel."""
        from src.ui.cli_history_panel import CliHistoryPanel
        panel = CliHistoryPanel(conn, self._mgr, parent=self._rp_content, settings=self._mgr.get_settings())
        self._rp_layout.addWidget(panel)

    def _open_edit_panel(self, conn_id: str):
        """Show the inline edit form for the given connection."""
        if not self._guard_leave_form():
            return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return

        # Mounted hosts can be edited too: the form locks the connection fields.
        card = self._cards.get(conn_id)

        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        self._panel_mode = _PANEL_EDIT
        self._panel_conn_id = conn_id

        if card:
            card.set_info_active(True)

        self._set_right_panel_header(tr("addedit.edit_title"), tr("addedit.edit_title").upper())
        # Edit-Mode: only destructive/save/discard actions in header
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(False)
        self._rp_mount_btn.setVisible(False)
        self._rp_del_btn.setVisible(True)
        self._rp_del_btn.setEnabled(True)
        self._rp_save_top_btn.setVisible(True)
        self._rp_cancel_top_btn.setVisible(True)
        # Avoid duplicate close/discard UX (and double dirty-prompts)
        self._rp_close_btn.setVisible(False)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(False)
        self._rp_edit_btn_bar.setVisible(True)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)
        self._build_edit_form(conn)
        self._rp_help_btn.setVisible(True)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _open_add_panel(self):
        """Show the inline add-connection form."""
        if not self._guard_leave_form():
            return
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)
        if self._selected_id and self._selected_id in self._cards:
            card = self._cards[self._selected_id]
            card.setProperty("selected", False)
            card.style().unpolish(card)
            card.style().polish(card)
        self._selected_id = None
        self._panel_mode = _PANEL_ADD
        self._panel_conn_id = None

        self._set_right_panel_header(tr("addedit.add_title"), tr("addedit.add_title").upper())
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(False)
        self._rp_mount_btn.setVisible(False)
        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(True)
        self._rp_new_session_btn.setVisible(False)
        self._rp_btn_bar.setVisible(True)
        self._rp_edit_btn_bar.setVisible(False)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(True)
        self._terminal_area.setVisible(False)
        self._build_edit_form(None)
        self._rp_help_btn.setVisible(True)
        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _open_settings_panel(self):
        """Show the settings form full-screen. Toggle off if already open."""
        if not self._guard_leave_form():
            return
        if self._panel_mode == _PANEL_SETTINGS:
            # Ignore duplicate/rapid open requests while already in settings.
            return
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)
        self._panel_mode = _PANEL_SETTINGS
        self._panel_conn_id = None

        self._clear_fs_content()
        self._set_fullscreen_header(tr("main.settings"), tr("settings.title"), True)
        self._build_settings_form()
        self._settings_initial_snapshot = self._snapshot_settings_form()
        self._fs_btn_bar.setVisible(True)
        self._main_stack.setCurrentIndex(1)
        self._set_sidebar_active("settings")

    def _open_users_panel(self):
        """Show user management full-screen. Toggle off if already open."""
        if not self._guard_leave_form():
            return
        if self._panel_mode == _PANEL_USERS:
            self._nav_home()
            return
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)
        self._panel_mode = _PANEL_USERS
        self._panel_conn_id = None

        self._clear_fs_content()
        self._set_fullscreen_header(tr("main.users"), tr("users.title"), True)
        self._build_users_form()
        self._fs_btn_bar.setVisible(False)
        self._main_stack.setCurrentIndex(1)
        self._set_sidebar_active("users")
        self._settings_initial_snapshot = None

    def _build_profile_form(self):
        """Build the profile form for password change (available to all users)."""
        from src.auth_manager import AuthManager
        current_user = Session.current()
        if not current_user:
            return

        _theme = self._mgr.get_settings().theme or "dark"
        _is_light = (_theme == "light")
        self._fs_backdrop.show_field("profile", _is_light)
        _inp_bg    = "#ffffff"  if _is_light else dark_tone(_theme, "#0d1117")
        _inp_bdr   = "#c0cad6" if _is_light else dark_tone(_theme, "#30363d")
        _inp_fg    = "#1a2332" if _is_light else dark_tone(_theme, "#deebf7")
        _lbl_muted = "#5a6a7a" if _is_light else dark_tone(_theme, "#8fa4b8")
        _lbl_bold  = "#1a2332" if _is_light else dark_tone(_theme, "#deebf7")
        _inp_style = f"background-color: {_inp_bg}; border: 1px solid {_inp_bdr}; border-radius: 6px; padding: 8px; color: {_inp_fg};"

        body = QWidget()
        body.setObjectName("fullscreenForm")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body.setMinimumWidth(320)
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 24, 24, 24)
        v.setSpacing(16)

        # User info section
        _title_color  = "#1a2332" if _is_light else dark_tone(_theme, "#deebf7")
        _pill_bg      = current_accent()

        def _section_card(title: str, pill_text: str = ""):
            frame = QFrame()
            frame.setObjectName("fullscreenSectionCard")
            frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(12)

            head = QWidget()
            head_layout = QHBoxLayout(head)
            head_layout.setContentsMargins(0, 0, 0, 0)
            head_layout.setSpacing(10)

            head_title = PlainLabel(title)
            head_title.setStyleSheet(
                f"color: {_title_color}; font-size: 14px; font-weight: 700;"
            )
            head_layout.addWidget(head_title)
            head_layout.addStretch()

            if pill_text:
                pill = PlainLabel(pill_text)
                pill.setStyleSheet(
                    f"background-color: {_pill_bg}; color: {text_on_accent(_pill_bg)}; "
                    f"border-radius: 8px; padding: 2px 8px; "
                    f"font-size: 10px; font-weight: 700;"
                )
                head_layout.addWidget(pill)

            layout.addWidget(head)
            return frame, layout

        # User info card
        info_card, info_l = _section_card(tr("profile.user_info"), tr("profile.active"))
        
        username_row = QWidget()
        username_h = QHBoxLayout(username_row)
        username_h.setContentsMargins(0, 0, 0, 0)
        username_lbl = PlainLabel(tr("profile.username"))
        username_lbl.setStyleSheet(f"color: {_lbl_muted}; font-size: 12px;")
        username_val = PlainLabel(current_user.username)
        username_val.setStyleSheet(f"color: {_lbl_bold}; font-size: 14px; font-weight: 600;")
        username_h.addWidget(username_lbl)
        username_h.addWidget(username_val)
        username_h.addStretch()
        info_l.addWidget(username_row)

        role_row = QWidget()
        role_h = QHBoxLayout(role_row)
        role_h.setContentsMargins(0, 0, 0, 0)
        role_lbl = PlainLabel(tr("profile.role"))
        role_lbl.setStyleSheet(f"color: {_lbl_muted}; font-size: 12px;")
        role_val = PlainLabel(tr("profile.role.admin") if Session.is_admin() else tr("profile.role.user"))
        role_val.setStyleSheet("color: #00d464; font-size: 14px; font-weight: 600;" if Session.is_admin() else f"color: {_lbl_bold}; font-size: 14px; font-weight: 600;")
        role_h.addWidget(role_lbl)
        role_h.addWidget(role_val)
        role_h.addStretch()
        info_l.addWidget(role_row)

        v.addWidget(info_card)

        # Single-user mode: the app password is random and nobody knows it,
        # so it cannot be changed here. Setting one means switching to
        # multi-user login in the user management.
        if AuthManager.single_user_mode_enabled():
            su_card, su_l = _section_card(tr("profile.change_password"))
            su_hint = PlainLabel(tr("profile.single_user_hint"))
            su_hint.setWordWrap(True)
            su_hint.setStyleSheet(f"color: {_lbl_muted}; font-size: 12px;")
            su_l.addWidget(su_hint)
            v.addWidget(su_card)
            v.addStretch()
            self._fs_layout.addWidget(body)
            return

        # Password change card
        pw_card, pw_l = _section_card(tr("profile.change_password"))

        # Current password
        curr_pw_row = QWidget()
        curr_pw_v = QVBoxLayout(curr_pw_row)
        curr_pw_v.setContentsMargins(0, 0, 0, 0)
        curr_pw_v.setSpacing(4)
        curr_pw_lbl = PlainLabel(tr("chgpw.current"))
        curr_pw_lbl.setStyleSheet(f"color: {_lbl_muted}; font-size: 11px;")
        self._pf_curr_pw = QLineEdit()
        self._pf_curr_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self._pf_curr_pw.setStyleSheet(_inp_style)
        self._pf_curr_pw.setPlaceholderText(tr("chgpw.current"))
        curr_pw_v.addWidget(curr_pw_lbl)
        curr_pw_v.addWidget(self._pf_curr_pw)
        pw_l.addWidget(curr_pw_row)

        # New password
        new_pw_row = QWidget()
        new_pw_v = QVBoxLayout(new_pw_row)
        new_pw_v.setContentsMargins(0, 0, 0, 0)
        new_pw_v.setSpacing(4)
        new_pw_lbl = PlainLabel(tr("chgpw.new"))
        new_pw_lbl.setStyleSheet(f"color: {_lbl_muted}; font-size: 11px;")
        self._pf_new_pw = QLineEdit()
        self._pf_new_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self._pf_new_pw.setStyleSheet(_inp_style)
        self._pf_new_pw.setPlaceholderText(tr("chgpw.new"))
        new_pw_v.addWidget(new_pw_lbl)
        new_pw_v.addWidget(self._pf_new_pw)
        pw_l.addWidget(new_pw_row)

        # Confirm password
        conf_pw_row = QWidget()
        conf_pw_v = QVBoxLayout(conf_pw_row)
        conf_pw_v.setContentsMargins(0, 0, 0, 0)
        conf_pw_v.setSpacing(4)
        conf_pw_lbl = PlainLabel(tr("chgpw.confirm"))
        conf_pw_lbl.setStyleSheet(f"color: {_lbl_muted}; font-size: 11px;")
        self._pf_conf_pw = QLineEdit()
        self._pf_conf_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self._pf_conf_pw.setStyleSheet(_inp_style)
        self._pf_conf_pw.setPlaceholderText(tr("chgpw.confirm"))
        conf_pw_v.addWidget(conf_pw_lbl)
        conf_pw_v.addWidget(self._pf_conf_pw)
        pw_l.addWidget(conf_pw_row)

        # Error label
        self._pf_error_lbl = PlainLabel("")
        self._pf_error_lbl.setStyleSheet("color: #ef4444; font-size: 12px;")
        self._pf_error_lbl.hide()
        pw_l.addWidget(self._pf_error_lbl)

        # Save button
        save_btn = QPushButton(tr("dialog.save"))
        save_btn.setObjectName("primaryBtn")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._save_profile_form)
        pw_l.addWidget(save_btn)

        v.addWidget(pw_card)
        v.addStretch()

        self._fs_layout.addWidget(body)

    def _save_profile_form(self):
        """Save password change from profile form."""
        from src.auth_manager import AuthManager
        current_user = Session.current()
        if not current_user:
            return

        curr_pw = self._pf_curr_pw.text()
        new_pw = self._pf_new_pw.text()
        conf_pw = self._pf_conf_pw.text()

        # Validation
        if not curr_pw:
            self._pf_error_lbl.setText(tr("chgpw.wrong_old"))
            self._pf_error_lbl.show()
            return

        if len(new_pw) < 8:
            self._pf_error_lbl.setText(tr("chgpw.new_min"))
            self._pf_error_lbl.show()
            return

        if new_pw != conf_pw:
            self._pf_error_lbl.setText(tr("chgpw.mismatch"))
            self._pf_error_lbl.show()
            return

        # Try to change password
        try:
            if AuthManager.change_password(current_user.id, curr_pw, new_pw):
                self._pf_error_lbl.setStyleSheet("color: #00d464; font-size: 12px;")
                self._pf_error_lbl.setText(tr("chgpw.success"))
                self._pf_error_lbl.show()
                self._pf_curr_pw.clear()
                self._pf_new_pw.clear()
                self._pf_conf_pw.clear()
                QTimer.singleShot(2000, lambda: self._nav_home())
            else:
                self._pf_error_lbl.setStyleSheet("color: #ef4444; font-size: 12px;")
                self._pf_error_lbl.setText(tr("chgpw.wrong_old"))
                self._pf_error_lbl.show()
        except Exception as e:
            self._pf_error_lbl.setStyleSheet("color: #ef4444; font-size: 12px;")
            self._pf_error_lbl.setText(str(e))
            self._pf_error_lbl.show()

    def _open_profile_panel(self):
        """Show user profile panel for password change."""
        if self._panel_mode == _PANEL_PROFILE:
            self._nav_home()
            return
        if not self._guard_leave_form():
            return
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)
        self._panel_mode = _PANEL_PROFILE
        self._panel_conn_id = None

        self._clear_fs_content()
        self._set_fullscreen_header(tr("main.profile"), tr("profile.title"), True)
        self._build_profile_form()
        self._fs_btn_bar.setVisible(False)
        self._main_stack.setCurrentIndex(1)
        self._set_sidebar_active("profile")
        self._settings_initial_snapshot = None

    def _build_users_form(self):
        from src.auth_manager import AuthManager
        from src.database import get_connection
        from src.crypto import is_keyring_available

        users = AuthManager.list_users()
        current_user = Session.current()
        current_id = current_user.id if current_user else None
        self._fs_backdrop.show_field("users", is_light(self._mgr.get_settings().theme))
        current_username = current_user.username if current_user else ""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT user_id, COUNT(*) AS count FROM connections GROUP BY user_id"
            ).fetchall()
        connection_counts = {row["user_id"]: row["count"] for row in rows}

        body = QWidget()
        body.setObjectName("fullscreenForm")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body.setMinimumWidth(320)
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 24, 24, 24)
        v.setSpacing(16)

        def _section_card(title: str, pill_text: str = ""):
            frame = QFrame()
            frame.setObjectName("fullscreenSectionCard")
            frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(12)

            head = QWidget()
            head_layout = QHBoxLayout(head)
            head_layout.setContentsMargins(0, 0, 0, 0)
            head_layout.setSpacing(10)

            head_title = PlainLabel(title)
            head_title.setObjectName("connectionsTitle")
            head_layout.addWidget(head_title)
            head_layout.addStretch(1)
            if pill_text:
                head_layout.addWidget(self._pill_label(pill_text), 0, Qt.AlignmentFlag.AlignVCenter)

            layout.addWidget(head)
            return frame, layout

        hero = QFrame()
        hero.setObjectName("dialogHeroCard")
        hero_l = QHBoxLayout(hero)
        hero_l.setContentsMargins(22, 18, 22, 18)
        hero_l.setSpacing(14)

        hero_copy = QWidget()
        hero_copy_layout = QVBoxLayout(hero_copy)
        hero_copy_layout.setContentsMargins(0, 0, 0, 0)
        hero_copy_layout.setSpacing(6)
        hero_copy_layout.addWidget(self._section_label(tr("users.section.users")))

        lead = PlainLabel(tr("dialog.lead.users"))
        lead.setObjectName("connectionsTitle")
        lead.setWordWrap(True)
        hero_copy_layout.addWidget(lead)

        hero_l.addWidget(hero_copy, 1)

        summary = self._pill_label(
            tr("users.summary", users=len(users), admins=sum(1 for user in users if user["is_admin"]))
        )
        hero_l.addWidget(summary, 0, Qt.AlignmentFlag.AlignTop)
        v.addWidget(hero)

        # Login mode. Switching keeps the account id and its encryption key,
        # so connections and settings stay as they are.
        mode_card, mode_layout = _section_card(tr("users.mode.title"))
        if AuthManager.single_user_mode_enabled():
            mode_hint = PlainLabel(tr("users.mode.single_hint"))
            mode_hint.setObjectName("hintLabel")
            mode_hint.setWordWrap(True)
            mode_layout.addWidget(mode_hint)

            mode_layout.addWidget(self._field_label(tr("users.placeholder.username")))
            self._um_username = QLineEdit()
            self._um_username.setPlaceholderText(tr("users.placeholder.username"))
            mode_layout.addWidget(self._um_username)

            mode_layout.addWidget(self._field_label(tr("users.placeholder.password")))
            self._um_password = QLineEdit()
            self._um_password.setPlaceholderText(tr("users.placeholder.password"))
            self._um_password.setEchoMode(QLineEdit.EchoMode.Password)
            mode_layout.addWidget(self._um_password)

            mode_layout.addWidget(self._field_label(tr("login.pw_confirm")))
            self._um_password2 = QLineEdit()
            self._um_password2.setPlaceholderText(tr("login.pw_repeat"))
            self._um_password2.setEchoMode(QLineEdit.EchoMode.Password)
            self._um_password2.returnPressed.connect(self._migrate_single_user_to_multi)
            mode_layout.addWidget(self._um_password2)

            self._um_error = PlainLabel("")
            self._um_error.setObjectName("errorLabel")
            self._um_error.setWordWrap(True)
            self._um_error.setVisible(False)
            mode_layout.addWidget(self._um_error)

            mode_btn = QPushButton(tr("users.mode.enable_multi"))
            mode_btn.setObjectName("primaryBtn")
            mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            mode_btn.clicked.connect(self._migrate_single_user_to_multi)
            mode_layout.addWidget(mode_btn)

            # A single account: no user list, no "create user" form
            v.addWidget(mode_card)
            v.addStretch()
            self._fs_layout.addWidget(body, stretch=1)
            return

        mode_hint = PlainLabel(tr("users.mode.multi_hint"))
        mode_hint.setObjectName("hintLabel")
        mode_hint.setWordWrap(True)
        mode_layout.addWidget(mode_hint)

        keyring_available = is_keyring_available()
        mode_btn = QPushButton(tr("users.mode.enable_single"))
        mode_btn.setObjectName("secondaryBtn")
        mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mode_btn.setEnabled(keyring_available and len(users) <= 1)
        mode_btn.clicked.connect(self._enable_single_user_mode)
        mode_layout.addWidget(mode_btn)

        if not keyring_available or len(users) > 1:
            notice = PlainLabel(
                tr("login.single_unavailable_keyring") if not keyring_available
                else tr("login.single_unavailable_users")
            )
            notice.setObjectName("hintLabel")
            notice.setWordWrap(True)
            mode_layout.addWidget(notice)

        columns = QHBoxLayout()
        columns.setSpacing(16)

        list_card, list_layout = _section_card(tr("users.section.users"), current_username)

        for u in users:
            uid = u["id"]
            name = u["username"]
            is_me = uid == current_id
            connection_count = int(connection_counts.get(uid, 0))
            count_text = tr("users.connections.one", n=connection_count) if connection_count == 1 else tr("users.connections.many", n=connection_count)

            row = QFrame()
            row.setObjectName("userBox")
            row.setProperty("current", "true" if is_me else "false")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(14, 12, 14, 12)
            rl.setSpacing(10)

            avatar = PlainLabel(name[:2].upper())
            avatar.setObjectName("userAvatar")
            avatar.setProperty("admin", "true" if u["is_admin"] else "false")
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar.setFixedSize(QSize(46, 46))
            rl.addWidget(avatar)

            meta = QWidget()
            meta_l = QVBoxLayout(meta)
            meta_l.setContentsMargins(0, 0, 0, 0)
            meta_l.setSpacing(4)

            header_row = QHBoxLayout()
            header_row.setContentsMargins(0, 0, 0, 0)
            header_row.setSpacing(8)

            name_lbl = PlainLabel(name)
            name_lbl.setObjectName("userRowName")
            header_row.addWidget(name_lbl)

            role_badge = PlainLabel(tr("users.admin") if u["is_admin"] else tr("users.role.member"))
            role_badge.setObjectName("userRoleBadge")
            if u["is_admin"]:
                role_badge.setProperty("variant", "accent")
            header_row.addWidget(role_badge)

            if is_me:
                you_badge = PlainLabel(tr("users.badge.you"))
                you_badge.setObjectName("userRoleBadge")
                you_badge.setProperty("variant", "accent")
                header_row.addWidget(you_badge)

            header_row.addStretch(1)
            meta_l.addLayout(header_row)

            sub_lbl = PlainLabel(count_text)
            sub_lbl.setObjectName("userMetaSub")
            meta_l.addWidget(sub_lbl)

            rl.addWidget(meta, stretch=1)

            if not is_me:
                if Session.is_admin():
                    rst_btn = QPushButton()
                    rst_btn.setObjectName("rpHeaderBtn")
                    rst_btn.setFixedSize(QSize(32, 32))
                    rst_btn.setIcon(svg_icon("rotate-cw", "#aab4c4", 15))
                    rst_btn.setIconSize(QSize(15, 15))
                    rst_btn.setToolTip(tr("users.tooltip.reset_pw", name=name))
                    rst_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    rst_btn.clicked.connect(lambda _, i=uid, n=name: self._uf_reset_password(i, n))
                    rl.addWidget(rst_btn)

                del_btn = QPushButton()
                del_btn.setObjectName("rpHeaderBtn")
                del_btn.setFixedSize(QSize(32, 32))
                del_btn.setIcon(svg_icon("trash", "#ef4444", 15))
                del_btn.setIconSize(QSize(15, 15))
                del_btn.setToolTip(tr("users.tooltip.delete", name=name))
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.clicked.connect(lambda _, i=uid, n=name: self._uf_delete_user(i, n))
                rl.addWidget(del_btn)

            list_layout.addWidget(row)

        create_card, create_layout = _section_card(tr("users.section.new"))

        create_layout.addWidget(self._field_label(tr("users.placeholder.username")))
        self._uf_username = QLineEdit()
        self._uf_username.setPlaceholderText(tr("users.placeholder.username"))
        create_layout.addWidget(self._uf_username)

        create_layout.addWidget(self._field_label(tr("users.placeholder.password")))
        self._uf_password = QLineEdit()
        self._uf_password.setPlaceholderText(tr("users.placeholder.password"))
        self._uf_password.setEchoMode(QLineEdit.EchoMode.Password)
        create_layout.addWidget(self._uf_password)

        self._uf_is_admin = QCheckBox(tr("users.admin"))
        create_layout.addWidget(self._uf_is_admin)

        create_btn = QPushButton(tr("users.create"))
        create_btn.setObjectName("primaryBtn")
        create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        create_btn.clicked.connect(self._uf_add_user)
        create_layout.addWidget(create_btn)


        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.addWidget(list_card, 0, Qt.AlignmentFlag.AlignTop)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(16)
        right_col.addWidget(create_card, 0, Qt.AlignmentFlag.AlignTop)
        right_col.addWidget(mode_card, 0, Qt.AlignmentFlag.AlignTop)
        right_col.addStretch(1)

        columns.addLayout(left_col, 6)
        columns.addLayout(right_col, 5)
        v.addLayout(columns)

        v.addStretch()
        self._fs_layout.addWidget(body, stretch=1)

    def _rebuild_users_panel(self):
        """Rebuild the open users panel (_open_users_panel would close it)."""
        self._sync_profile_btn()
        self._panel_mode = None
        self._open_users_panel()

    def _sync_profile_btn(self):
        """The profile only offers a password change, which single-user mode
        does not have: hide its sidebar button there."""
        from src.auth_manager import AuthManager
        self._sb_profile_btn.setVisible(not AuthManager.single_user_mode_enabled())

    def _enable_single_user_mode(self):
        from src.auth_manager import AuthManager, SingleUserModeError
        if not StyledMessageBox.question(
            self, tr("users.mode.title"), tr("users.mode.enable_single_confirm"),
            yes_text=tr("users.mode.enable_single"), no_text=tr("dialog.cancel")
        ):
            return
        try:
            # Same account id and encryption key: self._mgr stays valid.
            self._user = AuthManager.enable_single_user_mode()
        except Exception as e:
            self._set_status(SingleUserModeError.text_for(e))
            return
        self._rebuild_users_panel()

    def _migrate_single_user_to_multi(self):
        from src.auth_manager import AuthManager, SingleUserModeError
        username = self._um_username.text().strip()
        pw = self._um_password.text()

        def _error(msg: str):
            self._um_error.setText(f"⚠ {msg}")
            self._um_error.setVisible(True)

        if len(username) < 3:
            _error(tr("users.username_min"))
            return
        if len(pw) < 8:  # NIST SP 800-63B minimum, as for every other account
            _error(tr("users.password_min"))
            return
        if pw != self._um_password2.text():
            _error(tr("login.passwords_differ"))
            self._um_password2.clear()
            self._um_password2.setFocus()
            return
        try:
            self._user = AuthManager.migrate_single_user_to_multi_user(username, pw)
        except Exception as e:
            _error(SingleUserModeError.text_for(e))
            return
        StyledMessageBox.information(
            self, tr("users.mode.title"), tr("users.mode.multi_done", name=username)
        )
        self._rebuild_users_panel()

    def _uf_add_user(self):
        from src.auth_manager import AuthManager
        username = self._uf_username.text().strip()
        pw = self._uf_password.text()
        if not username or len(username) < 3:
            self._set_status(tr("users.username_min"))
            return
        if len(pw) < 8:  # SECURITY FIX: NIST SP 800-63B minimum is 8
            self._set_status(tr("users.password_min"))
            return
        import sqlite3
        try:
            AuthManager.register(username, pw, is_admin=self._uf_is_admin.isChecked())
            self._open_users_panel()
        except sqlite3.IntegrityError:
            # users.username is UNIQUE (case-insensitive)
            self._set_status(tr("users.username_taken"))
        except Exception as e:
            self._set_status(str(e))

    def _uf_delete_user(self, user_id: str, username: str):
        from src.auth_manager import AuthManager
        if StyledMessageBox.question(
            self, tr("users.delete.title"),
            tr("users.delete.confirm", name=username),
            yes_text=tr("main.delete"), no_text=tr("dialog.cancel"), destructive=True
        ):
            AuthManager.delete_user(user_id)
            self._open_users_panel()

    def _uf_reset_password(self, user_id: str, username: str):
        from src.auth_manager import AuthManager
        if not StyledMessageBox.question(
            self, tr("users.reset.title"),
            tr("users.reset.confirm", name=username),
            yes_text=tr("users.reset.title"), no_text=tr("dialog.cancel"), destructive=True
        ):
            return
        new_pw = AuthManager.admin_reset_password(user_id)
        if not new_pw:
            self._set_status(tr("users.not_found"))
            return
        StyledMessageBox.information(
            self, tr("users.reset.new_title"),
            tr("users.reset.new_msg", name=username, pw=new_pw)
        )

    # ------------------------------------------------------------------
    # Edit form (add + edit)
    # ------------------------------------------------------------------

    def _section_label(self, text: str) -> QLabel:
        lbl = PlainLabel(text)
        lbl.setObjectName("rpSectionLabel")
        return lbl

    def _field_label(self, text: str) -> QLabel:
        lbl = PlainLabel(text)
        lbl.setObjectName("fieldLabel")
        return lbl

    def _field_help_btn(self, anchor: str, page: str = "connections") -> QPushButton:
        """A small "?" that opens the docs at *page*#*anchor*."""
        theme = self._mgr.get_settings().theme or "dark"
        btn = QPushButton()
        btn.setObjectName("fieldHelpBtn")
        btn.setFixedSize(QSize(16, 16))
        btn.setIcon(svg_icon("circle-help", "#6a7a8a" if is_light(theme) else dark_tone(theme, "#8fa4b8"), 12))
        btn.setIconSize(QSize(12, 12))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip(tr("help.field_tooltip"))
        btn.setAccessibleName(tr("help.field_tooltip"))
        btn.clicked.connect(lambda: open_help(page, anchor))
        return btn

    def _section_with_help(self, text: str, anchor: str) -> QWidget:
        """A section label with a help "?" beside it."""
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        hl.addWidget(self._section_label(text))
        hl.addWidget(self._field_help_btn(anchor), 0, Qt.AlignmentFlag.AlignVCenter)
        hl.addStretch()
        return w

    def _pill_label(self, text: str) -> QLabel:
        lbl = PlainLabel(text)
        lbl.setObjectName("connectionsBadge")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        return lbl

    def _divider(self) -> QFrame:
        f = QFrame()
        f.setObjectName("divider")
        f.setFixedHeight(1)
        return f

    def _build_edit_form(self, conn):
        """Build add/edit form inside right panel content area."""
        from src.drive_utils import (
            assignable_letters, get_available_drives, get_used_drives, norm_letter,
        )

        is_edit = conn is not None

        def _ef_field(label_text, input_widget, help_anchor=None):
            """A field frame; *help_anchor*: a "?" beside the label that opens
            the docs at that field."""
            container = QFrame()
            container.setObjectName("rpInfoField")
            container.setFixedHeight(54)
            vl = QVBoxLayout(container)
            vl.setContentsMargins(16, 8, 16, 8)
            vl.setSpacing(4)
            lbl = PlainLabel(label_text.upper())
            lbl.setObjectName("rpFieldLabelCaps")
            if help_anchor:
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(4)
                row.addWidget(lbl)
                row.addWidget(self._field_help_btn(help_anchor))
                row.addStretch()
                vl.addLayout(row)
            else:
                vl.addWidget(lbl)
            vl.addWidget(input_widget)
            return container

        def _ef_field_pair(label1, widget1, label2, widget2, s1=2, s2=1, help1=None, help2=None):
            wrapper = QWidget()
            hl = QHBoxLayout(wrapper)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            hl.addWidget(_ef_field(label1, widget1, help1), stretch=s1)
            hl.addWidget(_ef_field(label2, widget2, help2), stretch=s2)
            return wrapper

        body = QWidget()
        body.setMinimumWidth(268)
        v = QVBoxLayout(body)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(8)

        # Status badge — identical to info panel so the transition feels seamless
        if is_edit:
            _theme = self._mgr.get_settings().theme or "dark"
            is_mounted = (conn.id in self._cards and self._cards[conn.id].is_mounted)
            v.addLayout(self._build_status_row(conn, is_mounted, _theme))
            v.addSpacing(8)

            # Mounted: connection fields are locked (see _ef_set_mount_lock);
            # the banner says why. Shown/hidden by _ef_set_mount_lock.
            self._ef_lock_banner = PlainLabel(tr("edit.mounted_banner"))
            self._ef_lock_banner.setWordWrap(True)
            self._ef_lock_banner.setStyleSheet(
                f"background-color: {accent_tone('rgba(0, 119, 182, 0.12)')};"
                f"border: 1px solid {accent_tone('rgba(0, 119, 182, 0.35)')};"
                "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 600;"
            )
            self._ef_lock_banner.setVisible(False)
            v.addWidget(self._ef_lock_banner)

            # DEBUG mode: nothing is locked, but editing a mounted host is risky
            # (changing path/drive letter while mounted can leave things inconsistent).
            if is_mounted and self._mgr.get_settings().debug_mode:
                warn = PlainLabel(tr("edit.debug_warning"))
                warn.setWordWrap(True)
                warn.setStyleSheet(
                    "background-color: rgba(255, 180, 0, 0.15);"
                    "border: 1px solid rgba(255, 180, 0, 0.35);"
                    "border-radius: 8px; padding: 8px 12px;"
                    "color: #d89000; font-size: 12px; font-weight: 600;"
                )
                v.addWidget(warn)
                v.addSpacing(8)

        # Template selector (add mode only)
        self._ef_template_btn = None
        self._ef_templates = []
        if not is_edit:
            _templates = self._mgr.get_templates()
            if _templates:
                self._ef_templates = _templates
                v.addWidget(self._section_with_help(tr("addedit.section.template"), "field-template"))
                self._ef_template_btn = QPushButton(tr("addedit.template.none"))
                self._ef_template_btn.setObjectName("secondaryBtn")
                self._ef_template_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                self._ef_template_btn.clicked.connect(self._ef_show_template_dropdown)
                v.addWidget(self._ef_template_btn)
                _hint = PlainLabel(tr("addedit.template.hint"))
                _hint.setObjectName("hintLabel")
                v.addWidget(_hint)
                v.addSpacing(4)

        # Import (add mode only): take the sites over from FileZilla
        if not is_edit:
            v.addWidget(self._section_label(tr("addedit.section.import")))
            fz_btn = QPushButton(tr("import.fz.button"))
            fz_btn.setObjectName("secondaryBtn")
            fz_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            fz_btn.clicked.connect(lambda: self._import_from_filezilla())
            v.addWidget(fz_btn)
            _fz_hint = PlainLabel(tr("import.fz.hint"))
            _fz_hint.setObjectName("hintLabel")
            _fz_hint.setWordWrap(True)
            v.addWidget(_fz_hint)
            from src.ui.dialogs.filezilla_import_dialog import (
                PuttyImportDialog, SshConfigImportDialog,
            )
            _other = QHBoxLayout()
            _other.setSpacing(8)
            for _text, _cls in ((tr("import.ssh.button"), SshConfigImportDialog),
                                (tr("import.putty.button"), PuttyImportDialog)):
                _btn = QPushButton(_text)
                _btn.setObjectName("secondaryBtn")
                _btn.setCursor(Qt.CursorShape.PointingHandCursor)
                _btn.clicked.connect(lambda _checked=False, c=_cls: self._import_from_filezilla(c))
                _other.addWidget(_btn)
            v.addLayout(_other)
            _other_hint = PlainLabel(tr("import.other.hint"))
            _other_hint.setObjectName("hintLabel")
            _other_hint.setWordWrap(True)
            v.addWidget(_other_hint)
            v.addSpacing(4)

        # General
        v.addWidget(self._section_label(tr("addedit.section.general")))
        self._ef_name = QLineEdit(conn.name if is_edit else "")
        self._ef_name.setPlaceholderText(tr("addedit.placeholder.name"))
        v.addWidget(_ef_field(tr("addedit.label.name"), self._ef_name, "field-name"))

        # Protocol: decides which transport the file browser uses and whether
        # the SSH-only fields below (key, drive letter, CLI, PuTTY) apply.
        self._ef_protocol = NoWheelComboBox()
        self._ef_protocol.addItem(tr("addedit.protocol.sftp"), PROTOCOL_SFTP)
        self._ef_protocol.addItem(tr("addedit.protocol.ftps"), PROTOCOL_FTPS)
        self._ef_protocol.addItem(tr("addedit.protocol.ftp"), PROTOCOL_FTP)
        if is_edit:
            idx = self._ef_protocol.findData(conn.protocol)
            if idx >= 0:
                self._ef_protocol.setCurrentIndex(idx)
        v.addWidget(_ef_field(tr("addedit.label.protocol"), self._ef_protocol, "field-protocol"))

        self._ef_host = QLineEdit(conn.host if is_edit else "")
        self._ef_host.setPlaceholderText("192.168.1.1")
        self._ef_port = NoWheelSpinBox()
        self._ef_port.setRange(1, 65535)
        self._ef_port.setValue(conn.port if is_edit else 22)
        v.addWidget(_ef_field_pair(tr("addedit.label.host"), self._ef_host,
                                   tr("addedit.label.port"), self._ef_port, 2, 1,
                                   "field-host", "field-port"))

        self._ef_user = QLineEdit(conn.user if is_edit else "")
        self._ef_user.setPlaceholderText("root")
        v.addWidget(_ef_field(tr("addedit.label.user"), self._ef_user, "field-user"))

        # Auth
        v.addSpacing(4)
        v.addWidget(self._section_label(tr("addedit.section.auth")))
        self._ef_auth = NoWheelComboBox()
        self._ef_auth.addItem(tr("addedit.auth.password"), "password")
        self._ef_auth.addItem(tr("addedit.auth.key"), "key")
        self._ef_auth.addItem(tr("addedit.auth.ask"), "ask")
        if is_edit:
            idx = self._ef_auth.findData(conn.auth_method)
            if idx >= 0:
                self._ef_auth.setCurrentIndex(idx)
        v.addWidget(_ef_field(tr("addedit.label.method"), self._ef_auth, "field-auth-method"))

        self._ef_pw = QLineEdit(conn.password if is_edit else "")
        self._ef_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self._ef_pw.setPlaceholderText("••••••••")
        self._ef_pw.setStyleSheet("font-size: 8px; letter-spacing: 2px;")
        v.addWidget(_ef_field(tr("addedit.label.password"), self._ef_pw, "field-password"))

        key_container = QWidget()
        key_hl = QHBoxLayout(key_container)
        key_hl.setContentsMargins(0, 0, 0, 0)
        key_hl.setSpacing(6)
        self._ef_key = QLineEdit(conn.key_path if is_edit else "")
        self._ef_key.setPlaceholderText("C:/Users/user/.ssh/id_rsa")
        key_hl.addWidget(self._ef_key, stretch=1)
        self._ef_key_browse_btn = QPushButton("…")
        self._ef_key_browse_btn.setFixedWidth(28)
        self._ef_key_browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ef_key_browse_btn.clicked.connect(self._ef_browse_key)
        key_hl.addWidget(self._ef_key_browse_btn)
        self._ef_key_field = _ef_field(tr("addedit.label.key"), key_container, "field-key")
        v.addWidget(self._ef_key_field)
        # A key made here and put on the server (saved connections only)
        self._ef_keysetup_btn = None
        if is_edit and not conn.is_template:
            self._ef_keysetup_btn = QPushButton(tr("keysetup.button"))
            self._ef_keysetup_btn.setObjectName("secondaryBtn")
            self._ef_keysetup_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._ef_keysetup_btn.setToolTip(tr("keysetup.tooltip"))
            self._ef_keysetup_btn.clicked.connect(self._ef_setup_key)
            v.addWidget(self._ef_keysetup_btn, 0, Qt.AlignmentFlag.AlignLeft)

        # FTP options — only meaningful for FTP/FTPS, hidden for SFTP
        self._ef_ftp_widget = QWidget()
        ftp_v = QVBoxLayout(self._ef_ftp_widget)
        ftp_v.setContentsMargins(0, 4, 0, 0)
        ftp_v.setSpacing(6)
        ftp_v.addWidget(self._section_with_help(tr("addedit.section.ftp"), "field-ftp-options"))

        self._ef_ftp_plain_warning = PlainLabel(tr("addedit.ftp.plain_warning"))
        self._ef_ftp_plain_warning.setWordWrap(True)
        self._ef_ftp_plain_warning.setStyleSheet(
            "background-color: rgba(255, 180, 0, 0.15);"
            "border: 1px solid rgba(255, 180, 0, 0.35);"
            "border-radius: 8px; padding: 8px 12px;"
            "color: #d89000; font-size: 12px; font-weight: 600;"
        )
        ftp_v.addWidget(self._ef_ftp_plain_warning)

        self._ef_ftp_implicit = QCheckBox(tr("addedit.ftp.implicit"))
        self._ef_ftp_implicit.setChecked(conn.ftp_implicit_tls if is_edit else False)
        self._ef_ftp_implicit.toggled.connect(self._ef_on_protocol_changed)
        self._ef_ftp_implicit_hint = self._field_label(tr("addedit.ftp.implicit.hint"))
        self._ef_ftp_implicit_hint.setWordWrap(True)
        ftp_v.addWidget(self._ef_ftp_implicit)
        ftp_v.addWidget(self._ef_ftp_implicit_hint)

        self._ef_ftp_verify = QCheckBox(tr("addedit.ftp.verify_cert"))
        self._ef_ftp_verify.setChecked(conn.ftp_verify_cert if is_edit else True)
        self._ef_ftp_verify_hint = self._field_label(tr("addedit.ftp.verify_cert.hint"))
        self._ef_ftp_verify_hint.setWordWrap(True)
        ftp_v.addWidget(self._ef_ftp_verify)
        ftp_v.addWidget(self._ef_ftp_verify_hint)

        self._ef_ftp_passive = QCheckBox(tr("addedit.ftp.passive"))
        self._ef_ftp_passive.setChecked(conn.ftp_passive if is_edit else True)
        _passive_hint = self._field_label(tr("addedit.ftp.passive.hint"))
        _passive_hint.setWordWrap(True)
        ftp_v.addWidget(self._ef_ftp_passive)
        ftp_v.addWidget(_passive_hint)

        _ftp_hint = self._field_label(tr("addedit.ftp.hint"))
        _ftp_hint.setWordWrap(True)
        ftp_v.addWidget(_ftp_hint)
        v.addWidget(self._ef_ftp_widget)

        # Path & Drive
        v.addSpacing(4)
        v.addWidget(self._section_label(tr("addedit.section.path")))
        self._ef_path = QLineEdit(conn.remote_path if is_edit else "/")
        self._ef_path.setPlaceholderText("/home/user")
        self._ef_drive = NoWheelComboBox()
        used = [c.drive_letter for c in self._mgr.get_all()
                if not c.is_ftp and (not is_edit or c.id != conn.id)]
        if self._mgr.get_settings().allow_shared_drive_letters:
            # Letters may be shared: every letter, whoever else uses it. A
            # taken letter is resolved when mounting.
            letters = assignable_letters()
        else:
            letters = get_available_drives(exclude=used)
        own = norm_letter(conn.drive_letter) if is_edit else None
        if own and own not in letters:
            letters.append(own)     # the host's own letter is always offered
        for letter in sorted(set(letters)):
            self._ef_drive.addItem(letter, letter)
        if own:
            self._ef_drive.setCurrentIndex(self._ef_drive.findData(own))
        else:
            # New host: the first letter that is free and not used by a host.
            busy = set(get_used_drives()) | {norm_letter(u) for u in used}
            free = [l for l in sorted(set(letters)) if l not in busy]
            if free:
                self._ef_drive.setCurrentIndex(self._ef_drive.findData(free[0]))
        # Same layout as _ef_field_pair, but the drive half stays addressable so
        # it can be hidden for FTP connections (they are never mounted).
        path_row = QWidget()
        path_hl = QHBoxLayout(path_row)
        path_hl.setContentsMargins(0, 0, 0, 0)
        path_hl.setSpacing(8)
        self._ef_drive_field = _ef_field(tr("addedit.label.drive"), self._ef_drive, "field-drive-letter")
        path_hl.addWidget(_ef_field(tr("addedit.label.path"), self._ef_path, "field-remote-path"), stretch=3)
        path_hl.addWidget(self._ef_drive_field, stretch=1)
        v.addWidget(path_row)
        # Where the files are is the question asked most: a tip right here.
        path_hint = self._field_label(tr("addedit.path.hint"))
        path_hint.setWordWrap(True)
        v.addWidget(path_hint)

        # CLI
        v.addSpacing(4)
        self._ef_cli_section = self._section_with_help(tr("addedit.section.cli"), "field-cli-access")
        v.addWidget(self._ef_cli_section)
        self._ef_cli_cb = QCheckBox(tr("addedit.cli.enable"))
        self._ef_cli_cb.setChecked(conn.cli_access_enabled if is_edit else False)
        self._ef_cli_cb.toggled.connect(self._ef_cli_toggle)
        v.addWidget(self._ef_cli_cb)

        self._ef_cli_widget = QWidget()
        cli_inner = QVBoxLayout(self._ef_cli_widget)
        cli_inner.setContentsMargins(0, 4, 0, 0)
        cli_inner.setSpacing(4)
        cli_key_row = QHBoxLayout()
        cli_key_row.setSpacing(4)
        self._ef_cli_key = QLineEdit(conn.cli_access_key or "" if is_edit else "")
        self._ef_cli_key.setReadOnly(True)
        self._ef_cli_key.setPlaceholderText(tr("addedit.cli.none"))
        cli_key_row.addWidget(self._ef_cli_key, stretch=1)
        self._ef_cli_copy_btn = QPushButton()
        self._ef_cli_copy_btn.setObjectName("rpHeaderBtn")
        self._ef_cli_copy_btn.setFixedSize(32, 32)
        self._ef_cli_copy_btn.setIcon(svg_icon("copy", "#aab4c4", 15))
        self._ef_cli_copy_btn.setIconSize(QSize(15, 15))
        self._ef_cli_copy_btn.setToolTip(tr("addedit.cli.copy"))
        self._ef_cli_copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ef_cli_copy_btn.clicked.connect(self._ef_copy_cli_key)
        cli_key_row.addWidget(self._ef_cli_copy_btn)
        self._ef_cli_gen_btn = QPushButton()
        self._ef_cli_gen_btn.setObjectName("rpHeaderBtn")
        self._ef_cli_gen_btn.setFixedSize(32, 32)
        self._ef_cli_gen_btn.setIcon(svg_icon("refresh", "#aab4c4", 15))
        self._ef_cli_gen_btn.setIconSize(QSize(15, 15))
        self._ef_cli_gen_btn.setToolTip(tr("addedit.cli.generate"))
        self._ef_cli_gen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ef_cli_gen_btn.clicked.connect(self._ef_generate_new_cli_key)
        cli_key_row.addWidget(self._ef_cli_gen_btn)
        cli_inner.addLayout(cli_key_row)
        self._ef_cli_widget.setVisible(conn.cli_access_enabled if is_edit else False)
        v.addWidget(self._ef_cli_widget)

        if is_edit and conn.cli_access_enabled and not conn.cli_access_key:
            self._ef_generate_new_cli_key()

        # PuTTY (only when enabled globally)
        s = self._mgr.get_settings()
        self._ef_putty_widget = None
        if s.use_putty:
            self._ef_putty_widget = QWidget()
            putty_v = QVBoxLayout(self._ef_putty_widget)
            putty_v.setContentsMargins(0, 4, 0, 0)
            putty_v.setSpacing(6)
            putty_v.addWidget(self._section_label("PuTTY"))
            putty_container = QWidget()
            putty_hl = QHBoxLayout(putty_container)
            putty_hl.setContentsMargins(0, 0, 0, 0)
            putty_hl.setSpacing(6)
            self._ef_putty_key = QLineEdit(conn.putty_key_path if is_edit else "")
            self._ef_putty_key.setPlaceholderText("C:/Users/user/.ssh/id_rsa.ppk")
            putty_hl.addWidget(self._ef_putty_key, stretch=1)
            putty_browse_btn = QPushButton("…")
            putty_browse_btn.setFixedWidth(28)
            putty_browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            putty_browse_btn.clicked.connect(self._ef_browse_putty_key)
            putty_hl.addWidget(putty_browse_btn)
            putty_v.addWidget(_ef_field(tr("addedit.putty_key.label"), putty_container, "field-putty-key"))
            putty_v.addWidget(self._field_label(tr("addedit.putty_key.hint")))
            v.addWidget(self._ef_putty_widget)

        # Groups/Tags
        v.addSpacing(4)
        v.addWidget(self._section_label(tr("addedit.section.groups")))
        self._ef_groups = QLineEdit(conn.groups if is_edit else "")
        self._ef_groups.setPlaceholderText(tr("addedit.placeholder.groups"))
        v.addWidget(_ef_field(tr("addedit.label.groups"), self._ef_groups, "field-groups"))
        v.addWidget(self._field_label(tr("addedit.groups.hint")))

        # Notes: free text, stored encrypted like the connection itself
        v.addSpacing(4)
        v.addWidget(self._section_label(tr("addedit.section.notes")))
        from PyQt6.QtWidgets import QPlainTextEdit
        self._ef_notes = QPlainTextEdit(conn.notes if is_edit else "")
        self._ef_notes.setPlaceholderText(tr("addedit.placeholder.notes"))
        self._ef_notes.setTabChangesFocus(True)
        self._ef_notes.setFixedHeight(88)
        _notes_box = QFrame()
        _notes_box.setObjectName("rpInfoField")
        _nv = QVBoxLayout(_notes_box)
        _nv.setContentsMargins(16, 8, 16, 8)
        _nv.setSpacing(4)
        _notes_lbl = PlainLabel(tr("addedit.label.notes").upper())
        _notes_lbl.setObjectName("rpFieldLabelCaps")
        _nv.addWidget(_notes_lbl)
        _nv.addWidget(self._ef_notes)
        v.addWidget(_notes_box)
        v.addWidget(self._field_label(tr("addedit.notes.hint")))

        # Template Option (nur im Add-Modus oder bei Bearbeitung sichtbar)
        v.addSpacing(4)
        v.addWidget(self._section_with_help(tr("addedit.section.template_options"), "field-save-as-template"))
        # Editing a host: the box saves a template COPY; the host stays as it is.
        _copy = is_edit and not conn.is_template
        self._ef_template_cb = QCheckBox(tr("addedit.template.save_copy") if _copy
                                         else tr("addedit.template.save_as_template"))
        self._ef_template_cb.setChecked(conn.is_template if is_edit else False)
        self._ef_template_cb.setToolTip(tr("addedit.template.save_copy.hint") if _copy
                                        else tr("addedit.template.save_as_template.hint"))
        v.addWidget(self._ef_template_cb)

        v.addStretch()
        self._rp_layout.addWidget(body)
        self._ef_conn = conn
        for w in (self._ef_name, self._ef_host, self._ef_user):
            w.textChanged.connect(self._validate_edit_form)
        # Wire up protocol switching only after every field exists, then apply
        # the initial visibility for the loaded/default protocol.
        self._ef_protocol.currentIndexChanged.connect(self._ef_on_protocol_changed)
        self._ef_apply_protocol_visibility()
        if is_edit:
            self._ef_set_mount_lock(self._ef_should_lock(conn.id))
        self._ef_initial_snapshot = self._snapshot_form()
        self._validate_edit_form()
        self._setup_edit_tab_order()
        QTimer.singleShot(0, self._ef_name.setFocus)

    # ── Editing a mounted host ───────────────────────────────────────────
    # The running mount depends on these; everything else (name, CLI access,
    # PuTTY key, groups, template copy) stays editable.
    _EF_MOUNT_LOCKED_WIDGETS = (
        "_ef_protocol", "_ef_host", "_ef_port", "_ef_user", "_ef_auth", "_ef_pw",
        "_ef_key", "_ef_key_browse_btn", "_ef_ftp_implicit", "_ef_ftp_verify",
        "_ef_ftp_passive", "_ef_path", "_ef_drive",
    )
    _EF_MOUNT_LOCKED_FIELDS = (
        "protocol", "host", "port", "user", "auth_method", "password", "key_path",
        "ftp_implicit_tls", "ftp_verify_cert", "ftp_passive", "remote_path", "drive_letter",
    )

    def _ef_should_lock(self, conn_id: str) -> bool:
        card = self._cards.get(conn_id)
        return bool(card and card.is_mounted and not self._mgr.get_settings().debug_mode)

    def _ef_set_mount_lock(self, locked: bool):
        """Grey out the connection fields while the host is mounted; hovering
        one (or its field frame) says why."""
        self._ef_mount_locked = locked
        tip = tr("edit.locked_field") if locked else ""
        for name in self._EF_MOUNT_LOCKED_WIDGETS:
            w = getattr(self, name, None)
            if w is None:
                continue
            try:
                w.setEnabled(not locked)
                w.setToolTip(tip)
                frame = w.parentWidget()
                for _ in range(3):
                    if frame is None or frame.objectName() == "rpInfoField":
                        break
                    frame = frame.parentWidget()
                if frame is not None and frame.objectName() == "rpInfoField":
                    frame.setToolTip(tip)
            except RuntimeError:
                continue    # widget already deleted
        banner = getattr(self, "_ef_lock_banner", None)
        if banner is not None:
            try:
                banner.setVisible(locked)
            except RuntimeError:
                pass

    # ── Protocol-dependent form behaviour ────────────────────────────────

    def _ef_current_protocol(self) -> str:
        return self._safe_current_data("_ef_protocol", PROTOCOL_SFTP)

    def _ef_on_protocol_changed(self, *_args):
        """Protocol (or implicit-TLS) changed: adjust port and field visibility."""
        self._ef_sync_default_port()
        self._ef_apply_protocol_visibility()

    def _ef_sync_default_port(self):
        """
        Move the port to the new protocol's default.

        Only standard ports are rewritten — a custom port the user typed in
        stays untouched.
        """
        spin = getattr(self, "_ef_port", None)
        if spin is None:
            return
        try:
            current = int(spin.value())
            if current not in (21, 22, 990):
                return
            spin.setValue(default_port(
                self._ef_current_protocol(),
                self._safe_bool_checked("_ef_ftp_implicit", False),
            ))
        except RuntimeError:
            pass

    def _ef_apply_protocol_visibility(self):
        """Show only the fields that apply to the selected protocol."""
        protocol = self._ef_current_protocol()
        is_ftp = protocol in (PROTOCOL_FTP, PROTOCOL_FTPS)
        is_tls = protocol == PROTOCOL_FTPS

        widgets = (
            # (attribute, visible?)
            ("_ef_ftp_widget", is_ftp),
            ("_ef_ftp_plain_warning", protocol == PROTOCOL_FTP),
            ("_ef_ftp_implicit", is_tls),
            ("_ef_ftp_implicit_hint", is_tls),
            ("_ef_ftp_verify", is_tls),
            ("_ef_ftp_verify_hint", is_tls),
            # SSH-only fields
            ("_ef_key_field", not is_ftp),
            ("_ef_keysetup_btn", not is_ftp),
            ("_ef_drive_field", not is_ftp),
            ("_ef_cli_section", not is_ftp),
            ("_ef_cli_cb", not is_ftp),
            ("_ef_putty_widget", not is_ftp),
        )
        for attr, visible in widgets:
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            try:
                widget.setVisible(visible)
            except RuntimeError:
                pass

        # FTP authenticates with user/password only — key auth would silently
        # log in with an empty password, so move that selection to "password".
        auth = getattr(self, "_ef_auth", None)
        if is_ftp and auth is not None:
            try:
                if auth.currentData() == "key":
                    idx = auth.findData("password")
                    if idx >= 0:
                        auth.setCurrentIndex(idx)
            except RuntimeError:
                pass

        # The CLI key row follows its checkbox, but never shows for FTP.
        cli_widget = getattr(self, "_ef_cli_widget", None)
        if cli_widget is not None:
            try:
                cli_widget.setVisible(
                    (not is_ftp) and self._safe_bool_checked("_ef_cli_cb", False)
                )
            except RuntimeError:
                pass

    def _setup_edit_tab_order(self):
        chain = [
            self._ef_name, self._ef_protocol, self._ef_host, self._ef_port, self._ef_user,
            self._ef_auth, self._ef_pw, self._ef_key,
            self._ef_path, self._ef_drive,
            self._ef_cli_cb, self._ef_cli_key,
            self._ef_groups, self._ef_notes, self._ef_template_cb
        ]
        if getattr(self, "_ef_putty_key", None) is not None:
            chain.insert(-2, self._ef_putty_key)
        for i in range(len(chain) - 1):
            self.setTabOrder(chain[i], chain[i + 1])

    def _ef_show_template_dropdown(self):
        templates = self._mgr.get_templates()
        if not templates:
            return
        theme = self._mgr.get_settings().theme or "dark"
        btn = self._ef_template_btn
        if btn is None:
            return
        popup = _TemplateDropdown(templates, theme, btn)
        popup.template_selected.connect(self._on_ef_template_selected)
        popup.template_deleted.connect(self._on_ef_template_deleted)
        global_pos = btn.mapToGlobal(btn.rect().bottomLeft())
        popup.move(global_pos)
        popup.show()

    def _next_unique_name(self, base: str) -> str:
        """
        Return base if unused, else "base 2", "base 3", … (first free slot).
        No "#": the name check (_is_safe_label) refuses it, so the form could
        not be saved.
        """
        existing = {c.name.lower() for c in self._mgr.get_all(include_templates=False)}
        if base.lower() not in existing:
            return base
        n = 2
        while f"{base} {n}".lower() in existing:
            n += 1
        return f"{base} {n}"

    def _on_ef_template_selected(self, conn):
        # Name: template name, auto-incremented if already taken
        unique_name = self._next_unique_name(conn.name)
        if getattr(self, "_ef_name", None):
            try:
                self._ef_name.setText(unique_name)
            except RuntimeError:
                pass

        # Host
        if getattr(self, "_ef_host", None):
            try:
                self._ef_host.setText(conn.host)
            except RuntimeError:
                pass

        # Protocol (before the port, so the port from the template wins over
        # the default port the protocol switch would otherwise apply)
        if getattr(self, "_ef_protocol", None):
            try:
                idx = self._ef_protocol.findData(conn.protocol)
                if idx >= 0:
                    self._ef_protocol.setCurrentIndex(idx)
                if getattr(self, "_ef_ftp_implicit", None):
                    self._ef_ftp_implicit.setChecked(bool(conn.ftp_implicit_tls))
                if getattr(self, "_ef_ftp_passive", None):
                    self._ef_ftp_passive.setChecked(bool(conn.ftp_passive))
                if getattr(self, "_ef_ftp_verify", None):
                    self._ef_ftp_verify.setChecked(bool(conn.ftp_verify_cert))
            except RuntimeError:
                pass

        # Port
        if getattr(self, "_ef_port", None):
            try:
                self._ef_port.setValue(conn.port or 22)
            except RuntimeError:
                pass

        # User
        if getattr(self, "_ef_user", None):
            try:
                self._ef_user.setText(conn.user)
            except RuntimeError:
                pass

        # Auth method (no password / key paths)
        if getattr(self, "_ef_auth", None):
            try:
                idx = self._ef_auth.findData(conn.auth_method)
                if idx >= 0:
                    self._ef_auth.setCurrentIndex(idx)
            except RuntimeError:
                pass

        # Remote path
        if getattr(self, "_ef_path", None):
            try:
                self._ef_path.setText(conn.remote_path or "/")
            except RuntimeError:
                pass

        # Groups
        if getattr(self, "_ef_groups", None):
            try:
                self._ef_groups.setText(conn.groups or "")
            except RuntimeError:
                pass

        # Update dropdown button label to template name
        if self._ef_template_btn:
            try:
                self._ef_template_btn.setText(conn.name or conn.host)
            except RuntimeError:
                pass

        self._validate_edit_form()

    def _on_ef_template_deleted(self, conn_id: str):
        conn = self._mgr.get_by_id(conn_id)
        name = conn.name if conn else conn_id
        confirmed = StyledMessageBox.question(
            self,
            tr("addedit.template.delete.title"),
            tr("addedit.template.delete.confirm", name=name),
            yes_text=tr("main.delete"), no_text=tr("dialog.cancel"), destructive=True,
        )
        if not confirmed:
            return
        self._mgr.delete(conn_id)
        self._ef_templates = self._mgr.get_templates()
        if not self._ef_templates and self._ef_template_btn:
            try:
                self._ef_template_btn.setVisible(False)
            except RuntimeError:
                pass

    def _ef_browse_key(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("addedit.select_key"), "", "All Files (*)"
        )
        if path and getattr(self, "_ef_key", None) is not None:
            try:
                self._ef_key.setText(path)
            except RuntimeError:
                pass

    def _ef_browse_putty_key(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("addedit.putty_key.select"), "", "PuTTY Private Key (*.ppk)"
        )
        if path and getattr(self, "_ef_putty_key", None) is not None:
            try:
                self._ef_putty_key.setText(path)
            except RuntimeError:
                pass

    def _ef_cli_toggle(self, checked: bool):
        if getattr(self, "_ef_cli_widget", None) is None or getattr(self, "_ef_cli_key", None) is None:
            return
        try:
            self._ef_cli_widget.setVisible(checked)
            is_empty = not self._ef_cli_key.text()
        except RuntimeError:
            return
        if checked and is_empty:
            self._ef_generate_new_cli_key()

    def _ef_generate_new_cli_key(self):
        import secrets as _secrets
        if getattr(self, "_ef_cli_key", None) is None:
            return
        try:
            self._ef_cli_key.setText(_secrets.token_hex(64))
        except RuntimeError:
            pass

    def _ef_copy_cli_key(self):
        if getattr(self, "_ef_cli_key", None) is None:
            return
        try:
            key = self._ef_cli_key.text()
        except RuntimeError:
            return
        if not key:
            return

        QApplication.clipboard().setText(key)
        if getattr(self, "_ef_cli_copy_btn", None) is None:
            return
        try:
            self._ef_cli_copy_btn.setIcon(svg_icon("check", "#00d464", 15))
        except RuntimeError:
            return
        QTimer.singleShot(
            1500,
            self._ef_restore_copy_icon
        )

    def _ef_restore_copy_icon(self):
        btn = getattr(self, "_ef_cli_copy_btn", None)
        if btn is None:
            return
        try:
            btn.setIcon(svg_icon("copy", "#aab4c4", 15))
        except RuntimeError:
            pass

    def _install_shortcuts(self):
        mapping = [
            ("Ctrl+S", self._shortcut_save),
            ("Esc", self._shortcut_escape),
            ("Ctrl+N", self._shortcut_add),
            ("Ctrl+F", self._open_search),
            ("Ctrl+E", self._shortcut_edit),
            ("Delete", self._shortcut_delete),
        ]
        for key, slot in mapping:
            sc = QShortcut(QKeySequence(key), self)
            sc.activated.connect(slot)
            self._shortcuts.append(sc)

    def _shortcut_save(self):
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            self._on_rp_save()

    def _shortcut_escape(self):
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            self._on_rp_cancel()
        elif self._panel_mode in (_PANEL_INFO, _PANEL_SYSINFO):
            self._close_right_panel()

    def _shortcut_add(self):
        self._open_add_panel()

    def _shortcut_edit(self):
        target_id = self._panel_conn_id or self._selected_id
        if target_id:
            self._open_edit_panel(target_id)

    def _shortcut_delete(self):
        if self._panel_mode == _PANEL_EDIT and self._panel_conn_id:
            self._on_delete()

    # ------------------------------------------------------------------
    # Settings form
    # ------------------------------------------------------------------

    def _build_settings_form(self):
        """Build the settings form inside the fullscreen panel."""
        s = self._mgr.get_settings()

        # ── helpers ───────────────────────────────────────────────────────
        def _group_card() -> tuple[QFrame, QVBoxLayout]:
            card = QFrame()
            card.setObjectName("settingsGroupCard")
            vl = QVBoxLayout(card)
            vl.setContentsMargins(0, 0, 0, 0)
            vl.setSpacing(0)
            return card, vl

        def _inner_sep() -> QFrame:
            f = QFrame()
            f.setObjectName("rowSep")
            f.setFixedHeight(1)
            return f

        def _row_combo(label_text: str, combo: QWidget) -> QWidget:
            w = QWidget()
            w.setObjectName("settingsRow")
            hl = QHBoxLayout(w)
            hl.setContentsMargins(16, 11, 16, 11)
            hl.setSpacing(0)
            lbl = PlainLabel(label_text)
            lbl.setObjectName("rowLabel")
            hl.addWidget(lbl, stretch=1)
            hl.addWidget(combo)
            return w

        def _row_check(checkbox: QCheckBox, hint_text: str = "") -> QWidget:
            w = QWidget()
            w.setObjectName("settingsRow")
            vl = QVBoxLayout(w)
            vl.setContentsMargins(16, 11, 16, 11)
            vl.setSpacing(4)
            vl.addWidget(checkbox)
            if hint_text:
                hl = PlainLabel(hint_text)
                hl.setObjectName("hintLabel")
                hl.setWordWrap(True)
                hl.setContentsMargins(24, 0, 0, 0)
                vl.addWidget(hl)
            return w

        def _row_action(button: QPushButton, desc_text: str) -> QWidget:
            w = QWidget()
            w.setObjectName("settingsRow")
            vl = QVBoxLayout(w)
            vl.setContentsMargins(16, 11, 16, 13)
            vl.setSpacing(11)
            desc = PlainLabel(desc_text)
            desc.setObjectName("hintLabel")
            desc.setWordWrap(True)
            vl.addWidget(desc)
            vl.addWidget(button)
            return w

        def _section_hdr(text: str) -> QLabel:
            lbl = PlainLabel(text)
            lbl.setObjectName("sectionLabel")
            return lbl

        def _hint_row(text: str) -> QWidget:
            w = QWidget()
            w.setObjectName("settingsRow")
            hl = QHBoxLayout(w)
            hl.setContentsMargins(16, 6, 16, 8)
            lbl = PlainLabel(text)
            lbl.setObjectName("hintLabel")
            lbl.setWordWrap(True)
            hl.addWidget(lbl)
            return w

        # ── root scroll container ─────────────────────────────────────────
        body = QWidget()
        body.setObjectName("fullscreenForm")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        v = QVBoxLayout(body)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(6)

        # ── APPEARANCE ────────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.appearance")))
        v.addSpacing(4)

        self._sf_lang = NoWheelComboBox()
        self._sf_lang.setFixedWidth(180)
        for code in available_languages():
            self._sf_lang.addItem(LANGUAGE_NAMES.get(code, code), code)
        idx = self._sf_lang.findData(getattr(s, 'language', 'en') or 'en')
        if idx >= 0:
            self._sf_lang.setCurrentIndex(idx)

        self._sf_theme = NoWheelComboBox()
        self._sf_theme.setFixedWidth(180)
        self._sf_theme.addItem(tr("settings.theme.dark"), "dark")
        self._sf_theme.addItem(tr("settings.theme.blue"), "blue")
        self._sf_theme.addItem(tr("settings.theme.gray"), "gray")
        self._sf_theme.addItem(tr("settings.theme.light"), "light")
        idx = self._sf_theme.findData(getattr(s, 'theme', 'dark') or 'dark')
        if idx >= 0:
            self._sf_theme.setCurrentIndex(idx)

        # Accent colour: swatch button opens the picker, "Standard" resets.
        self._sf_accent = normalize_hex(getattr(s, "accent_color", "")) or DEFAULT_ACCENT
        self._sf_accent_text = normalize_hex(getattr(s, "accent_text_color", "")) or ""
        self._sf_accent_btn = QPushButton()
        self._sf_accent_btn.setObjectName("settingsActionBtn")
        self._sf_accent_btn.setFixedWidth(120)
        self._sf_accent_btn.setMinimumHeight(32)
        self._sf_accent_btn.setIconSize(QSize(14, 14))
        self._sf_accent_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sf_accent_btn.setToolTip(tr("colorpicker.title"))
        self._sf_accent_btn.clicked.connect(self._sf_pick_accent)
        self._sf_accent_reset_btn = QPushButton(tr("settings.accent.reset"))
        self._sf_accent_reset_btn.setObjectName("settingsActionBtn")
        self._sf_accent_reset_btn.setMinimumHeight(32)
        self._sf_accent_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sf_accent_reset_btn.setToolTip(DEFAULT_ACCENT)
        self._sf_accent_reset_btn.clicked.connect(
            lambda: self._sf_set_accent(DEFAULT_ACCENT, preview=True, text=""))
        accent_box = QWidget()
        accent_hl = QHBoxLayout(accent_box)
        accent_hl.setContentsMargins(0, 0, 0, 0)
        accent_hl.setSpacing(8)
        accent_hl.addWidget(self._sf_accent_reset_btn)
        accent_hl.addWidget(self._sf_accent_btn)
        self._sf_update_accent_ui()

        self._sf_network = QCheckBox(tr("settings.background_network"))
        self._sf_network.setChecked(getattr(s, "background_network", True))

        app_card, app_vl = _group_card()
        app_vl.addWidget(_row_combo(tr("settings.theme.label"), self._sf_theme))
        app_vl.addWidget(_inner_sep())
        app_vl.addWidget(_row_combo(tr("settings.accent.label"), accent_box))
        app_vl.addWidget(_inner_sep())
        app_vl.addWidget(_row_check(self._sf_network, tr("settings.background_network.hint")))
        app_vl.addWidget(_inner_sep())
        app_vl.addWidget(_row_combo(tr("settings.language.label"), self._sf_lang))
        app_vl.addWidget(_hint_row(tr("settings.language.restart")))
        v.addWidget(app_card)
        v.addSpacing(14)

        # ── GENERAL ───────────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.general")))
        v.addSpacing(4)

        self._sf_start = QCheckBox(tr("settings.start_with_windows"))
        # What Windows will do at the next sign-in (the installer may have
        # set it up), else the stored setting.
        from src import autostart
        _autostart = autostart.is_enabled()
        self._sf_start.setChecked(s.start_with_windows if _autostart is None else _autostart)
        self._sf_tray = QCheckBox(tr("settings.minimize_to_tray"))
        self._sf_tray.setChecked(s.minimize_to_tray)
        self._sf_admin = QCheckBox(tr("settings.require_admin"))
        self._sf_admin.setChecked(s.require_admin)
        self._sf_telemetry = QCheckBox(tr("settings.telemetry"))
        self._sf_telemetry.setChecked(getattr(s, "telemetry_enabled", False))

        self._sf_shortcut_btn = QPushButton(tr("settings.create_shortcut"))
        self._sf_shortcut_btn.setObjectName("settingsActionBtn")
        self._sf_shortcut_btn.setMinimumWidth(170)   # as wide as its text (French, Spanish), at least 170
        self._sf_shortcut_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._sf_shortcut_btn.setMinimumHeight(32)
        self._sf_shortcut_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sf_shortcut_btn.clicked.connect(self._sf_create_shortcut)

        gen_card, gen_vl = _group_card()
        gen_vl.addWidget(_row_check(self._sf_start))
        gen_vl.addWidget(_inner_sep())
        gen_vl.addWidget(_row_check(self._sf_tray))
        gen_vl.addWidget(_inner_sep())
        gen_vl.addWidget(_row_check(self._sf_admin))
        gen_vl.addWidget(_inner_sep())
        gen_vl.addWidget(_row_check(self._sf_telemetry, tr("settings.telemetry.hint")))
        gen_vl.addWidget(_inner_sep())
        gen_vl.addWidget(_row_action(self._sf_shortcut_btn, tr("settings.create_shortcut.hint")))
        v.addWidget(gen_card)
        v.addSpacing(14)

        # ── UPDATES ───────────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.updates")))
        v.addSpacing(4)

        self._sf_update_btn = QPushButton(tr("settings.check_updates"))
        self._sf_update_btn.setObjectName("settingsActionBtn")
        self._sf_update_btn.setProperty("btn_type", "primary")
        self._sf_update_btn.setMinimumWidth(170)   # as wide as its text (French, Spanish), at least 170
        self._sf_update_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._sf_update_btn.setMinimumHeight(32)
        self._sf_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sf_update_btn.clicked.connect(self._sf_check_updates)

        upd_card, upd_vl = _group_card()
        upd_vl.addWidget(_row_action(self._sf_update_btn, tr("settings.updates.hint")))
        # The notice at the start comes only once per WinFsp version.
        from src.sshfs_controller import outdated_winfsp
        _old_winfsp = outdated_winfsp()
        if _old_winfsp:
            _wf_btn = QPushButton(tr("prereq.update.button"))
            _wf_btn.setObjectName("settingsActionBtn")
            _wf_btn.setProperty("btn_type", "primary")
            _wf_btn.setMinimumWidth(170)
            _wf_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            _wf_btn.setMinimumHeight(32)
            _wf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            _wf_btn.clicked.connect(lambda: self._open_winfsp_update())
            self._sf_winfsp_row = QWidget()
            _wf_vl = QVBoxLayout(self._sf_winfsp_row)
            _wf_vl.setContentsMargins(0, 0, 0, 0)
            _wf_vl.setSpacing(0)
            _wf_vl.addWidget(_inner_sep())
            _wf_vl.addWidget(_row_action(_wf_btn, tr("prereq.outdated", version=_old_winfsp)))
            upd_vl.addWidget(self._sf_winfsp_row)
        v.addWidget(upd_card)
        v.addSpacing(14)

        # ── MOUNT STATUS ──────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.mount")))
        v.addSpacing(4)

        self._sf_interval = Stepper(5, 300, s.check_interval_seconds, theme=s.theme or "dark")
        self._sf_auto_reconnect = QCheckBox(tr("settings.auto_reconnect"))
        self._sf_auto_reconnect.setChecked(getattr(s, "auto_reconnect", False))
        self._sf_auto_remount = QCheckBox(tr("settings.auto_remount"))
        self._sf_auto_remount.setChecked(getattr(s, "auto_remount_on_lost", True))
        self._sf_sshfs_disable_cache = QCheckBox(tr("settings.sshfs_disable_cache"))
        self._sf_sshfs_disable_cache.setChecked(getattr(s, "sshfs_disable_cache", False))
        self._sf_sshfs_ignore_config = QCheckBox(tr("settings.sshfs_ignore_config"))
        self._sf_sshfs_ignore_config.setChecked(getattr(s, "sshfs_ignore_config", False))
        self._sf_shared_letters = QCheckBox(tr("settings.shared_letters"))
        self._sf_shared_letters.setChecked(getattr(s, "allow_shared_drive_letters", False))
        self._sf_auto_pick_letter = QCheckBox(tr("settings.auto_pick_letter"))
        self._sf_auto_pick_letter.setChecked(
            self._sf_shared_letters.isChecked() and getattr(s, "auto_pick_free_drive_letter", False))
        # Auto-pick only makes sense while letters may be shared.
        self._sf_auto_pick_letter.setEnabled(self._sf_shared_letters.isChecked())

        def _on_shared_letters_toggled(on: bool):
            self._sf_auto_pick_letter.setEnabled(on)
            if not on:
                self._sf_auto_pick_letter.setChecked(False)
        self._sf_shared_letters.toggled.connect(_on_shared_letters_toggled)

        mnt_card, mnt_vl = _group_card()
        mnt_vl.addWidget(_row_combo(tr("settings.check_interval"), self._sf_interval))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_auto_reconnect))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_auto_remount))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_sshfs_disable_cache, tr("settings.sshfs_disable_cache.hint")))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_sshfs_ignore_config, tr("settings.sshfs_ignore_config.hint")))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_shared_letters, tr("settings.shared_letters.hint")))
        mnt_vl.addWidget(_inner_sep())
        mnt_vl.addWidget(_row_check(self._sf_auto_pick_letter, tr("settings.auto_pick_letter.hint")))
        v.addWidget(mnt_card)
        v.addSpacing(14)

        # ── SSH TERMINAL ──────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.terminal")))
        v.addSpacing(4)

        _tc = getattr(s, 'terminal_client', 'xterm') or 'xterm'

        self._sf_term_ssh   = QRadioButton(tr("settings.terminal_client.ssh"))
        self._sf_term_putty = QRadioButton(tr("settings.terminal_client.putty"))
        self._sf_term_xterm = QRadioButton(tr("settings.terminal_client.xterm"))
        self._sf_term_ssh.setChecked(_tc == 'ssh')
        self._sf_term_putty.setChecked(_tc == 'putty')
        self._sf_term_xterm.setChecked(_tc == 'xterm')
        # Explicit group required because _row_check() wraps each button in its
        # own QWidget, breaking Qt's parent-based auto-grouping.
        from PyQt6.QtWidgets import QButtonGroup
        self._sf_term_group = QButtonGroup(self)
        self._sf_term_group.addButton(self._sf_term_ssh)
        self._sf_term_group.addButton(self._sf_term_putty)
        self._sf_term_group.addButton(self._sf_term_xterm)
        self._sf_term_group.buttonToggled.connect(self._sf_terminal_client_toggled)

        # Legacy alias so existing code that references _sf_putty still works
        self._sf_putty = self._sf_term_putty

        self._sf_putty_path = QLineEdit(getattr(s, 'putty_path', r"C:\Program Files\PuTTY\putty.exe"))
        self._sf_putty_path.setPlaceholderText(r"C:\Program Files\PuTTY\putty.exe")
        browse_p = QPushButton("…")
        browse_p.setObjectName("rpHeaderBtn")
        browse_p.setFixedWidth(36)
        browse_p.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_p.clicked.connect(self._sf_browse_putty)

        putty_path_row = QWidget()
        putty_path_row.setObjectName("settingsRow")
        pp_vl = QVBoxLayout(putty_path_row)
        pp_vl.setContentsMargins(16, 10, 16, 10)
        pp_vl.setSpacing(6)
        pp_lbl = PlainLabel(tr("settings.putty_path"))
        pp_lbl.setObjectName("rowLabel")
        pp_vl.addWidget(pp_lbl)
        pp_hl = QHBoxLayout()
        pp_hl.setContentsMargins(0, 0, 0, 0)
        pp_hl.setSpacing(6)
        pp_hl.addWidget(self._sf_putty_path, stretch=1)
        pp_hl.addWidget(browse_p)
        pp_vl.addLayout(pp_hl)
        hint2 = PlainLabel(tr("settings.putty_hint"))
        hint2.setObjectName("hintLabel")
        hint2.setWordWrap(True)
        pp_vl.addWidget(hint2)

        term_card, term_vl = _group_card()
        term_vl.addWidget(_row_check(self._sf_term_ssh))
        term_vl.addWidget(_inner_sep())
        term_vl.addWidget(_row_check(self._sf_term_putty))
        self._sf_putty_widget = putty_path_row
        self._sf_putty_widget.setVisible(_tc == 'putty')
        term_vl.addWidget(self._sf_putty_widget)

        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl as _QUrl
        self._sf_putty_download_lbl = QLabel()
        self._sf_putty_download_lbl.setTextFormat(Qt.TextFormat.RichText)
        self._sf_putty_download_lbl.setText(
            f'<a href="https://www.putty.org" style="color:{current_accent()};">'
            f'{tr("settings.putty_download_link")}</a>'
        )
        self._sf_putty_download_lbl.setObjectName("hintLabel")
        self._sf_putty_download_lbl.setContentsMargins(16, 0, 16, 8)
        self._sf_putty_download_lbl.setOpenExternalLinks(False)
        self._sf_putty_download_lbl.linkActivated.connect(
            lambda: QDesktopServices.openUrl(_QUrl("https://www.putty.org"))
        )
        self._sf_putty_download_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sf_putty_download_lbl.setVisible(_tc == 'putty')
        term_vl.addWidget(self._sf_putty_download_lbl)

        term_vl.addWidget(_inner_sep())
        term_vl.addWidget(_row_check(self._sf_term_xterm))
        # Options of the integrated terminal, shown only while it is chosen.
        self._sf_xterm_widget = QWidget()
        xo = QVBoxLayout(self._sf_xterm_widget)
        xo.setContentsMargins(0, 0, 0, 0)
        xo.setSpacing(0)
        self._sf_term_display = NoWheelComboBox()
        self._sf_term_display.setFixedWidth(180)
        self._sf_term_display.addItem(tr("settings.terminal_display.panel"), "panel")
        self._sf_term_display.addItem(tr("settings.terminal_display.window"), "window")
        self._sf_term_display.setCurrentIndex(
            1 if getattr(s, "terminal_display", "panel") == "window" else 0)
        xo.addWidget(_row_combo(tr("settings.terminal_display"), self._sf_term_display))
        _display_hint = PlainLabel(tr("settings.terminal_display.hint"))
        _display_hint.setObjectName("hintLabel")
        _display_hint.setWordWrap(True)
        _display_hint.setContentsMargins(16, 0, 16, 10)
        xo.addWidget(_display_hint)
        xo.addWidget(_inner_sep())
        self._sf_font_size = Stepper(8, 32, getattr(s, "terminal_font_size", 13),
                                     theme=s.theme or "dark")
        xo.addWidget(_row_combo(tr("settings.terminal_font_size"), self._sf_font_size))
        _font_hint = PlainLabel(tr("settings.terminal_font_size.hint"))
        _font_hint.setObjectName("hintLabel")
        _font_hint.setWordWrap(True)
        _font_hint.setContentsMargins(16, 0, 16, 10)
        xo.addWidget(_font_hint)
        self._sf_xterm_widget.setVisible(_tc == 'xterm')
        term_vl.addWidget(self._sf_xterm_widget)
        v.addWidget(term_card)
        v.addSpacing(14)

        # ── SECURITY (only for OpenSSH / PuTTY) ───────────────────────────
        _show_sec = (_tc != 'xterm')
        self._sf_sec_header = _section_hdr(tr("settings.section.security"))
        self._sf_sec_header.setVisible(_show_sec)
        v.addWidget(self._sf_sec_header)
        _sec_spacing = v.count()  # index used to manage the spacing widget below
        self._sf_sec_spacing = QWidget()
        self._sf_sec_spacing.setFixedHeight(4)
        self._sf_sec_spacing.setVisible(_show_sec)
        v.addWidget(self._sf_sec_spacing)

        self._sf_security_level = NoWheelComboBox()
        self._sf_security_level.addItem(tr("settings.security.level.ask"), 0)
        self._sf_security_level.addItem(tr("settings.security.level.autologin"), 1)
        _cur_level = min(getattr(s, 'security_level', 0), 1)
        self._sf_security_level.setCurrentIndex(_cur_level)
        self._sf_security_level.setFixedWidth(260)

        self._sf_sec_warning = PlainLabel(tr("settings.security.warning.level1"))
        self._sf_sec_warning.setObjectName("errorLabel")
        self._sf_sec_warning.setWordWrap(True)
        self._sf_sec_warning.setContentsMargins(16, 6, 16, 10)

        sec_card, sec_vl = _group_card()
        sec_vl.addWidget(_row_combo(tr("settings.security.level.label"), self._sf_security_level))
        sec_vl.addWidget(self._sf_sec_warning)
        self._sf_sec_card = sec_card
        self._sf_sec_card.setVisible(_show_sec)
        v.addWidget(sec_card)
        self._sf_security_level.currentIndexChanged.connect(self._on_sf_security_changed)
        self._on_sf_security_changed(_cur_level)
        v.addSpacing(14)

        # ── BACKUP (always encrypted, src/backup.py) ──────────────────────
        v.addWidget(_section_hdr(tr("settings.section.backup")))
        v.addSpacing(4)
        backup_card, backup_vl = _group_card()
        _backup_row = QWidget()
        _backup_row.setObjectName("settingsRow")
        _brl = QVBoxLayout(_backup_row)
        _brl.setContentsMargins(16, 11, 16, 11)
        _brl.setSpacing(8)
        _backup_hint = PlainLabel(tr("settings.backup.hint"))
        _backup_hint.setObjectName("hintLabel")
        _backup_hint.setWordWrap(True)
        _brl.addWidget(_backup_hint)
        _bbtns = QHBoxLayout()
        _bbtns.setSpacing(8)
        for _text, _slot in ((tr("settings.backup.export"), self._export_backup),
                             (tr("settings.backup.import"), self._import_backup)):
            _b = QPushButton(_text)
            _b.setObjectName("secondaryBtn")
            _b.setCursor(Qt.CursorShape.PointingHandCursor)
            _b.clicked.connect(_slot)
            _bbtns.addWidget(_b)
        _bbtns.addStretch()
        _brl.addLayout(_bbtns)
        backup_vl.addWidget(_backup_row)
        v.addWidget(backup_card)
        v.addSpacing(14)

        # ── DEVELOPER ─────────────────────────────────────────────────────
        v.addWidget(_section_hdr(tr("settings.section.developer")))
        v.addSpacing(4)

        self._sf_debug = QCheckBox(tr("settings.debug_mode"))
        self._sf_debug.setChecked(s.debug_mode)
        self._sf_debug.toggled.connect(self._sf_debug_toggled)

        fix_btn = QPushButton(tr("settings.fix_ghosts"))
        fix_btn.setObjectName("settingsActionBtn")
        fix_btn.setProperty("btn_type", "primary")
        fix_btn.setMinimumWidth(170)   # as wide as its text (French, Spanish), at least 170
        fix_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        fix_btn.setMinimumHeight(32)
        fix_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        fix_btn.clicked.connect(self._sf_fix_ghosts)

        rst_btn = QPushButton(tr("settings.restart_explorer"))
        rst_btn.setObjectName("settingsActionBtn")
        rst_btn.setMinimumWidth(170)   # as wide as its text (French, Spanish), at least 170
        rst_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        rst_btn.setMinimumHeight(32)
        rst_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rst_btn.clicked.connect(self._sf_restart_explorer)

        self._sf_tools_widget = QWidget()
        tw_inner = QVBoxLayout(self._sf_tools_widget)
        tw_inner.setContentsMargins(0, 0, 0, 0)
        tw_inner.setSpacing(0)
        tw_inner.addWidget(_inner_sep())
        tw_inner.addWidget(_row_action(fix_btn, tr("settings.section.tools")))
        tw_inner.addWidget(_inner_sep())
        tw_inner.addWidget(_row_action(rst_btn, tr("settings.restart_explorer_hint") if hasattr(tr, '__call__') else "Windows Explorer neu starten"))
        self._sf_tools_widget.setVisible(s.debug_mode)

        dev_card, dev_vl = _group_card()
        dev_vl.addWidget(_row_check(self._sf_debug))
        dev_vl.addWidget(self._sf_tools_widget)
        v.addWidget(dev_card)
        v.addSpacing(14)

        v.addStretch()
        self._fs_layout.addWidget(body)

    def apply_update_policy(self, ask: bool = False):
        """
        Show, replace or remove the banner of the signed update policy for the
        running version (src/update_policy.py). With *ask*, a version with a
        known security problem also gets a question once: used at the start
        when no update window came up, so the notice is not missed. Nothing
        here ever stops the app.
        """
        from src.update_policy import RELEASES_URL, active_notice
        from src.ui.widgets.policy_banner import PolicyBanner, notice_text, notice_title

        notice = active_notice()
        if self._policy_banner is not None:
            if notice is not None and self._policy_banner.notice == notice:
                return
            self._remove_policy_banner()
        if notice is None or (self._policy_hidden and notice.level != "insecure"):
            return

        banner = PolicyBanner(notice)
        banner.update_requested.connect(self._sf_check_updates)
        banner.dismissed.connect(self._hide_policy_banner)
        holder = QWidget()
        holder_l = QVBoxLayout(holder)
        holder_l.setContentsMargins(10, 8, 10, 0)
        holder_l.addWidget(banner)
        self._root_layout.insertWidget(0, holder)
        self._policy_banner = banner
        self._policy_holder = holder

        if ask and notice.level == "insecure" and self.isVisible():
            if StyledMessageBox.question(
                self, notice_title(notice.level), notice_text(notice),
                yes_text=tr("policy.btn.download_page"), no_text=tr("policy.btn.continue"),
            ):
                import webbrowser
                webbrowser.open(RELEASES_URL)

    def _hide_policy_banner(self):
        """Hide a "no longer supported" notice for this session."""
        self._policy_hidden = True
        self._remove_policy_banner()

    def _remove_policy_banner(self):
        holder = getattr(self, "_policy_holder", None)
        if holder is not None:
            self._root_layout.removeWidget(holder)
            holder.deleteLater()
        self._policy_holder = None
        self._policy_banner = None

    def _sf_check_updates(self):
        """Manual update check from settings screen."""
        try:
            from src.ui.dialogs.about_dialog import APP_VERSION
            from src.updater import UpdaterManager
            from src.ui.dialogs.update_dialog import run_update_dialog, run_pending_update_dialog
        except Exception as e:
            self._show_inline_message("Update", str(e), is_error=True)
            return

        btn = getattr(self, "_sf_update_btn", None)
        if btn:
            btn.setEnabled(False)
            btn.setText(tr("settings.check_updates_running"))

        updater = UpdaterManager(APP_VERSION)
        self._sf_updater = updater  # keep alive until callbacks fire

        def _reset_btn():
            if btn:
                btn.setEnabled(True)
                btn.setText(tr("settings.check_updates"))
            # The check also read the update policy again.
            self.apply_update_policy()

        def _on_update_available(version: str, changelog: str, download_url: str, obj_type: str):
            try:
                run_update_dialog(self, updater, version, changelog, download_url, obj_type)
            finally:
                _reset_btn()

        def _on_no_update():
            # An installer may already be waiting on disk (downloaded earlier).
            if not run_pending_update_dialog(self, updater):
                StyledMessageBox.information(self, "Update", tr("settings.up_to_date"))
            _reset_btn()

        def _on_failed(msg: str):
            if not run_pending_update_dialog(self, updater):
                StyledMessageBox.warning(self, tr("dialog.error"), tr("settings.update_check_failed", msg=msg))
            _reset_btn()

        updater.update_available.connect(_on_update_available)
        if hasattr(updater, "no_update_available"):
            updater.no_update_available.connect(_on_no_update)
        if hasattr(updater, "check_failed"):
            updater.check_failed.connect(_on_failed)

        from src.telemetry import attach_update_telemetry
        attach_update_telemetry(updater, 'settings', self._mgr.get_settings())

        updater.check_for_updates_async()

    def _on_sf_security_changed(self, index: int):
        self._sf_sec_warning.setVisible(index >= 1)

    def _sf_terminal_client_toggled(self, _button=None, _checked=None):
        is_putty = self._sf_term_putty.isChecked()
        self._sf_putty_widget.setVisible(is_putty)
        if hasattr(self, "_sf_putty_download_lbl"):
            self._sf_putty_download_lbl.setVisible(is_putty)
        _show_sec = not self._sf_term_xterm.isChecked()
        if hasattr(self, "_sf_xterm_widget"):
            self._sf_xterm_widget.setVisible(not _show_sec)
        self._sf_sec_header.setVisible(_show_sec)
        self._sf_sec_spacing.setVisible(_show_sec)
        self._sf_sec_card.setVisible(_show_sec)

    def _sf_putty_toggled(self, checked: bool):
        self._sf_putty_widget.setVisible(checked)

    def _sf_debug_toggled(self, checked: bool):
        self._sf_tools_widget.setVisible(checked)

    def _sf_browse_putty(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("settings.select_putty"),
            r"C:\Program Files\PuTTY", "Executables (*.exe)"
        )
        if path:
            self._sf_putty_path.setText(path)

    def _sf_fix_ghosts(self):
        ok = self._controller.purge_all_stale_mounts()
        msg = tr("settings.ghosts_ok") if ok else tr("settings.ghosts_failed")
        self._show_inline_message("", msg, is_error=not ok)
        if ok:
            SSHFSController.restart_explorer()

    def _sf_restart_explorer(self):
        SSHFSController.restart_explorer()
        self._show_inline_message("", tr("settings.explorer_restarted"))

    def _sf_create_shortcut(self):
        ok = StyledMessageBox.question(
            self,
            tr("settings.create_shortcut"),
            tr("settings.create_shortcut.confirm"),
            yes_text=tr("dialog.understood"),
            no_text=tr("dialog.cancel"),
        )
        if not ok:
            return

        success, msg = self._create_desktop_shortcut()
        if success:
            StyledMessageBox.information(self, tr("dialog.success"), tr("settings.create_shortcut.success"))
        else:
            logger.error(f"Shortcut creation failed: {msg}")
            StyledMessageBox.warning(self, tr("dialog.error"), tr("settings.create_shortcut.failed"))

    @staticmethod
    def _create_desktop_shortcut() -> tuple[bool, str]:
        """
        Create the shortcut through the shell's IShellLink. Up to 1.8.0 a
        PowerShell script got the paths in single quotes (an apostrophe in
        the profile path, as in C:\\Users\\O'Brien, broke it) and the shortcut
        went to %USERPROFILE%\\Desktop, which is not the desktop when OneDrive
        or a policy has moved it.
        """
        try:
            import pythoncom
            from win32com.shell import shell, shellcon
        except ImportError as e:
            return False, str(e)

        # In packaged mode this is the app EXE path.
        target_path = os.path.abspath(sys.executable)
        args = ""
        if not getattr(sys, "frozen", False):
            import subprocess
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            args = subprocess.list2cmdline([os.path.join(project_root, "main.py")])

        try:
            desktop = shell.SHGetKnownFolderPath(shellcon.FOLDERID_Desktop, 0, None)
        except Exception:
            desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        shortcut_path = os.path.join(desktop, "NEO SSH-Win Manager.lnk")

        try:
            pythoncom.CoInitialize()
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                              pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
            link.SetPath(target_path)
            link.SetWorkingDirectory(os.path.dirname(target_path))
            link.SetDescription("NEO SSH-Win Manager")
            link.SetIconLocation(target_path, 0)
            if args:
                link.SetArguments(args)
            link.QueryInterface(pythoncom.IID_IPersistFile).Save(shortcut_path, 0)
        except Exception as e:
            return False, str(e)
        if not os.path.exists(shortcut_path):
            return False, "Shortcut file was not created"
        return True, shortcut_path

    # ------------------------------------------------------------------
    # Right panel save / cancel
    # ------------------------------------------------------------------

    def _on_rp_save(self):
        if self._saving_in_progress:
            return
        self._set_saving_state(True)
        try:
            if self._panel_mode == _PANEL_EDIT:
                self._save_edit_form()
            elif self._panel_mode == _PANEL_ADD:
                self._save_add_form()
        except RuntimeError:
            self._err_popup(
                tr("dialog.error"),
                tr("sysinfo.error") + " Formular wurde neu geladen. Bitte Eingaben prüfen und erneut speichern."
            )
            if self._panel_conn_id:
                self._open_edit_panel(self._panel_conn_id)
            else:
                self._open_add_panel()
        except Exception as e:
            self._err_popup(tr("dialog.error"), str(e))
        finally:
            self._set_saving_state(False)
            if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
                self._validate_edit_form()

    def _on_rp_cancel(self):
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            if not self._guard_leave_form():
                return
            if self._panel_conn_id:
                self._open_info_panel(self._panel_conn_id)
            else:
                self._close_right_panel_force()

    def _on_rp_terminal_clicked(self):
        """Header terminal button for the currently open connection panel."""
        conn_id = self._panel_conn_id
        if not conn_id:
            return
        settings = self._mgr.get_settings()
        if getattr(settings, "terminal_client", "ssh") == "xterm":
            self._open_integrated_terminal(conn_id)
        else:
            self._on_ssh_terminal(conn_id)

    def _sync_rp_mount_button(self, conn_id: str):
        """Update mount/unmount header button state based on card mount state."""
        btn = getattr(self, "_rp_mount_btn", None)
        if btn is None:
            return
        card = self._cards.get(conn_id)
        is_mounted = bool(card and card.is_mounted)
        if is_mounted:
            # Match ConnectionCard.update_mount_state()
            btn.setIcon(svg_icon("minus", "#ef4444", 16))
            btn.setToolTip(tr("card.tooltip.mount_on"))
            btn.setEnabled(True)
        else:
            # Match ConnectionCard.update_mount_state()
            btn.setIcon(svg_icon("arrow-right", "#aab4c4", 16))
            btn.setToolTip(tr("card.tooltip.mount_off"))
            btn.setEnabled(True)
        btn.setAccessibleName(btn.toolTip())

    def _on_rp_mount_clicked(self):
        """Header mount/unmount button for the currently open connection panel."""
        conn_id = self._panel_conn_id
        if not conn_id:
            return
        card = self._cards.get(conn_id)
        if not card:
            return
        if card.is_mounted:
            self._on_unmount(conn_id)
        else:
            self._on_mount(conn_id)

    def _safe_lineedit_text(self, attr_name: str) -> str:
        """
        Return text from a potentially stale QLineEdit attribute.
        If the wrapped Qt object was already deleted, return empty string.
        """
        widget = getattr(self, attr_name, None)
        if widget is None:
            return ""
        try:
            return widget.text().strip()
        except RuntimeError:
            return ""

    def _safe_lineedit_raw(self, attr_name: str) -> str:
        """
        Like _safe_lineedit_text() but unchanged: a password may begin or end
        with a space (FileZilla imports keep them), and stripping it broke the
        login after the next save.
        """
        widget = getattr(self, attr_name, None)
        if widget is None:
            return ""
        try:
            return widget.text()
        except RuntimeError:
            return ""

    def _safe_current_data(self, attr_name: str, default=None):
        widget = getattr(self, attr_name, None)
        if widget is None:
            return default
        try:
            value = widget.currentData()
            return default if value is None else value
        except RuntimeError:
            return default

    def _safe_bool_checked(self, attr_name: str, default: bool = False) -> bool:
        widget = getattr(self, attr_name, None)
        if widget is None:
            return default
        try:
            return bool(widget.isChecked())
        except RuntimeError:
            return default

    def _safe_plain_text(self, attr_name: str) -> str:
        widget = getattr(self, attr_name, None)
        if widget is None:
            return ""
        try:
            return widget.toPlainText().strip()
        except RuntimeError:
            return ""

    def _safe_spin_value(self, attr_name: str, default: int = 22) -> int:
        widget = getattr(self, attr_name, None)
        if widget is None:
            return default
        try:
            return int(widget.value())
        except RuntimeError:
            return default

    def _set_saving_state(self, saving: bool):
        self._saving_in_progress = saving
        for btn_name in (
            "_rp_save_top_btn", "_rp_save_btn", "_rp_cancel_top_btn", "_rp_cancel_btn",
            "_rp_edit_save_btn", "_rp_edit_cancel_btn", "_rp_edit_delete_btn"
        ):
            btn = getattr(self, btn_name, None)
            if btn is None:
                continue
            try:
                btn.setEnabled(not saving)
            except RuntimeError:
                pass
        if saving:
            self._set_status(tr("card.loading.saving"))

    def _snapshot_form(self) -> dict:
        return {
            "name": self._safe_lineedit_text("_ef_name"),
            "host": self._safe_lineedit_text("_ef_host"),
            "user": self._safe_lineedit_text("_ef_user"),
            "path": self._safe_lineedit_text("_ef_path"),
            "port": self._safe_spin_value("_ef_port", 22),
            "auth": self._safe_current_data("_ef_auth", "password"),
            "password": self._safe_lineedit_raw("_ef_pw"),
            "key": self._safe_lineedit_text("_ef_key"),
            "putty_key": self._safe_lineedit_text("_ef_putty_key"),
            "drive": self._safe_current_data("_ef_drive", "Z:"),
            "protocol": self._safe_current_data("_ef_protocol", PROTOCOL_SFTP),
            "ftp_implicit_tls": self._safe_bool_checked("_ef_ftp_implicit", False),
            "ftp_passive": self._safe_bool_checked("_ef_ftp_passive", True),
            "ftp_verify_cert": self._safe_bool_checked("_ef_ftp_verify", True),
            "cli_enabled": self._safe_bool_checked("_ef_cli_cb", False),
            "cli_key": self._safe_lineedit_text("_ef_cli_key"),
            "groups": self._safe_lineedit_text("_ef_groups"),
            "notes": self._safe_plain_text("_ef_notes"),
            "is_template": self._safe_bool_checked("_ef_template_cb", False),
        }

    # ── encrypted backup ──────────────────────────────────────────────────────

    def _export_backup(self):
        """Settings → Backup → Export: every connection and snippet, encrypted."""
        from PyQt6.QtWidgets import QFileDialog
        from src.backup import (
            FILE_SUFFIX, MIN_PASSWORD, default_file_name, encrypt_backup, payload_for, write_backup,
        )
        from src.ui.dialogs.backup_dialogs import BackupPasswordDialog
        title = tr("backup.export.title")
        dlg = BackupPasswordDialog(self, title, tr("backup.export.lead", min=MIN_PASSWORD),
                                   confirm=True, min_length=MIN_PASSWORD)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        docs = os.path.join(os.path.expanduser("~"), "Documents")
        start = os.path.join(docs if os.path.isdir(docs) else os.path.expanduser("~"),
                             default_file_name())
        path, _ = QFileDialog.getSaveFileName(self, title, start, tr("backup.file_filter"))
        if not path:
            return
        if not path.lower().endswith(FILE_SUFFIX):
            path += FILE_SUFFIX
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            payload = payload_for(self._mgr)
            write_backup(path, encrypt_backup(payload, dlg.password()))
        except OSError as e:
            QApplication.restoreOverrideCursor()
            self._err_popup(title, tr("backup.error.write", err=str(e)))
            return
        QApplication.restoreOverrideCursor()
        self._set_status(tr("status.backup_exported"))
        StyledMessageBox.information(self, title, tr(
            "backup.exported", n=len(payload["connections"]), m=len(payload["snippets"]),
            path=path))

    def _import_backup(self):
        """Settings → Backup → Import: pick the connections of a backup to add."""
        from PyQt6.QtWidgets import QFileDialog
        from src.backup import (
            BackupFormatError, BackupPasswordError, backup_sites, connections_in,
            decrypt_backup, import_backup, read_backup,
        )
        from src.ui.dialogs.backup_dialogs import BackupPasswordDialog
        from src.ui.dialogs.filezilla_import_dialog import BackupImportDialog
        title = tr("backup.import.title")
        docs = os.path.join(os.path.expanduser("~"), "Documents")
        path, _ = QFileDialog.getOpenFileName(self, title, docs if os.path.isdir(docs) else "",
                                              tr("backup.file_filter"))
        if not path:
            return
        try:
            blob = read_backup(path)
        except BackupFormatError:
            self._err_popup(title, tr("backup.error.format"))
            return
        except OSError as e:
            self._err_popup(title, tr("backup.error.read", err=str(e)))
            return
        while True:
            dlg = BackupPasswordDialog(self, tr("backup.import.password_title"),
                                       tr("backup.import.password_lead",
                                          file=os.path.basename(path)), confirm=False)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                payload = decrypt_backup(blob, dlg.password())
                break
            except BackupPasswordError:
                QApplication.restoreOverrideCursor()
                self._err_popup(title, tr("backup.error.password"))
            except BackupFormatError:
                QApplication.restoreOverrideCursor()
                self._err_popup(title, tr("backup.error.format"))
                return
        QApplication.restoreOverrideCursor()
        rows = backup_sites(connections_in(payload))
        pick = BackupImportDialog(self._mgr.get_all(include_templates=True), rows, path, self)
        if pick.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = {site.conn.id for site in pick.selected()}
        added, snippets = import_backup(self._mgr, payload, chosen, self._drives_in_use())
        self._refresh_list()
        self._set_status(tr("backup.imported", n=added, m=snippets))
        StyledMessageBox.information(self, title, tr("backup.imported", n=added, m=snippets))

    def _ef_setup_key(self):
        """Edit form: create an SSH key, put it on the server, switch to it."""
        conn = getattr(self, "_ef_conn", None)
        conn = self._mgr.get_by_id(conn.id) if conn else None
        if conn is None or conn.is_ftp:
            return
        if self._form_is_dirty():
            self._err_popup(tr("keysetup.title"), tr("keysetup.save_first"))
            return
        if not StyledMessageBox.question(
                self, tr("keysetup.title"), tr("keysetup.confirm", name=conn.name),
                yes_text=tr("keysetup.start"), no_text=tr("dialog.cancel")):
            return
        auth = self._prepare_auth(conn)
        if auth is None:
            return
        from src.key_setup import setup_key
        from src.ui.worker import CallWorker
        btn = self._ef_keysetup_btn
        if btn is not None:
            btn.setEnabled(False)
        self._set_status(tr("keysetup.running", name=conn.name))
        worker = CallWorker(lambda: setup_key(auth, self._terminal_tofu_callback), self)
        worker.done.connect(lambda path, error, cid=conn.id: self._on_key_setup_done(cid, path, error))
        worker.finished.connect(worker.deleteLater)
        self._keysetup_worker = worker
        worker.start()

    def _on_key_setup_done(self, conn_id: str, path, error) -> None:
        self._keysetup_worker = None
        btn = getattr(self, "_ef_keysetup_btn", None)
        try:
            if btn is not None:
                btn.setEnabled(True)
        except RuntimeError:
            pass
        conn = self._mgr.get_by_id(conn_id)
        if error is not None or conn is None:
            from src.key_setup import KeyLoginFailed
            from src.sftp_client import AuthenticationFailed, HostKeyChanged, HostKeyRejected
            if isinstance(error, KeyLoginFailed):
                text = tr("keysetup.error.windows" if error.windows else "keysetup.error.refused")
            elif isinstance(error, AuthenticationFailed):
                text = tr("keysetup.error.login")
            elif isinstance(error, HostKeyChanged):
                text = tr("fb.hostkey.changed", host=error.host, fingerprint=error.fingerprint,
                          path=error.known_hosts)
            elif isinstance(error, HostKeyRejected):
                text = tr("fb.hostkey.rejected", host=error.host, fingerprint=error.fingerprint)
            else:
                text = tr("keysetup.error.other", err=str(error) or type(error).__name__)
            self._set_status(tr("keysetup.failed"))
            self._err_popup(tr("keysetup.title"), text)
            return
        conn.auth_method, conn.key_path = "key", path
        self._mgr.update(conn)
        self._refresh_list()
        self._set_status(tr("keysetup.done_status", name=conn.name))
        if self._panel_mode == _PANEL_EDIT and getattr(self, "_ef_conn", None) is not None \
                and self._ef_conn.id == conn_id and not self._form_is_dirty():
            self._ef_initial_snapshot = None
            self._open_edit_panel(conn_id)
        StyledMessageBox.information(self, tr("keysetup.title"),
                                     tr("keysetup.done", name=conn.name, path=path))

    def _form_is_dirty(self) -> bool:
        if self._panel_mode not in (_PANEL_EDIT, _PANEL_ADD):
            return False
        if self._ef_initial_snapshot is None:
            return False
        return self._snapshot_form() != self._ef_initial_snapshot

    def _snapshot_settings_form(self) -> dict:
        if self._panel_mode != _PANEL_SETTINGS:
            return {}
        return {
            "start": self._safe_bool_checked("_sf_start", False),
            "tray": self._safe_bool_checked("_sf_tray", False),
            "admin": self._safe_bool_checked("_sf_admin", False),
            "telemetry": self._safe_bool_checked("_sf_telemetry", False),
            "interval": self._safe_spin_value("_sf_interval", 30),
            "auto_reconnect": self._safe_bool_checked("_sf_auto_reconnect", False),
            "auto_remount": self._safe_bool_checked("_sf_auto_remount", True),
            "disable_cache": self._safe_bool_checked("_sf_sshfs_disable_cache", False),
            "ignore_config": self._safe_bool_checked("_sf_sshfs_ignore_config", False),
            "shared_letters": self._safe_bool_checked("_sf_shared_letters", False),
            "auto_pick_letter": self._safe_bool_checked("_sf_auto_pick_letter", False),
            "theme": self._safe_current_data("_sf_theme", "dark"),
            "accent": getattr(self, "_sf_accent", DEFAULT_ACCENT),
            "accent_text": getattr(self, "_sf_accent_text", ""),
            "network": self._safe_bool_checked("_sf_network", True),
            "lang": self._safe_current_data("_sf_lang", "en"),
            "term_ssh": self._safe_bool_checked("_sf_term_ssh", False),
            "term_putty": self._safe_bool_checked("_sf_term_putty", False),
            "term_xterm": self._safe_bool_checked("_sf_term_xterm", True),
            "putty_path": self._safe_lineedit_text("_sf_putty_path"),
            "font_size": self._safe_spin_value("_sf_font_size", 13),
            "term_display": self._safe_current_data("_sf_term_display", "panel"),
            "security_level": self._safe_current_data("_sf_security_level", 0),
            "debug": self._safe_bool_checked("_sf_debug", False),
        }

    def _settings_form_is_dirty(self) -> bool:
        if self._panel_mode != _PANEL_SETTINGS:
            return False
        if self._settings_initial_snapshot is None:
            return False
        return self._snapshot_settings_form() != self._settings_initial_snapshot

    def _ask_settings_dirty_action(self) -> str:
        dlg = QDialog(self)
        dlg.setObjectName("dialogSurface")
        dlg.setWindowTitle(tr("dirty.title"))
        dlg.setModal(True)
        dlg.setMinimumWidth(420)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title_lbl = PlainLabel(tr("dirty.title"))
        title_lbl.setObjectName("dialogTitle")
        layout.addWidget(title_lbl)

        msg_lbl = PlainLabel(tr("dirty.settings.body"))
        msg_lbl.setWordWrap(True)
        layout.addWidget(msg_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        cancel_btn = QPushButton(tr("dialog.cancel"))
        cancel_btn.setObjectName("secondaryBtn")
        cancel_btn.clicked.connect(lambda: dlg.done(0))
        btn_row.addWidget(cancel_btn)

        discard_btn = QPushButton(tr("dirty.discard"))
        discard_btn.setObjectName("dangerBtn")
        discard_btn.clicked.connect(lambda: dlg.done(1))
        btn_row.addWidget(discard_btn)

        apply_btn = QPushButton(tr("dirty.apply"))
        apply_btn.setObjectName("primaryBtn")
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(lambda: dlg.done(2))
        btn_row.addWidget(apply_btn)

        layout.addLayout(btn_row)

        code = dlg.exec()
        if code == 2:
            return "apply"
        if code == 1:
            return "discard"
        return "cancel"

    def _guard_leave_form(self) -> bool:
        if self._leave_guard_active:
            # Drop re-entrant navigation calls to avoid double-trigger side effects.
            return False

        self._leave_guard_active = True
        try:
            if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
                if not self._form_is_dirty():
                    return True
                discard = StyledMessageBox.question(
                    self, tr("dirty.title"), tr("dirty.body"),
                    yes_text=tr("dirty.discard"), no_text=tr("dirty.keep")
                )
                if discard:
                    self._ef_initial_snapshot = None
                return discard

            if self._panel_mode == _PANEL_SETTINGS:
                if not self._settings_form_is_dirty():
                    return True
                action = self._ask_settings_dirty_action()
                if action == "cancel":
                    return False
                if action == "apply":
                    if not self._save_settings_form(navigate_home=False):
                        return False
                else:
                    self._sf_revert_accent_preview()
                self._settings_initial_snapshot = None
                return True

            return True
        finally:
            self._leave_guard_active = False

    def _name_is_duplicate(self, name: str, exclude_id: str | None = None) -> bool:
        """Returns True if another connection already uses this name (case-insensitive)."""
        name_lower = name.strip().lower()
        for c in self._mgr.get_all(include_templates=False):
            if c.name.lower() == name_lower and c.id != exclude_id:
                return True
        return False

    def _validate_edit_form(self):
        required = ("_ef_name", "_ef_host", "_ef_user")
        is_valid = True
        for attr in required:
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            try:
                text = widget.text().strip()
                invalid = not text
                if attr == "_ef_name" and text and not _is_safe_label(text):
                    invalid = True
                elif attr == "_ef_host" and text and not is_valid_host(text):
                    invalid = True
                elif attr == "_ef_name" and text and _is_safe_label(text):
                    excl = getattr(self, "_ef_conn", None)
                    excl_id = excl.id if excl and self._panel_mode == _PANEL_EDIT else None
                    if self._name_is_duplicate(text, exclude_id=excl_id):
                        invalid = True
                widget.setProperty("invalid", "true" if invalid else "false")
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                is_valid = is_valid and (not invalid)
            except RuntimeError:
                is_valid = False

        for btn_name in ("_rp_save_top_btn", "_rp_save_btn", "_rp_edit_save_btn"):
            btn = getattr(self, btn_name, None)
            if btn is None:
                continue
            try:
                btn.setEnabled(is_valid and not self._saving_in_progress)
            except RuntimeError:
                pass

    def _template_name_is_duplicate(self, name: str, exclude_id: str | None = None) -> bool:
        """Returns True if a template with this name already exists (case-insensitive)."""
        name_lower = name.strip().lower()
        for c in self._mgr.get_templates():
            if c.name.lower() == name_lower and c.id != exclude_id:
                return True
        return False

    def _suggest_unique_template_name(self, base_name: str, exclude_id: str | None = None) -> str:
        """Returns a unique template name, appending 1, 2 etc. if the base name is taken
        (no brackets: the name check refuses them)."""
        if not self._template_name_is_duplicate(base_name, exclude_id):
            return base_name
        counter = 1
        while True:
            candidate = f"{base_name} {counter}"
            if not self._template_name_is_duplicate(candidate, exclude_id):
                return candidate
            counter += 1

    def _ask_template_name(self, base_name: str, exclude_id: str | None = None) -> str | None:
        """Shows a styled input dialog for the template name. Returns the chosen name or None if cancelled."""
        suggested = self._suggest_unique_template_name(base_name, exclude_id)
        while True:
            text, ok = StyledInputDialog.get_text(
                self,
                tr("addedit.template.name.title"),
                tr("addedit.template.name.label"),
                suggested,
            )
            if not ok:
                return None
            if not text:
                StyledMessageBox.critical(self, tr("dialog.error"), tr("addedit.required.name"))
                suggested = text
                continue
            if not _is_safe_label(text):
                StyledMessageBox.critical(self, tr("dialog.error"), tr("addedit.name.invalid"))
                suggested = text
                continue
            if self._template_name_is_duplicate(text, exclude_id):
                StyledMessageBox.critical(self, tr("dialog.error"), tr("addedit.template.name.duplicate"))
                suggested = text
                continue
            return text

    def _ef_collect_protocol_fields(self) -> dict:
        """
        Protocol-dependent Connection fields taken from the edit form.

        SSH-only values (key files, drive letter, CLI access) are cleared for
        FTP/FTPS so a protocol switch cannot leave stale data behind.
        """
        protocol = self._ef_current_protocol()
        is_ftp = protocol in (PROTOCOL_FTP, PROTOCOL_FTPS)
        cli_enabled = (not is_ftp) and self._safe_bool_checked("_ef_cli_cb", False)
        return {
            "protocol": protocol,
            "ftp_implicit_tls": (protocol == PROTOCOL_FTPS
                                 and self._safe_bool_checked("_ef_ftp_implicit", False)),
            "ftp_passive": self._safe_bool_checked("_ef_ftp_passive", True),
            "ftp_verify_cert": self._safe_bool_checked("_ef_ftp_verify", True),
            "key_path": "" if is_ftp else self._safe_lineedit_text("_ef_key"),
            "putty_key_path": "" if is_ftp else self._safe_lineedit_text("_ef_putty_key"),
            "drive_letter": "" if is_ftp else self._safe_current_data("_ef_drive", "Z:"),
            "cli_access_enabled": cli_enabled,
            "cli_access_key": (self._safe_lineedit_text("_ef_cli_key")
                               if cli_enabled else None),
        }

    def _save_edit_form(self):
        if not getattr(self, "_ef_conn", None):
            self._show_inline_message(tr("dialog.error"), "Formular ist nicht verfügbar. Bitte erneut öffnen.", is_error=True)
            return
        import dataclasses
        import uuid
        conn = self._ef_conn
        name = self._safe_lineedit_text("_ef_name")
        host = self._safe_lineedit_text("_ef_host")
        user = self._safe_lineedit_text("_ef_user")
        is_template = self._safe_bool_checked("_ef_template_cb", False)
        # Editing a host: the template box saves a COPY as template; the host
        # itself stays (and stays mounted). Editing a template keeps it one.
        make_copy = is_template and not conn.is_template
        errors = []
        if not name: errors.append(tr("addedit.required.name"))
        elif not _is_safe_label(name): errors.append(tr("addedit.name.invalid"))
        elif (not is_template or make_copy) and self._name_is_duplicate(name, exclude_id=conn.id): errors.append(tr("addedit.name.duplicate"))
        if not host: errors.append(tr("addedit.required.host"))
        elif not is_valid_host(host): errors.append(tr("addedit.host.invalid"))
        if not user: errors.append(tr("addedit.required.user"))
        fields = self._ef_collect_protocol_fields()
        locked = bool(getattr(self, "_ef_mount_locked", False))
        if not locked and not is_template:
            letter_error = self._drive_letter_conflict(fields.get("drive_letter"), exclude_id=conn.id)
            if letter_error:
                errors.append(letter_error)
        if errors:
            self._show_inline_message(tr("addedit.required.title"), "\n".join(errors), is_error=True)
            return

        tpl_name = None
        if is_template:
            tpl_name = self._ask_template_name(name, exclude_id=conn.id)
            if tpl_name is None:
                return
            if not make_copy:
                name = tpl_name

        # PuTTY disabled globally: its field is not in the form, keep the path.
        if getattr(self, "_ef_putty_key", None) is None and fields["protocol"] == conn.protocol:
            fields["putty_key_path"] = conn.putty_key_path

        # Start from the stored host so fields the form does not show
        # (template_id, …) survive the save.
        updated = dataclasses.replace(
            conn,
            name=name, host=host, user=user,
            remote_path=self._safe_lineedit_text("_ef_path") or "/",
            port=self._safe_spin_value("_ef_port", 22),
            auth_method=self._safe_current_data("_ef_auth", "password"),
            password=self._safe_lineedit_raw("_ef_pw"),
            groups=self._safe_lineedit_text("_ef_groups"),
            notes=self._safe_plain_text("_ef_notes"),
            is_template=is_template and not make_copy,
            **fields,
        )
        if locked:
            # Mounted: the running mount depends on these, keep the stored values.
            updated = dataclasses.replace(
                updated, **{f: getattr(conn, f) for f in self._EF_MOUNT_LOCKED_FIELDS})
        self._mgr.update(updated)

        if make_copy:
            # Templates are stored without credentials; a CLI key must stay unique.
            self._mgr.add(dataclasses.replace(
                updated, id=str(uuid.uuid4()), name=tpl_name, is_template=True,
                template_id=None, password="", key_path="", putty_key_path="",
                cli_access_enabled=False, cli_access_key=None,
            ))

        if updated.name != conn.name and self._cards.get(conn.id) and self._cards[conn.id].is_mounted:
            # Renamed while mounted: Explorer shows the name as drive label.
            try:
                self._controller._set_drive_label(
                    dataclasses.replace(updated, drive_letter=self._effective_letter(updated)), delay=0)
            except Exception as e:
                logger.warning(f"Laufwerksbezeichnung nicht aktualisiert: {e}")

        self._refresh_list()
        self._set_status(tr("status.template_copy_saved", name=tpl_name) if make_copy
                         else tr("status.saved"))
        # Reopen info panel for the updated connection
        self._open_info_panel(conn.id)

    def _drive_letter_conflict(self, letter, exclude_id=None) -> str | None:
        """Shared letters off: an error text if another host already has *letter*."""
        from src.drive_utils import norm_letter
        letter = norm_letter(letter)
        if not letter or self._mgr.get_settings().allow_shared_drive_letters:
            return None
        other = next((c for c in self._mgr.get_connections()
                      if c.id != exclude_id and not c.is_ftp
                      and norm_letter(c.drive_letter) == letter), None)
        return tr("addedit.drive.taken", drive=letter, name=other.name) if other else None

    def _save_add_form(self):
        name = self._safe_lineedit_text("_ef_name")
        host = self._safe_lineedit_text("_ef_host")
        user = self._safe_lineedit_text("_ef_user")
        is_tpl = self._safe_bool_checked("_ef_template_cb", False)
        errors = []
        if not name: errors.append(tr("addedit.required.name"))
        elif not _is_safe_label(name): errors.append(tr("addedit.name.invalid"))
        elif not is_tpl and self._name_is_duplicate(name): errors.append(tr("addedit.name.duplicate"))
        if not host: errors.append(tr("addedit.required.host"))
        elif not is_valid_host(host): errors.append(tr("addedit.host.invalid"))
        if not user: errors.append(tr("addedit.required.user"))
        if not is_tpl:
            letter_error = self._drive_letter_conflict(self._safe_current_data("_ef_drive", ""))
            if letter_error and self._ef_current_protocol() == PROTOCOL_SFTP:
                errors.append(letter_error)
        if errors:
            self._show_inline_message(tr("addedit.required.title"), "\n".join(errors), is_error=True)
            return

        if is_tpl:
            tpl_name = self._ask_template_name(name)
            if tpl_name is None:
                return
            name = tpl_name

        # Templates are stored without any credentials.
        fields = self._ef_collect_protocol_fields()
        if is_tpl:
            fields["key_path"] = ""
            fields["putty_key_path"] = ""

        new_conn = Connection(
            name=name, host=host, user=user,
            remote_path=self._safe_lineedit_text("_ef_path") or "/",
            port=self._safe_spin_value("_ef_port", 22),
            auth_method=self._safe_current_data("_ef_auth", "password"),
            password="" if is_tpl else self._safe_lineedit_raw("_ef_pw"),
            groups=self._safe_lineedit_text("_ef_groups"),
            notes=self._safe_plain_text("_ef_notes"),
            is_template=is_tpl,
            **fields,
        )
        self._mgr.add(new_conn)
        self._refresh_list()
        self._set_status(tr("status.saved"))
        self._ef_initial_snapshot = self._snapshot_form()
        self._open_info_panel(new_conn.id)

    def _save_settings_form(self, navigate_home: bool = True) -> bool:
        if self._sf_term_putty.isChecked():
            import os as _os
            path = self._sf_putty_path.text().strip()
            if not path:
                self._show_inline_message("PuTTY", tr("settings.putty_missing"), is_error=True)
                return False
            if not _os.path.exists(path):
                self._show_inline_message(
                    tr("settings.putty_not_found_title"),
                    tr("settings.putty_not_found", path=path),
                    is_error=True
                )
                return False

        if self._sf_term_putty.isChecked():
            _tc = "putty"
        elif self._sf_term_xterm.isChecked():
            _tc = "xterm"
        else:
            _tc = "ssh"

        old_lang = current_language()
        _sec = 0 if _tc == "xterm" else self._sf_security_level.currentIndex()
        new_settings = AppSettings(
            start_with_windows=self._sf_start.isChecked(),
            minimize_to_tray=self._sf_tray.isChecked(),
            require_admin=self._sf_admin.isChecked(),
            check_interval_seconds=self._sf_interval.value(),
            auto_reconnect=self._sf_auto_reconnect.isChecked(),
            auto_remount_on_lost=self._sf_auto_remount.isChecked(),
            auto_reconnect_mounts=self._sf_auto_reconnect.isChecked(),
            debug_mode=self._sf_debug.isChecked(),
            terminal_client=_tc,
            use_putty=(_tc == "putty"),
            putty_path=self._sf_putty_path.text().strip(),
            language=self._sf_lang.currentData() or "en",
            theme=self._sf_theme.currentData() or "dark",
            security_level=_sec,
            allow_passwordless_key_auth=_sec >= 1,
            allow_insecure_password_auth=_sec >= 2,
            telemetry_enabled=getattr(self, "_sf_telemetry").isChecked() if hasattr(self, "_sf_telemetry") else False,
            telemetry_prompt_shown=getattr(self._mgr.get_settings(), "telemetry_prompt_shown", False),
            sshfs_disable_cache=self._sf_sshfs_disable_cache.isChecked(),
            sshfs_ignore_config=self._sf_sshfs_ignore_config.isChecked(),
            accent_color="" if self._sf_accent == DEFAULT_ACCENT else self._sf_accent,
            accent_text_color=self._sf_accent_text,
            background_network=self._sf_network.isChecked(),
            allow_shared_drive_letters=self._sf_shared_letters.isChecked(),
            auto_pick_free_drive_letter=(self._sf_shared_letters.isChecked()
                                         and self._sf_auto_pick_letter.isChecked()),
            terminal_display=self._sf_term_display.currentData() or "panel",
            terminal_font_size=self._sf_font_size.value(),
        )
        self._mgr.save_settings(new_settings)
        # "Start with Windows" was only stored before and never reached the
        # Run key the installer writes.
        from src import autostart
        _autostart = autostart.is_enabled()
        if _autostart is not None and _autostart != new_settings.start_with_windows:
            autostart.set_enabled(new_settings.start_with_windows)
        self._apply_settings_object(new_settings)
        self._settings_initial_snapshot = self._snapshot_settings_form()
        self._set_status(tr("status.settings_saved"))
        if navigate_home:
            self._nav_home()
        if new_settings.language != old_lang:
            self._show_inline_message("Info", tr("settings.language.restart"))
        return True

    # ------------------------------------------------------------------
    # Inline message helper
    # ------------------------------------------------------------------

    def _show_inline_message(self, title: str, msg: str, is_error: bool = False):
        """Show a brief status message in the status bar."""
        self._set_status(f"{'⚠ ' if is_error else ''}{title + ': ' if title else ''}{msg.splitlines()[0]}")

    def _err_popup(self, title: str, message: str) -> None:
        """Error dialog with a copy-to-clipboard button. Also persists title+first line in status bar."""
        self._set_error_status(f"⚠ {title}: {message.splitlines()[0]}")

        dlg = QDialog(self)
        dlg.setObjectName("dialogSurface")
        dlg.setWindowTitle(title)
        dlg.setModal(True)
        dlg.setMinimumWidth(420)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title_lbl = PlainLabel(title)
        title_lbl.setObjectName("dialogTitle")
        layout.addWidget(title_lbl)

        msg_lbl = PlainLabel(message)
        msg_lbl.setObjectName("errorLabel")
        msg_lbl.setWordWrap(True)
        layout.addWidget(msg_lbl, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        copy_btn = QPushButton()
        copy_btn.setObjectName("rpHeaderBtn")
        copy_btn.setFixedSize(32, 32)
        copy_btn.setIcon(svg_icon("copy", "#aab4c4", 16))
        copy_btn.setIconSize(QSize(16, 16))
        copy_btn.setToolTip(tr("dialog.copy_error"))
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _clip_text = f"{title}\n\n{message}"
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(_clip_text))
        btn_row.addWidget(copy_btn)
        btn_row.addStretch()

        ok_btn = QPushButton("OK")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(dlg.accept)
        ok_btn.setDefault(True)
        btn_row.addWidget(ok_btn)

        layout.addLayout(btn_row)
        dlg.exec()

    def _set_error_status(self, msg: str) -> None:
        """Set a persistent error message in the status bar (no timeout)."""
        self._set_status(msg)

    def _show_mount_failure_dialog(self, conn: Connection | None, message: str) -> bool:
        """Show a richer failure dialog that mirrors the website demo's guidance blocks."""
        dialog = QDialog(self)
        dialog.setObjectName("mountErrorDialog")
        dialog.setWindowTitle(tr("mount.failed.title"))
        dialog.setModal(True)
        dialog.setMinimumWidth(540)

        outer = QVBoxLayout(dialog)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        title = PlainLabel(tr("mount.failed.title"))
        title.setObjectName("dialogTitle")
        outer.addWidget(title)

        lead = PlainLabel(tr("mount.failed.main", name=conn.name if conn else "?"))
        lead.setObjectName("mountErrorLead")
        lead.setWordWrap(True)
        outer.addWidget(lead)

        checks_frame = QFrame()
        checks_frame.setObjectName("mountErrorBlock")
        checks_layout = QVBoxLayout(checks_frame)
        checks_layout.setContentsMargins(14, 12, 14, 12)
        checks_layout.setSpacing(0)
        checks = PlainLabel(
            tr(
                "mount.failed.troubleshoot",
                host=conn.host if conn else "?",
                port=conn.port if conn else "?",
            ).strip()
        )
        checks.setObjectName("mountErrorBody")
        checks.setWordWrap(True)
        checks_layout.addWidget(checks)
        outer.addWidget(checks_frame)

        details = PlainLabel(tr("mount.failed.details", msg=message).strip())
        details.setObjectName("mountErrorDetails")
        details.setWordWrap(True)
        details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(details)

        btn_row = QHBoxLayout()
        btn_row.addStretch()

        close_btn = QPushButton(tr("dialog.close"))
        close_btn.setObjectName("secondaryBtn")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(dialog.reject)
        btn_row.addWidget(close_btn)

        retry_btn = QPushButton(tr("mount.failed.retry"))
        retry_btn.setObjectName("primaryBtn")
        retry_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        retry_btn.setDefault(True)
        retry_btn.clicked.connect(dialog.accept)
        btn_row.addWidget(retry_btn)

        outer.addLayout(btn_row)
        return dialog.exec() == QDialog.DialogCode.Accepted

    # ------------------------------------------------------------------
    # Info panel helpers
    # ------------------------------------------------------------------

    def _on_rp_edit_clicked(self):
        """Edit button in right panel header."""
        if self._panel_conn_id:
            self._open_edit_panel(self._panel_conn_id)

    def _on_rp_info_clicked(self):
        """Info button in right panel header - opens system info panel with toggle logic."""
        if self._panel_conn_id:
            if self._panel_mode == _PANEL_SYSINFO and self._panel_conn_id == self._panel_conn_id:
                self._close_right_panel()
            else:
                self._open_sysinfo_panel(self._panel_conn_id)

    # ------------------------------------------------------------------
    # Card selection
    # ------------------------------------------------------------------

    def _select_card(self, conn_id: str):
        if conn_id != self._panel_conn_id and not self._guard_leave_form():
            return
        if self._selected_id and self._selected_id in self._cards:
            prev = self._cards[self._selected_id]
            prev.setProperty("selected", False)
            prev.style().unpolish(prev)
            prev.style().polish(prev)

        self._selected_id = conn_id
        if conn_id in self._cards:
            card = self._cards[conn_id]
            card.setProperty("selected", True)
            card.style().unpolish(card)
            card.style().polish(card)

        # Card click always shows connection details (not sysinfo)
        if self._panel_mode not in (_PANEL_INFO, _PANEL_EDIT) or self._panel_conn_id != conn_id:
            self._open_info_panel(conn_id)

    @pyqtSlot(str)
    def _on_info_requested(self, conn_id: str):
        """[i] button clicked — always shows system info, toggles closed on second click."""
        if self._panel_mode == _PANEL_SYSINFO and self._panel_conn_id == conn_id:
            self._close_right_panel()
        else:
            self._open_sysinfo_panel(conn_id)

    def _update_status(self):
        connections = self._mgr.get_all()
        total = len(connections)
        mounted = sum(1 for c in self._cards.values() if c.is_mounted)
        if total:
            active_str = tr("badge.n_active", n=total)
            mount_str  = tr("badge.n_mounted", n=mounted)
            self._badge_lbl.setText(f"{active_str} · {mount_str}")
        else:
            self._badge_lbl.setText("")
        # without connections the badge would be an empty pill
        self._badge_lbl.setVisible(bool(total))
        self._mount_count_lbl.setText(
            tr("status.mounted_short", n=mounted) if mounted else tr("status.mounted_none")
        )

    # ------------------------------------------------------------------
    # Mount state polling
    # ------------------------------------------------------------------

    def _poll_mount_states(self):
        mounted = self._compute_mounted([c.connection for c in self._cards.values()])

        for conn_id, card in self._cards.items():
            conn = card.connection
            if conn.is_ftp:
                continue        # never mounted, nothing to poll
            is_mounted_now = conn_id in mounted
            card.set_mounted_letter(mounted.get(conn_id))
            if is_mounted_now != card.is_mounted:
                card.update_mount_state(is_mounted_now)
                # Refresh open panel for this connection on mount state change
                if self._panel_conn_id == conn_id:
                    if self._panel_mode == _PANEL_INFO:
                        self._open_info_panel(conn_id)
                    elif self._panel_mode == _PANEL_SYSINFO:
                        self._open_sysinfo_panel(conn_id)

        self._update_status()
        self._check_hostkey_requests()

    # ------------------------------------------------------------------
    # Changed host keys that NEO SSHFS-Win refused
    # ------------------------------------------------------------------

    def _check_hostkey_requests(self):
        """NEO SSHFS-Win does not connect a \\\\sshfs drive (Explorer, net use) while
        the server shows another host key, and keeps a request for the user.
        Cheap on every poll: sshfs-win.exe only runs when the request folder changed."""
        from src import neo_hostkeys
        if self._hostkey_worker is not None or self._hostkey_asking:
            return
        stamp = neo_hostkeys.folder_stamp(self._hostkey_folder)
        if stamp is None or stamp == self._hostkey_stamp:
            return
        self._hostkey_stamp = stamp
        from src.ui.worker import CallWorker
        worker = CallWorker(neo_hostkeys.list_requests, self)
        worker.done.connect(self._on_hostkey_requests)
        worker.finished.connect(worker.deleteLater)
        self._hostkey_worker = worker
        worker.start()

    def _on_hostkey_requests(self, requests, error):
        self._hostkey_worker = None
        if error is not None:
            logger.debug(f"Host key requests could not be read: {error}")
            return
        for request in requests or ():
            if request.token in self._hostkey_seen:
                continue            # asked in this session; a new refused mount asks again
            self._hostkey_seen.add(request.token)
            self._ask_hostkey_request(request)

    def _ask_hostkey_request(self, request):
        from src import neo_hostkeys
        from src.ui.dialogs.host_key_request_dialog import ACCEPT, LATER, HostKeyRequestDialog
        logger.warning(f"NEO SSHFS-Win: host key of {request.name} changed, "
                       f"{request.drive} ({request.mount}) not connected")
        self._hostkey_asking = True
        try:
            choice = HostKeyRequestDialog.ask(self, request)
        finally:
            self._hostkey_asking = False
        if choice == LATER:
            self._set_status(tr("hostkey_request.postponed", name=request.name))
            return
        decide = neo_hostkeys.accept if choice == ACCEPT else neo_hostkeys.reject
        ok, output = decide(request)
        if not ok:
            logger.error(f"NEO SSHFS-Win: hostkey {choice} {request.name} failed: {output}")
            StyledMessageBox.warning(self, tr("hostkey_request.title"),
                                     tr("hostkey_request.failed", name=request.name, error=output))
            return
        logger.info(f"NEO SSHFS-Win: hostkey {choice} {request.name} {request.fingerprint}")
        self._set_status(tr("hostkey_request.accepted" if choice == ACCEPT else "hostkey_request.rejected",
                            name=request.name))

    # ------------------------------------------------------------------
    # Action slots
    # ------------------------------------------------------------------

    def _on_add(self):
        self._open_add_panel()

    def _import_from_filezilla(self, dialog_cls=None):
        """Add the sites the user picks from FileZilla's Site Manager (or, with
        *dialog_cls*, the OpenSSH configuration or PuTTY) as connections.

        Names stay unique, and every SFTP site gets a drive letter that is free
        on the system and not yet given to another host (if there is one).
        """
        from src.drive_utils import norm_letter, suggest_free_letter
        from src.filezilla_import import import_name, to_connection, unique_name
        from src.ui.dialogs.filezilla_import_dialog import FileZillaImportDialog

        dlg = (dialog_cls or FileZillaImportDialog)(self._mgr.get_connections(), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sites = dlg.selected()
        if not sites:
            return
        names = {c.name for c in self._mgr.get_all(include_templates=True)}
        in_use = self._drives_in_use()
        taken = {norm_letter(c.drive_letter) for c in self._mgr.get_connections() if not c.is_ftp}
        added = 0
        for site in sites:
            name = unique_name(import_name(site.name, site.host), names)
            names.add(name)
            letter = Connection.drive_letter
            if site.protocol == PROTOCOL_SFTP:
                letter = (suggest_free_letter(in_use, taken) or suggest_free_letter(in_use)
                          or Connection.drive_letter)
                taken.add(norm_letter(letter))
            try:
                self._mgr.add(to_connection(site, name, letter))
                added += 1
            except Exception as e:
                logger.error(f"FileZilla import of {site.host} failed: {e}")
        logger.info(f"FileZilla import: {added} of {len(sites)} sites added")
        self._close_right_panel_force()
        self._refresh_list()
        self._set_status(tr("status.fz_imported", n=added))

    def _on_delete(self):
        conn_id = self._panel_conn_id or self._selected_id
        if not conn_id:
            self._set_status(tr("delete.select_one"))
            return
        self._delete_connection(conn_id)

    def _delete_connection(self, conn_id: str):
        conn = self._mgr.get_by_id(conn_id)
        if not conn or conn_id in self._workers:     # connecting or disconnecting
            return
        card = self._cards.get(conn_id)
        if card and card.is_mounted:
            if not StyledMessageBox.question(
                self, tr("delete.title"),
                tr("delete.mounted_confirm", name=conn.name),
                yes_text=tr("delete.anyway"), no_text=tr("dialog.cancel"), destructive=True
            ):
                return
            # Disconnect in the worker (it can take many seconds) and delete
            # once the drive is gone. If that fails, the host stays: without
            # it, nothing in the app could disconnect the drive any more.
            if conn_id not in self._workers:
                self._delete_after_unmount.add(conn_id)
                self._on_unmount(conn_id)
            return
        if not StyledMessageBox.question(
            self, tr("delete.title"),
            tr("delete.confirm", name=conn.name),
            yes_text=tr("main.delete"), no_text=tr("dialog.cancel"), destructive=True
        ):
            return
        self._delete_now(conn)

    def _delete_now(self, conn):
        self._mgr.delete(conn.id)
        if self._panel_conn_id == conn.id:       # another host may be open by now
            self._close_right_panel_force()
        self._refresh_list()
        self._set_status(tr("status.connection_deleted", name=conn.name))

    def _prepare_auth(self, conn, parent=None):
        """parent: the window the questions belong to (the file browser asks too)."""
        import copy
        conn = copy.copy(conn)
        parent = parent or self

        if conn.auth_method == "ask":
            has_key = bool(conn.key_path or conn.putty_key_path)
            dlg = _AuthMethodDialog(
                parent,
                conn.name,
                has_key=has_key,
                prefer_key=has_key and not conn.password,
            )
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            conn.auth_method = dlg.selected_auth_method()

        if conn.auth_method == "password" and not conn.password:
            pw, ok = StyledInputDialog.get_password(
                parent, tr("auth.enter_password.title"),
                tr("auth.enter_password.prompt", name=conn.name),
            )
            if not ok:
                return None
            conn.password = pw

        return conn

    def _reject_ftp_action(self, conn, message_key: str) -> bool:
        """
        Block SSH-only actions (mount, terminal) on FTP/FTPS connections.

        Returns True when the action was rejected and the caller must stop.
        """
        if conn is None or not conn.is_ftp:
            return False
        proto = conn.protocol_label
        self._err_popup(
            tr("ftp.mount_unsupported.title", proto=proto),
            tr(message_key, name=conn.name, proto=proto),
        )
        card = self._cards.get(conn.id)
        if card:
            card.hide_loading()
        return True

    @pyqtSlot(str)
    def _on_mount(self, conn_id: str):
        self._mount(conn_id, interactive=True)

    def _mount(self, conn_id: str, interactive: bool = True):
        """Mount a host. interactive=False (auto-reconnect at start) never asks:
        if the letter is taken and no free one may be picked, the host is skipped."""
        if conn_id in self._workers:
            return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        if self._reject_ftp_action(conn, "ftp.mount_unsupported"):
            return
        # Settle the drive letter first: never ask for a password and then
        # report that the letter is taken.
        letter = self._resolve_mount_letter(conn, interactive)
        if letter is None:
            card = self._cards.get(conn_id)
            if card:
                card.hide_loading()
            return
        conn = self._prepare_auth(self._mgr.get_by_id(conn_id) or conn)
        if conn is None:
            card = self._cards.get(conn_id)
            if card:
                card.hide_loading()
            return
        self._start_mount_worker(conn_id, conn, letter)

    def _start_mount_worker(self, conn_id: str, conn, letter: str):
        """Run the mount on *letter* (conn is a copy prepared by _prepare_auth)."""
        conn.drive_letter = letter
        self._mount_targets[conn_id] = letter
        self._set_status(tr("status.connecting", name=conn.name, drive=letter))
        card = self._cards.get(conn_id)
        if card:
            card.show_loading(tr("card.loading.connect"))
        settings = self._mgr.get_settings()
        worker = MountWorker(
            conn, self._controller,
            disable_cache=bool(getattr(settings, "sshfs_disable_cache", False)),
            ignore_config=bool(getattr(settings, "sshfs_ignore_config", False)),
            reconnect=bool(getattr(settings, "auto_remount_on_lost", True)),
        )
        worker.finished.connect(self._on_mount_finished)
        self._workers[conn_id] = worker
        worker.start()

    # ── drive letters ──────────────────────────────────────────────────────

    def _drives_in_use(self) -> set[str]:
        from src.drive_utils import norm_letter
        return {l for l in (norm_letter(k) for k in self._controller.get_mounted_drives()) if l}

    def _compute_mounted(self, connections=None) -> dict[str, str]:
        """Which host is mounted on which letter; also remembered for
        _effective_letter(). See drive_utils.resolve_mounted."""
        from src.drive_utils import norm_letter, resolve_mounted
        if connections is None:
            connections = self._mgr.get_connections()
        in_use = self._drives_in_use()
        # Hosts the app has no mount record for only count as mounted if their
        # letter really holds an SSHFS mount (not a USB stick on that letter).
        unrecorded = {norm_letter(c.drive_letter) for c in connections
                      if c.id not in self._active_mounts and not c.is_ftp}
        candidates = unrecorded & in_use
        ours = self._controller.sshfs_letters(candidates) if candidates else set()
        self._mounted_letters = resolve_mounted(
            connections, self._active_mounts, in_use, ours)
        return self._mounted_letters

    def _effective_letter(self, conn) -> str:
        """The letter the host is mounted on, else its configured letter."""
        from src.drive_utils import norm_letter
        return (self._mounted_letters.get(conn.id)
                or norm_letter(self._active_mounts.get(conn.id))
                or conn.drive_letter)

    def _resolve_mount_letter(self, conn, interactive: bool = True) -> str | None:
        """The letter to mount *conn* on, or None to cancel.

        Never a letter that is in use. If the configured one is taken:
        - shared letters + auto-pick: a random free letter, for this mount only;
        - otherwise (interactive): offer a free letter; accepting stores it on
          the host. Not interactive: skip the host.
        """
        from src.drive_utils import norm_letter, suggest_free_letter
        settings = self._mgr.get_settings()
        shared = bool(getattr(settings, "allow_shared_drive_letters", False))
        auto_pick = shared and bool(getattr(settings, "auto_pick_free_drive_letter", False))
        wanted = norm_letter(conn.drive_letter)
        # Letters of mounts that are still starting: Windows does not show the
        # drive yet, and WinFsp lets a second mount take the same letter. The
        # later one then hid the earlier one under its name.
        pending = {cid: norm_letter(target) for cid, target in self._mount_targets.items()
                   if cid != conn.id}
        in_use = self._drives_in_use() | {l for l in pending.values() if l}
        if wanted and wanted not in in_use:
            return wanted

        others = [c for c in self._mgr.get_connections()
                  if c.id != conn.id and not c.is_ftp]
        mounted = self._compute_mounted()
        if conn.id in mounted:
            return None                     # already mounted
        # Letters other hosts are configured for: avoided where possible, and
        # always when letters may not be shared.
        taken_by_hosts = {norm_letter(c.drive_letter) for c in others}
        busy = wanted or conn.drive_letter

        if auto_pick:
            pick = (suggest_free_letter(in_use, taken_by_hosts, randomize=True)
                    or suggest_free_letter(in_use, randomize=True))
            if pick:
                logger.info(f"Mount {conn.name}: {busy} belegt, nutze {pick} (nur für diesen Mount)")
                self._set_status(tr("status.mount_other_letter", name=conn.name,
                                    drive=busy, other=pick))
                return pick
        else:
            pick = suggest_free_letter(in_use, taken_by_hosts)
            if pick is None and shared:
                pick = suggest_free_letter(in_use)

        if pick is None:
            if interactive:
                StyledMessageBox.warning(self, tr("mount.letter_busy.title"),
                                         tr("mount.letter_busy.none", drive=busy))
            self._set_status(tr("status.mount_letter_busy", name=conn.name, drive=busy))
            return None
        if not interactive:
            self._set_status(tr("status.mount_letter_busy", name=conn.name, drive=busy))
            return None

        owner = next((c for c in others
                      if wanted in (mounted.get(c.id), pending.get(c.id))), None)
        by = (tr("mount.letter_busy.by_host", name=owner.name) if owner
              else tr("mount.letter_busy.by_drive"))
        if not StyledMessageBox.question(
            self, tr("mount.letter_busy.title"),
            tr("mount.letter_busy.body", drive=busy, by=by, other=pick),
            yes_text=tr("mount.letter_busy.switch", other=pick),
            no_text=tr("dialog.cancel"),
        ):
            self._set_status(tr("status.mount_letter_busy", name=conn.name, drive=busy))
            return None
        stored = self._mgr.get_by_id(conn.id)
        if stored is None:
            return None
        stored.drive_letter = pick
        self._mgr.update(stored)
        self._refresh_list()
        return pick

    def _on_mount_finished(self, conn_id: str, result):
        if conn_id in self._workers:
            self._workers[conn_id].deleteLater()
            del self._workers[conn_id]
        conn = self._mgr.get_by_id(conn_id)
        letter = self._mount_targets.pop(conn_id, None) or (conn.drive_letter if conn else "")
        card = self._cards.get(conn_id)
        if card:
            card.hide_loading()
        if result.success:
            self._letter_retry.discard(conn_id)
            self._save_active_mount(conn_id, True, letter)
            self._mounted_letters[conn_id] = letter
            if card:
                card.update_mount_state(True)
                card.set_mounted_letter(letter)
            if conn:
                self._set_status(tr("status.connected", name=conn.name, drive=letter))
            if self._panel_conn_id == conn_id:
                # Keep header mount state and panel content in sync.
                if self._panel_mode == _PANEL_EDIT:
                    # Keep any unsaved edits; just lock the connection fields.
                    self._ef_set_mount_lock(self._ef_should_lock(conn_id))
                elif self._panel_mode == _PANEL_INFO:
                    self._open_info_panel(conn_id)
                elif self._panel_mode == _PANEL_SYSINFO:
                    self._open_sysinfo_panel(conn_id)
                else:
                    self._sync_rp_mount_button(conn_id)
        else:
            name = conn.name if conn else "?"
            # The letter was taken between the check and the mount: start over,
            # which offers another letter (once, so this can never loop).
            if getattr(result, "code", "") == "drive_in_use" and conn_id not in self._letter_retry:
                self._letter_retry.add(conn_id)
                QTimer.singleShot(0, lambda: self._on_mount(conn_id))
                return
            self._letter_retry.discard(conn_id)
            # conn is reloaded and still says "key": a failed password retry
            # must not offer the password again, or the question never ends.
            password_retry = conn_id in self._password_retry
            self._password_retry.discard(conn_id)
            code = getattr(result, "code", "")
            if code in ("sftp_unavailable", "prereq_missing"):
                # Neither the password nor a retry helps: the server did not
                # start SFTP, or WinFsp/SSHFS-Win is missing on this PC.
                StyledMessageBox.critical(self, tr("mount.failed.title"), f"{name}\n\n{result.message}")
                self._set_status(tr("status.connect_failed", name=name))
                self._update_status()
                self._apply_list_filters()
                return
            # SSH Key Fallback: the server refused the key, but a password is stored
            if (conn and conn.auth_method == "key" and conn.password
                    and code == "auth_failed" and not password_retry):
                if self._show_key_fallback_dialog(conn):
                    # Temporär auf Passwort-Auth wechseln und retry
                    conn.auth_method = "password"
                    self._password_retry.add(conn_id)
                    QTimer.singleShot(500, lambda: self._retry_mount_with_password(conn_id, conn, letter))
                    return
            if self._show_mount_failure_dialog(conn, result.message):
                QTimer.singleShot(500, lambda: self._on_mount(conn_id))
                return
            self._set_status(tr("status.connect_failed", name=name))
        self._update_status()
        self._apply_list_filters()

    def _show_key_fallback_dialog(self, conn) -> bool:
        """Zeigt Dialog an, der fragt ob mit Passwort statt Key verbunden werden soll.
        Returns True wenn User zustimmt."""
        return StyledMessageBox.question(
            self, tr("dialog.key_fallback.title"),
            tr("dialog.key_fallback.message", name=conn.name),
            yes_text=tr("dialog.key_fallback.yes"), no_text=tr("dialog.key_fallback.no")
        )

    def _retry_mount_with_password(self, conn_id: str, conn, letter: str):
        """Retry mount with password authentication (on the same letter)."""
        if conn_id in self._workers:
            self._password_retry.discard(conn_id)
            return
        self._start_mount_worker(conn_id, conn, letter)

    @pyqtSlot(str)
    def _on_unmount(self, conn_id: str):
        if conn_id in self._workers:
            return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        letter = self._effective_letter(conn)
        self._set_status(tr("status.disconnecting", drive=letter))
        card = self._cards.get(conn_id)
        if card:
            card.show_loading(tr("card.loading.disconnect"))
        worker = UnmountWorker(conn_id, letter, self._controller)
        worker.finished.connect(self._on_unmount_finished)
        self._workers[conn_id] = worker
        worker.start()

    def _on_unmount_finished(self, conn_id: str, result):
        delete = conn_id in self._delete_after_unmount
        self._delete_after_unmount.discard(conn_id)
        try:
            worker = self._workers.pop(conn_id, None)
            if worker is not None:
                worker.finished.disconnect()
                worker.deleteLater()
        except Exception as e:
            logger.warning(f"Unmount worker cleanup error: {e}")

        try:
            conn = self._mgr.get_by_id(conn_id)
            card = self._cards.get(conn_id)
            if card:
                card.hide_loading()
            if result.success:
                self._mounted_letters.pop(conn_id, None)
                if card:
                    card.update_mount_state(False)
                    card.set_mounted_letter(None)
                self._save_active_mount(conn_id, False)
                if delete and conn:
                    self._delete_now(conn)
                    return
                self._set_status(tr("status.disconnected", name=conn.name if conn else "?"))
                try:
                    if self._panel_conn_id == conn_id:
                        if self._panel_mode == _PANEL_INFO:
                            self._open_info_panel(conn_id)
                        elif self._panel_mode == _PANEL_SYSINFO:
                            self._open_sysinfo_panel(conn_id)
                        elif self._panel_mode == _PANEL_EDIT:
                            self._ef_set_mount_lock(False)
                        else:
                            self._sync_rp_mount_button(conn_id)
                except Exception as e:
                    logger.warning(f"Panel refresh after unmount failed: {e}")
            else:
                self._err_popup(tr("unmount.failed.title"), result.message)
                if conn:
                    self._set_status(tr("status.disconnect_failed", name=conn.name))
        except Exception as e:
            logger.error(f"Unexpected error in unmount callback for {conn_id}: {e}")
        finally:
            try:
                self._update_status()
                self._apply_list_filters()
            except Exception:
                pass

    @pyqtSlot(str)
    def _on_ssh_requested(self, conn_id: str):
        """Dispatcher: routes to integrated xterm panel or external SSH client."""
        if self._reject_ftp_action(self._mgr.get_by_id(conn_id), "ftp.ssh_unsupported"):
            return
        settings = self._mgr.get_settings()
        if getattr(settings, "terminal_client", "ssh") == "xterm":
            self._open_integrated_terminal(conn_id)
        else:
            self._on_ssh_terminal(conn_id)

    def _terminal_location(self, conn_id: str) -> str:
        """
        Where the integrated terminal of conn_id opens: where its sessions
        are, else as the setting says. Changing the setting leaves open
        sessions where they are.
        """
        if conn_id in self._terminal_windows:
            return "window"
        if self._terminal_conn_tabs.get(conn_id):
            return "panel"
        display = getattr(self._mgr.get_settings(), "terminal_display", "panel")
        return "window" if display == "window" else "panel"

    def _open_integrated_terminal(self, conn_id: str, initial_input: str | None = None):
        if self._terminal_location(conn_id) == "window":
            self._open_terminal_window(conn_id, initial_input)
        else:
            self._open_terminal_panel(conn_id, initial_input=initial_input)

    @pyqtSlot(str)
    def _on_ssh_terminal(self, conn_id: str):
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        if self._reject_ftp_action(conn, "ftp.ssh_unsupported"):
            return
        conn = self._prepare_auth(conn)
        if conn is None:
            return
        settings = self._mgr.get_settings()
        self._launch_console(conn, settings, "PuTTY" if settings.use_putty else "SSH")

    def _launch_console(self, conn, settings, backend_label: str) -> None:
        """
        Start the external SSH console off the UI thread. ssh.exe with a
        password checks the host key first (up to 8 s per address for a host
        that does not answer), and the window froze meanwhile. A host-key
        question still comes up on the main thread (the registered prompt).
        """
        from src.filebrowser.threads import TaskRunner
        from src.ssh_launcher import launch_ssh_terminal
        if getattr(self, "_console_runner", None) is None:
            self._console_runner = TaskRunner(self)

        def done(result) -> None:
            success, error = result
            if success:
                self._set_status(tr("status.ssh_started", backend=backend_label, name=conn.name))
            else:
                self._err_popup("SSH-Terminal", error)

        def failed(error: BaseException) -> None:
            self._err_popup("SSH-Terminal", str(error))

        self._console_runner.run(lambda: launch_ssh_terminal(conn, settings), done, failed)

    def _on_ssh_terminal_with_backend(self, conn_id: str, backend: str):
        if self._reject_ftp_action(self._mgr.get_by_id(conn_id), "ftp.ssh_unsupported"):
            return
        if backend == "xterm":
            self._open_terminal_panel(conn_id)
            return

        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        conn = self._prepare_auth(conn)
        if conn is None:
            return

        import copy as _copy
        settings = _copy.copy(self._mgr.get_settings())
        settings.terminal_client = backend
        settings.use_putty = (backend == "putty")
        self._launch_console(conn, settings, "PuTTY" if backend == "putty" else "SSH")

    def _open_sftp_browser(self, conn_id: str, mounted_only: bool = True):
        """
        Open a host in the file browser page (SFTP, FTP or FTPS depending on the connection).

        In mounted_only mode an SFTP connection must be mounted; FTP hosts are
        never mounted, so the requirement does not apply to them.
        """
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        card = self._cards.get(conn_id)
        if not card:
            return
        if mounted_only and not conn.is_ftp and not card.is_mounted:
            return

        # One browser for all hosts: every host is a tab in it. A host that
        # is open already only gets its tab brought to the front.
        browser = self._file_browser
        if browser is not None and browser.has_session(conn_id):
            if self._show_file_browser_page():
                browser.focus_host(conn_id)
            return

        if not self._guard_leave_form():
            return
        conn = self._prepare_auth(conn, parent=self)
        if conn is None:
            return
        self._show_file_browser_page(guard=False)
        self._file_browser.open_host(conn)
        if conn.is_ftp:
            self._set_status(tr(
                "status.ftp_browser_opened", name=conn.name, proto=conn.protocol_label
            ))
        else:
            self._set_status(tr("status.sftp_browser_opened", name=conn.name))

    def _on_open_mounted_path(self, conn_id: str):
        """Open the file browser for the mounted (SFTP) or FTP connection."""
        self._open_sftp_browser(conn_id, mounted_only=True)

    def _file_browser_settings(self):
        """The file browser's settings for this user."""
        if self._fb_settings is None:
            from src.filebrowser.settings import AuthManagerStore, SettingsManager
            self._fb_settings = SettingsManager(AuthManagerStore(self._mgr))
        return self._fb_settings

    def _ensure_file_browser(self):
        """The file browser, created on first use and kept until the app quits."""
        if self._file_browser is None:
            from src.filebrowser.ui.view import FileBrowserView
            theme = self._mgr.get_settings().theme or "dark"
            browser = FileBrowserView(None, self._file_browser_settings(), theme=theme,
                                      terminal_opener=self._open_terminal_at,
                                      hosts=_BrowserHosts(self), parent=self._files_page)
            self._files_page.layout().addWidget(browser)
            self._file_browser = browser
        return self._file_browser

    def _on_file_browser(self):
        """Sidebar: the file browser page (empty until a host is connected)."""
        self._show_file_browser_page()

    def _show_file_browser_page(self, guard: bool = True) -> bool:
        """Switch to the file browser page; False if an unsaved form kept the user."""
        if guard and self._panel_mode != _PANEL_FILES and not self._guard_leave_form():
            return False
        if self.isMinimized() or not self.isVisible():
            self.showNormal()                   # e.g. opened from the tray
        self.raise_()
        self.activateWindow()
        browser = self._ensure_file_browser()
        if self._panel_mode != _PANEL_FILES:
            if self._panel_conn_id and self._panel_conn_id in self._cards:
                self._cards[self._panel_conn_id].set_info_active(False)
            self._clear_fs_content()
            self._set_fullscreen_header("", "", False)
            self._panel_mode = _PANEL_FILES
            self._panel_conn_id = None
        self._main_stack.setCurrentWidget(self._files_page)
        self._set_sidebar_active("files")
        browser.focus_current()
        return True

    def _leave_file_browser_page(self) -> None:
        """Back to the connections page without touching its right panel."""
        self._main_stack.setCurrentIndex(0)
        self._panel_mode = _PANEL_NONE
        self._panel_conn_id = None
        self._set_sidebar_active("home")

    def _on_main_page_changed(self, _index: int) -> None:
        # The browser brings its own F2, Del, Esc, ...: the main window's
        # shortcuts would make them ambiguous (Qt then triggers neither).
        on_files = self._main_stack.currentWidget() is self._files_page
        for shortcut in self._shortcuts:
            shortcut.setEnabled(not on_files)

    def _confirm_quit_with_transfers(self) -> bool:
        """Ask before quitting while file browser transfers are still running."""
        browser = self._file_browser
        busy = browser.active_transfer_count() if browser is not None else 0
        if not busy:
            return True
        return StyledMessageBox.question(
            self, tr("fb.quit.title"), tr("fb.quit.text", count=busy),
            yes_text=tr("fb.quit.yes"), no_text=tr("dialog.cancel"))

    def _close_file_browser(self) -> None:
        """Disconnect the browser's hosts (the application quits)."""
        if self._file_browser is not None:
            self._file_browser.shutdown()
            self._file_browser = None

    def _show_main_window(self) -> None:
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def _open_terminal_from_tray(self, conn_id: str) -> None:
        """Tray menu: the terminal of the host, as its SSH button opens it."""
        xterm = getattr(self._mgr.get_settings(), "terminal_client", "ssh") == "xterm"
        if xterm and self._terminal_location(conn_id) == "panel":
            # The side panel is on the connections page of this window.
            self._show_main_window()
            if self._panel_mode == _PANEL_FILES:
                self._leave_file_browser_page()
            elif self._main_stack.currentIndex() != 0:
                self._nav_home()
                if self._main_stack.currentIndex() != 0:   # an unsaved form kept the user
                    return
        self._on_ssh_requested(conn_id)

    def _open_file_browser_from_tray(self, conn_id: str) -> None:
        self._show_main_window()
        self._open_sftp_browser(conn_id, mounted_only=False)

    def _open_terminal_at(self, conn_id: str, initial_input: str) -> None:
        """Integrated terminal for conn_id, started in a folder (file browser)."""
        if self._terminal_location(conn_id) == "window":
            self._open_terminal_window(conn_id, initial_input)
            return
        if self.isMinimized() or not self.isVisible():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        # The terminal lives in the connections page's right panel.
        if self._panel_mode == _PANEL_FILES:
            self._leave_file_browser_page()
        elif self._main_stack.currentIndex() != 0:
            self._nav_home()
            if self._main_stack.currentIndex() != 0:   # an unsaved form kept the user
                return
        if not self._terminal_conn_tabs.get(conn_id):
            self._open_terminal_panel(conn_id, initial_input=initial_input)
            return
        self._open_terminal_panel(conn_id)
        if self._panel_mode == _PANEL_TERMINAL and self._panel_conn_id == conn_id:
            self._add_terminal_session(conn_id, initial_input)

    def _open_ftp_in_explorer(self, conn_id: str):
        """
        Hand a plain-FTP connection to the Windows Explorer FTP client.

        Only unencrypted FTP is supported by Explorer — FTPS has to stay in the
        built-in browser. The password is deliberately left out of the URL
        (Explorer asks for it) so it never lands in a shell command line or in
        Explorer's history.
        """
        conn = self._mgr.get_by_id(conn_id)
        if not conn or not conn.is_ftp:
            return
        if conn.protocol != PROTOCOL_FTP:
            self._err_popup(
                tr("ftp.mount_unsupported.title", proto=conn.protocol_label),
                tr("ftp.explorer_tls_unsupported"),
            )
            return

        # The host goes into explorer.exe's command line unquoted: a comma
        # starts another argument there, and "\\server" would make Windows
        # log in to that server. Hosts saved before the check get refused.
        if not is_valid_host(conn.host):
            self._err_popup(tr("ftp.mount_unsupported.title", proto=conn.protocol_label),
                            tr("addedit.host.invalid"))
            return
        user = quote(conn.user or "anonymous", safe="")
        port = f":{conn.port}" if conn.port and conn.port != 21 else ""
        path = quote((conn.remote_path or "/").replace("\\", "/"), safe="/")
        host = f"[{conn.host}]" if ":" in conn.host and not conn.host.startswith("[") else conn.host
        url = f"ftp://{user}@{host}{port}{path}"
        try:
            subprocess.Popen([system_program("explorer.exe"), url])
            self._set_status(tr(
                "status.ftp_browser_opened", name=conn.name, proto=conn.protocol_label
            ))
        except OSError as e:
            self._err_popup(
                tr("ftp.mount_unsupported.title", proto=conn.protocol_label),
                tr("ftp.explorer_failed", url=url, err=str(e)),
            )

    @pyqtSlot(str, object)
    def _on_card_context_menu(self, conn_id: str, global_pos):
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        card = self._cards.get(conn_id)
        if not card:
            return

        menu = QMenu(self)
        is_mounted = bool(card.is_mounted)
        is_ftp = bool(conn.is_ftp)

        act_mount = None
        act_explorer = None
        act_explorer_ftp = None
        act_connect_ssh = None
        act_ssh_openssh = act_ssh_putty = act_ssh_xterm = None

        if is_ftp:
            # No SSHFS mount and no SSH terminal for FTP/FTPS — the browser is
            # the main action, with Windows Explorer as the plain-FTP extra.
            act_sftp = menu.addAction(
                tr("card.menu.ftp_browser", proto=conn.protocol_label)
            )
            if conn.protocol == PROTOCOL_FTP:
                act_explorer_ftp = menu.addAction(tr("card.menu.open_explorer_ftp"))
            menu.addSeparator()
        else:
            act_mount = menu.addAction(
                tr("card.menu.unmount") if is_mounted else tr("card.menu.mount")
            )
            menu.addSeparator()

            if is_mounted:
                act_explorer = menu.addAction(tr("card.menu.open_explorer"))
            act_sftp = menu.addAction(tr("card.menu.sftp_browser"))
            menu.addSeparator()

            act_connect_ssh = menu.addAction(tr("card.menu.connect_ssh"))
            ssh_menu = menu.addMenu(tr("card.menu.ssh_open_with"))
            act_ssh_openssh = ssh_menu.addAction(tr("card.menu.ssh_openssh"))
            act_ssh_putty = ssh_menu.addAction(tr("card.menu.ssh_putty"))
            act_ssh_xterm = ssh_menu.addAction(tr("card.menu.ssh_xterm"))
            menu.addSeparator()

        act_edit = menu.addAction(tr("card.menu.edit"))
        act_delete = menu.addAction(tr("card.menu.delete"))

        chosen = menu.exec(global_pos)
        if chosen is None:
            return

        if act_explorer_ftp is not None and chosen == act_explorer_ftp:
            self._open_ftp_in_explorer(conn_id)
        elif act_mount is not None and chosen == act_mount:
            if is_mounted:
                self._on_unmount(conn_id)
            else:
                self._on_mount(conn_id)
        elif act_explorer is not None and chosen == act_explorer:
            self._on_open_explorer(conn_id)
        elif chosen == act_sftp:
            self._open_sftp_browser(conn_id, mounted_only=False)
        elif act_connect_ssh is not None and chosen == act_connect_ssh:
            self._on_ssh_requested(conn_id)
        elif act_ssh_openssh is not None and chosen == act_ssh_openssh:
            self._on_ssh_terminal_with_backend(conn_id, "ssh")
        elif act_ssh_putty is not None and chosen == act_ssh_putty:
            self._on_ssh_terminal_with_backend(conn_id, "putty")
        elif act_ssh_xterm is not None and chosen == act_ssh_xterm:
            self._on_ssh_terminal_with_backend(conn_id, "xterm")
        elif chosen == act_edit:
            self._open_edit_panel(conn_id)
        elif chosen == act_delete:
            self._delete_connection(conn_id)

    def _on_open_explorer(self, conn_id: str):
        """Open the locally mounted drive in Windows Explorer."""
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        card = self._cards.get(conn_id)
        if not card or not card.is_mounted:
            return
        letter = self._effective_letter(conn)
        path = letter.rstrip(":\\/").upper() + ":\\"
        try:
            # Let Explorer resolve the network drive in its own process rather
            # than asking ShellExecute to access a slow mount on the UI thread.
            subprocess.Popen([system_program("explorer.exe"), path], close_fds=True)
            self._set_status(tr("status.explorer_opened", name=conn.name, drive=letter))
        except OSError as e:
            self._err_popup(tr("explorer.failed.title"), f"{path}\n\n{e}")

    def _on_settings(self):
        self._open_settings_panel()

    def _apply_settings(self):
        s = self._mgr.get_settings()
        self._apply_settings_object(s)

    def _apply_settings_object(self, s: AppSettings):
        interval = s.check_interval_seconds * 1000
        if self._poll_timer.interval() != interval:
            self._poll_timer.setInterval(interval)
        self._apply_debug_mode()
        from src.ui.theme import build_stylesheet, set_current_accent
        theme = s.theme or "dark"
        set_current_accent(getattr(s, "accent_color", ""), getattr(s, "accent_text_color", ""))
        set_background_enabled(getattr(s, "background_network", True))
        self._rp_backdrop.update()
        self._fs_backdrop.update()
        QApplication.instance().setStyleSheet(
            build_stylesheet(theme, current_accent(), current_accent_text()))
        self.set_app_theme(theme)          # update custom titlebar palette
        self._apply_titlebar_color(theme)  # kept for any residual DWM calls
        self._update_header_btn_icons(theme)
        self._card_drag.set_accent(current_accent())
        for panel in list(self._terminal_panels.values()):
            panel.set_font_size(getattr(s, "terminal_font_size", 13))
        for window in list(self._terminal_windows.values()):
            window.set_app_theme(theme)
        self._mount_all_btn.setIcon(svg_icon("cloud", current_accent(), 16))
        self._update_filter_ui()
        # Connection cards paint their icons in the theme/accent they were
        # built with, and show duplicate-letter warnings only while letters
        # may not be shared; rebuild them when any of that changed.
        look = (theme, current_accent(), bool(getattr(s, "allow_shared_drive_letters", False)))
        if look != self._applied_look:
            self._applied_look = look
            self._refresh_list()
        # Repaint sidebar icon colors for current theme and active item.
        if self._panel_mode == _PANEL_SETTINGS:
            self._set_sidebar_active("settings")
        elif self._panel_mode == _PANEL_USERS:
            self._set_sidebar_active("users")
        elif self._panel_mode == _PANEL_PROFILE:
            self._set_sidebar_active("profile")
        elif self._panel_mode == _PANEL_FILES:
            self._set_sidebar_active("files")
        else:
            self._set_sidebar_active("home")
        if self._file_browser is not None:
            self._file_browser.set_theme(theme)

    # ── accent colour (settings panel) ────────────────────────────────────────

    def _sf_update_accent_ui(self):
        """Show the pending accent, with an "A" in its text colour, on the
        swatch button."""
        from src.ui.theme import accent_text_color
        color = self._sf_accent
        text = self._sf_accent_text or accent_text_color(color)
        scale = max(1.0, self.devicePixelRatioF())
        pm = QPixmap(round(16 * scale), round(16 * scale))
        pm.setDevicePixelRatio(scale)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(128, 128, 128, 140), 1))
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(0.5, 0.5, 15, 15), 4, 4)
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(text))
        p.drawText(QRectF(0, 0, 16, 16), Qt.AlignmentFlag.AlignCenter, "A")
        p.end()
        self._sf_accent_btn.setIconSize(QSize(16, 16))
        self._sf_accent_btn.setIcon(QIcon(pm))
        self._sf_accent_btn.setText(color.upper())
        self._sf_accent_reset_btn.setEnabled(color != DEFAULT_ACCENT or bool(self._sf_accent_text))

    def _sf_preview_accent(self, color: str, text: str | None = None):
        """Live preview: restyle the app in *color*, with *text* on it
        (default: the pending text colour), without saving it."""
        from src.ui.theme import build_stylesheet, set_current_accent
        set_current_accent(color, self._sf_accent_text if text is None else text)
        theme = self._mgr.get_settings().theme or "dark"
        QApplication.instance().setStyleSheet(
            build_stylesheet(theme, current_accent(), current_accent_text()))
        self._mount_all_btn.setIcon(svg_icon("cloud", current_accent(), 16))
        self._set_sidebar_active("settings")
        if self._file_browser is not None:
            self._file_browser.set_theme(theme)

    def _sf_set_accent(self, color: str, preview: bool, text: str | None = None):
        """*text*: the text colour on the accent ("" = automatic); None keeps it."""
        self._sf_accent = normalize_hex(color) or DEFAULT_ACCENT
        if text is not None:
            self._sf_accent_text = normalize_hex(text) or ""
        self._sf_update_accent_ui()
        if preview:
            self._sf_preview_accent(self._sf_accent)

    def _sf_pick_accent(self):
        from src.ui.widgets.color_picker import AccentColorDialog
        # Cancel makes the dialog preview the colours it started with again.
        chosen = AccentColorDialog.pick(self, self._sf_accent, self._sf_preview_accent,
                                        self._sf_accent_text)
        if chosen is not None:
            color, text = chosen
            self._sf_set_accent(color, preview=False, text=text)

    def _sf_revert_accent_preview(self):
        """Settings discarded: go back to the saved accent if a preview changed it."""
        s = self._mgr.get_settings()
        saved = normalize_hex(getattr(s, "accent_color", "")) or DEFAULT_ACCENT
        saved_text = normalize_hex(getattr(s, "accent_text_color", "")) or ""
        if (current_accent(), current_accent_text()) != (saved, saved_text):
            self._sf_preview_accent(saved, saved_text)

    def _update_header_btn_icons(self, theme: str):
        if theme == "light":
            del_color  = "#b91c1c"
            save_color = "#16a34a"
        else:
            del_color  = "#ffffff"
            save_color = "#ffffff"
        self._rp_del_btn.setIcon(svg_icon("trash", del_color, 15))
        self._rp_save_top_btn.setIcon(svg_icon("floppy", save_color, 15))

    def _apply_titlebar_color(self, theme: str = None):
        """Update the custom titlebar theme (replaces the former DWM caption-colour hack)."""
        if theme is None:
            theme = (self._mgr.get_settings().theme or "dark")
        self.set_app_theme(theme)

    def _apply_debug_mode(self):
        enabled = self._mgr.get_settings().debug_mode
        self._debug_btn.setVisible(enabled)
        # Keep the per-card edit lock in sync with DEBUG mode so mounted hosts
        # become editable (or lock again) without rebuilding the list.
        for card in self._cards.values():
            card.set_debug_edit(enabled)

    def _on_debug(self):
        if not hasattr(self, '_debug_window') or self._debug_window is None:
            self._debug_window = DebugWindow(self)
        self._debug_window.show()
        self._debug_window.raise_()
        self._debug_window.activateWindow()

    def _on_user_management(self):
        if not Session.is_admin():
            return
        self._open_users_panel()

    def _on_change_own_password(self):
        user = Session.current()
        if not user:
            return
        from src.ui.dialogs.login_dialog import ChangePasswordDialog
        ChangePasswordDialog(user.id, self).exec()

    def _on_logout(self):
        from src.ui.dialogs.logout_dialog import LogoutConfirmDialog
        result = LogoutConfirmDialog.ask(self)
        if result == "cancel":
            return
        # Ask about running transfers before the session ends: cancelling
        # there left the app running without a session (no profile, no
        # password change, no user management until a restart).
        if not self._confirm_quit_with_transfers():
            return
        # "logout" unmounts all; "quit" keeps hosts mounted
        Session.logout()
        self.quit_app(unmount=(result == "logout"), confirm=False)

    def _on_profile(self):
        """Show user profile panel for password change."""
        if self._panel_mode == _PANEL_PROFILE:
            self._nav_home()
            return
        if not self._guard_leave_form():
            return
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)
        self._panel_mode = _PANEL_PROFILE
        self._panel_conn_id = None

        self._clear_fs_content()
        self._set_fullscreen_header(tr("main.profile"), tr("profile.title"), True)
        self._build_profile_form()
        self._fs_btn_bar.setVisible(False)
        self._main_stack.setCurrentIndex(1)
        self._set_sidebar_active("profile")

    def _on_about(self):
        from src.ui.dialogs.about_dialog import AboutDialog
        AboutDialog(self).exec()

    # ------------------------------------------------------------------
    # Window close
    # ------------------------------------------------------------------

    def quit_app(self, unmount: bool = True, confirm: bool = True):
        """Proper shutdown: optionally unmount drives, stop bridge, then quit."""
        if confirm and not self._confirm_quit_with_transfers():
            return
        self._explicit_quit = True
        # First: a connect or mount thread waiting for a host-key answer gives
        # up instead of holding up the shutdown below.
        if self._terminal_invoker:
            self._terminal_invoker.close()
        self._close_file_browser()
        if unmount:
            self._shutdown_disconnect_all()
        for window in list(self._terminal_windows.values()):
            window.force_close()
        if self._bridge_server:
            try:
                self._bridge_server.stop()
            except Exception:
                pass
        QApplication.quit()

    def closeEvent(self, event):
        if self._explicit_quit:
            event.accept()
            return

        settings = self._mgr.get_settings()
        if settings.minimize_to_tray:
            event.ignore()
            self.hide()
            self._tray.showMessage(
                display_name(), tr("tray.running"),
                self._tray.MessageIcon.Information, 2000,
            )
        else:
            if not self._confirm_quit_with_transfers():
                event.ignore()
                return
            event.accept()
            self.quit_app(confirm=False)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _set_status(self, msg: str):
        self._status_lbl.setText(msg)

    @pyqtSlot(str)
    def _on_log_record_for_status(self, line: str):
        lu = line.upper()
        if "[ERROR" in lu or "[CRITICAL" in lu:
            short = line.split(" — ", 1)[-1] if " — " in line else line
            self._set_status(f"⚠ {tr('status.error', msg=short[:140])}")

    def _check_prerequisites(self):
        status = SSHFSController.get_install_status()
        if not status["winfsp"] and not status["sshfs_win"]:
            self._set_status(tr("prereq.missing_both"))
        elif not status["winfsp"]:
            self._set_status(tr("prereq.missing_winfsp"))
        elif not status["sshfs_win"]:
            self._set_status(tr("prereq.missing_sshfs"))
        elif status["winfsp_outdated"]:
            version = status["winfsp_outdated"]
            self._set_status(tr("prereq.outdated", version=version))
            QTimer.singleShot(3000, lambda: self._show_winfsp_notice(version))
        else:
            self._set_status(tr("prereq.ok", path=status['sshfs_exe']))

    def _show_winfsp_notice(self, version: str):
        """Once per installed version: this WinFsp has known security holes."""
        from src.config import take_winfsp_notice
        if self.isVisible() and take_winfsp_notice(version):
            self._open_winfsp_update(notice=True)

    def _open_winfsp_update(self, notice: bool = False):
        """Offer the WinFsp update: the notice at the start, later the settings."""
        from src.sshfs_controller import outdated_winfsp
        from src.ui.dialogs.winfsp_update_dialog import WinfspUpdateDialog
        version = outdated_winfsp()
        if not version:
            return
        dlg = WinfspUpdateDialog(
            version, self, self._mgr.get_settings().theme or "dark",
            drives=lambda: (dict(self._compute_mounted()), bool(self._workers)),
            disconnect=self._controller.unmount, notice=notice)
        dlg.reconnect.connect(self._reconnect_after_winfsp_update)
        dlg.exec()
        if outdated_winfsp() != version:
            self._check_prerequisites()
            try:
                self._sf_winfsp_row.setVisible(False)
            except (AttributeError, RuntimeError):
                pass                             # the settings are not open

    def _reconnect_after_winfsp_update(self, conn_ids: list):
        """
        The drives disconnected for the setup. Their mount records were kept,
        so a host that does not come back now is still one of those "connect
        at start" brings back.
        """
        self._poll_mount_states()
        for conn_id in conn_ids:
            self._mount(conn_id)

    def _load_active_mounts(self):
        try:
            self._active_mounts = dict(self._mgr.get_active_mounts())
        except Exception as e:
            logger.warning(f"Konnte aktive Mounts nicht laden: {e}")
            self._active_mounts = {}

    def _save_active_mount(self, conn_id: str, mounted: bool, letter: str = ""):
        try:
            if mounted:
                from src.drive_utils import norm_letter
                letter = norm_letter(letter) or ""
                # A letter holds one mount: other records on it are stale
                # (that mount is gone) and would claim the drive for the wrong host.
                for other, other_letter in list(self._active_mounts.items()):
                    if other != conn_id and letter and norm_letter(other_letter) == letter:
                        self._mgr.remove_active_mount(other)
                        self._active_mounts.pop(other, None)
                self._mgr.add_active_mount(conn_id, letter)
                self._active_mounts[conn_id] = letter
            else:
                self._mgr.remove_active_mount(conn_id)
                self._active_mounts.pop(conn_id, None)
        except Exception as e:
            logger.warning(f"Konnte Mount-Status nicht speichern: {e}")

    def _auto_reconnect_mounts(self):
        if not self._mgr.get_settings().auto_reconnect_mounts:
            return
        if not self._active_mounts:
            return
        mounted = self._compute_mounted()
        for conn_id in list(self._active_mounts):
            if conn_id not in mounted and self._mgr.get_by_id(conn_id):
                QTimer.singleShot(1000, lambda cid=conn_id: self._mount(cid, interactive=False))

    def _on_mount_all(self):
        """Mount all connections (or filtered by selected group)."""
        selected_group = self._groups_combo.currentData()
        conns = self._mgr.get_connections()

        mounted_count = 0
        for conn in conns:
            # Filter by group if selected
            if selected_group and selected_group not in ("__all__", "__mounted__", "__unmounted__"):
                conn_groups = [g.strip() for g in (conn.groups or "").split(",") if g.strip()]
                if selected_group not in conn_groups:
                    continue

            card = self._cards.get(conn.id)
            if card and not card.is_mounted:
                self._on_mount(conn.id)
                mounted_count += 1

        if mounted_count > 0:
            self._set_status(tr("status.mount_all_started", count=mounted_count))
        else:
            self._set_status(tr("status.mount_all_none"))

    def _on_dismount_all(self):
        """Dismount all mounted connections (or filtered by selected group)."""
        selected_group = self._groups_combo.currentData()
        conns = self._mgr.get_connections()

        dismounted_count = 0
        for conn in conns:
            # Filter by group if selected
            if selected_group and selected_group not in ("__all__", "__mounted__", "__unmounted__"):
                conn_groups = [g.strip() for g in (conn.groups or "").split(",") if g.strip()]
                if selected_group not in conn_groups:
                    continue

            card = self._cards.get(conn.id)
            if card and card.is_mounted:
                self._on_unmount(conn.id)
                dismounted_count += 1

        if dismounted_count > 0:
            self._set_status(tr("status.dismount_all_started", count=dismounted_count))
        else:
            self._set_status(tr("status.dismount_all_none"))

    def _on_group_filter_changed(self, index: int):
        """Handle group filter selection change."""
        self._apply_list_filters()

    def _apply_list_filters(self):
        """Show the connections that pass both the group filter and the
        text filter (name, host or user, see connection_filter)."""
        from src.connection_filter import matches
        selected = self._groups_combo.currentData()
        query = self._filter_input.text()
        in_group = shown = 0
        for conn_id, container in self._containers.items():
            card = self._cards.get(conn_id)
            conn = getattr(container, "_conn", None) or self._mgr.get_by_id(conn_id)
            if selected == "__all__":
                ok = True
            elif selected == "__mounted__":
                ok = bool(card and card.is_mounted)
            elif selected == "__unmounted__":
                ok = bool(card and not card.is_mounted)
            elif conn:
                conn_groups = [g.strip() for g in (conn.groups or "").split(",") if g.strip()]
                ok = selected in conn_groups
            else:
                ok = False
            in_group += ok
            ok = ok and conn is not None and matches(conn, query)
            shown += ok
            container.setVisible(ok)
        self._update_filter_ui(shown, in_group)

    # ── text filter ───────────────────────────────────────────────────────────

    def _build_filter_bar(self) -> QWidget:
        """The filter field below the header. It filters the list with every
        character typed, and what is typed stays, across restarts too, until
        it is changed or cleared by hand."""
        bar = QWidget()
        bar.setObjectName("connectionsFilterBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(12, 10, 12, 0)
        h.setSpacing(10)
        self._filter_input = _FilterLineEdit()
        self._filter_input.setObjectName("connectionsFilterInput")
        self._filter_input.setPlaceholderText(tr("search.placeholder"))
        self._filter_input.setAccessibleName(tr("search.tooltip"))
        self._filter_icon_action = self._filter_input.addAction(
            QIcon(), QLineEdit.ActionPosition.LeadingPosition)
        self._filter_clear_action = self._filter_input.addAction(
            QIcon(), QLineEdit.ActionPosition.TrailingPosition)
        self._filter_clear_action.setToolTip(tr("search.clear"))
        self._filter_clear_action.triggered.connect(self._clear_filter)
        self._filter_input.setText(self._mgr.get_connection_filter())
        self._filter_input.textChanged.connect(self._on_filter_changed)
        self._filter_input.escape_pressed.connect(self._on_filter_escape)
        h.addWidget(self._filter_input, 1)
        self._filter_count = PlainLabel("")
        self._filter_count.setObjectName("connectionsFilterCount")
        h.addWidget(self._filter_count)
        self._filter_bar = bar
        if not self._filter_input.text():
            bar.hide()      # never show() here: the bar has no parent yet
        self._update_filter_ui()
        return bar

    def _toggle_search(self):
        """Magnifier: open the field; close it again only while it is empty,
        because a filter stays until it is cleared by hand."""
        if self._filter_bar.isHidden() or self._filter_input.text():
            self._open_search()
        else:
            self._filter_bar.hide()

    def _open_search(self):
        if self._main_stack.currentIndex() != 0:
            self._nav_home()
            if self._main_stack.currentIndex() != 0:   # the user stayed on a form
                return
        self._filter_bar.show()
        self._filter_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._filter_input.selectAll()

    def _on_filter_changed(self, text: str):
        self._mgr.save_connection_filter(text)
        self._apply_list_filters()

    def _on_filter_escape(self):
        """Esc closes an empty field; a filter stays, only the focus leaves."""
        if self._filter_input.text():
            self._filter_input.clearFocus()
        else:
            self._filter_bar.hide()

    def _clear_filter(self):
        self._filter_input.clear()
        self._filter_input.setFocus()

    def _update_filter_ui(self, shown: int | None = None, total: int | None = None):
        """Icons in the theme's colours (the accent while a filter is set),
        the clear button and the "3 of 8" count."""
        theme = self._mgr.get_settings().theme or "dark"
        text = self._filter_input.text()
        active = bool(text.strip())
        idle = "#4a5a6a" if is_light(theme) else dark_tone(theme, "#aab4c4")
        self._search_btn.setIcon(svg_icon("magnifier", current_accent() if active else idle, 16))
        if self._search_btn.property("active") != ("true" if active else "false"):
            self._search_btn.setProperty("active", "true" if active else "false")
            self._search_btn.style().unpolish(self._search_btn)
            self._search_btn.style().polish(self._search_btn)
        self._filter_icon_action.setIcon(svg_icon("magnifier", current_accent() if active else idle, 15))
        self._filter_clear_action.setIcon(svg_icon("x", idle, 14))
        self._filter_clear_action.setVisible(bool(text))
        if shown is not None:
            if not active:
                self._filter_count.setText("")
            elif shown:
                self._filter_count.setText(tr("search.count", shown=shown, total=total))
            else:
                self._filter_count.setText(tr("search.none"))

    def _groups_combo_width(self) -> int:
        """Wide enough for the longest fixed entry in the UI language
        ("Tous les groupes", "Todos los grupos"), never below 120 px."""
        font = QFont(self._groups_combo.font())
        font.setPixelSize(12)   # font-size of QComboBox#headerGroupsCombo in theme.py
        fm = QFontMetrics(font)
        widest = max(fm.horizontalAdvance(tr(key)) for key in
                     ("main.groups_all", "main.groups_mounted", "main.groups_unmounted"))
        # padding 10 + 10, drop-down 20, border 1 + 1, a little air
        return max(120, min(200, widest + 48))

    def _refresh_groups_combo(self):
        """Refresh the groups filter combo with available groups."""
        prev = self._groups_combo.currentData()
        self._groups_combo.blockSignals(True)
        self._groups_combo.clear()
        self._groups_combo.addItem(tr("main.groups_all"), "__all__")
        self._groups_combo.addItem(tr("main.groups_mounted"), "__mounted__")
        self._groups_combo.addItem(tr("main.groups_unmounted"), "__unmounted__")

        # Collect all unique groups from connections
        all_groups = set()
        for conn in self._mgr.get_connections():
            if conn.groups:
                groups = [g.strip() for g in conn.groups.split(",") if g.strip()]
                all_groups.update(groups)

        for group in sorted(all_groups):
            self._groups_combo.addItem(group, group)

        # Restore previous selection if still present
        if prev:
            idx = self._groups_combo.findData(prev)
            if idx >= 0:
                self._groups_combo.setCurrentIndex(idx)
        self._groups_combo.blockSignals(False)

    def _shutdown_disconnect_all(self):
        """Schnelles Trennen beim Beenden: sshfs-Prozesse killen (sofort).
        Nur wenn das fehlschlägt, normalen Unmount als Fallback versuchen."""
        letters = []
        for conn_id in list(self._active_mounts):
            conn = self._mgr.get_by_id(conn_id)
            letter = self._effective_letter(conn) if conn else ""
            if letter:
                letters.append(letter)
        # Only the sshfs processes of this app's drives: a blanket kill by
        # process name also cut off drives of other programs and users.
        try:
            remaining = self._controller.kill_mount_processes(letters)
        except Exception as e:
            logger.warning(f"Schnelles Trennen fehlgeschlagen: {e}")
            remaining = letters
        # Fallback: normaler Unmount (net-use-Mounts, nicht gefundene Prozesse).
        for letter in remaining:
            try:
                self._controller.unmount(letter)
            except Exception as e:
                logger.warning(f"Unmount {letter} fehlgeschlagen: {e}")

    def _debug_widget_under_mouse(self):
        """
        Debug the widget currently under the mouse cursor (F2, debug mode only).

        F2 is the rename key users know from the file browser: outside debug
        mode it must not put the text of the field under the mouse into the
        status bar and the log.
        """
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtGui import QCursor

        if not self._mgr.get_settings().debug_mode:
            return
        # Get widget under mouse cursor using global cursor position
        cursor_pos = QCursor.pos()
        widget = QApplication.widgetAt(cursor_pos)
        
        if widget:
            self._log_widget_debug_info(widget)
        else:
            msg = "DEBUG: No widget under mouse cursor"
            print(msg)
            logger.debug(msg)
            if hasattr(self, '_debug_window') and self._debug_window and not sip.isdeleted(self._debug_window):
                self._debug_window.append_log(msg + "\n")

    def _log_widget_debug_info(self, widget):
        """Log detailed widget information to debug console, logger, and statusbar."""
        # Collect widget information. QLineEdit.text() is the plain text in
        # every echo mode: a password field shows "<hidden>" instead.
        text = getattr(widget, 'text', lambda: 'N/A')()
        if isinstance(widget, QLineEdit) and widget.echoMode() != QLineEdit.EchoMode.Normal:
            text = '<hidden>'
        widget_info = {
            'widget_type': type(widget).__name__,
            'object_name': widget.objectName(),
            'text': text,
            'tooltip': getattr(widget, 'toolTip', lambda: 'N/A')(),
            'accessible_name': getattr(widget, 'accessibleName', lambda: 'N/A')(),
            'parent': type(widget.parent()).__name__ if widget.parent() else None,
            'visible': widget.isVisible(),
            'enabled': widget.isEnabled(),
            'geometry': f"{widget.geometry().width()}x{widget.geometry().height()} at ({widget.geometry().x()}, {widget.geometry().y()})",
            'style_sheet': widget.styleSheet()[:100] + '...' if len(widget.styleSheet()) > 100 else widget.styleSheet()
        }
        
        # Format debug message
        debug_msg = "=== DEBUG: Widget Under Mouse ===\n"
        for key, value in widget_info.items():
            debug_msg += f"{key.upper()}: {value}\n"
        debug_msg += "================================\n"
        
        # Log to debug console
        print(debug_msg)
        
        # Log to file logger
        logger.debug(debug_msg)
        
        # Log to debug window if exists
        if hasattr(self, '_debug_window') and self._debug_window and not sip.isdeleted(self._debug_window):
            self._debug_window.append_log(debug_msg)
        
        # Log to statusbar
        status_msg = f"DEBUG: {widget_info['widget_type']} | {widget_info['object_name'] or 'No Name'} | {widget_info['text'][:30] if widget_info['text'] != 'N/A' else 'N/A'}"
        if hasattr(self, 'statusBar') and self.statusBar():
            self.statusBar().showMessage(status_msg, 5000)

    # ------------------------------------------------------------------
    # Integrated Terminal (xterm.js)
    # ------------------------------------------------------------------

    def _start_terminal_bridge(self):
        try:
            from src.terminal.bridge_server import TerminalBridgeServer
            self._bridge_server = TerminalBridgeServer()
            self._bridge_server.host_key_verify_callback = self._terminal_tofu_callback
            self._bridge_server.start()

            logger.debug("Terminal bridge server started on port %d", self._bridge_server.port)
        except Exception as e:
            logger.warning("Terminal bridge server could not start: %s", e)

    def _terminal_tofu_callback(self, host: str, port: int, fingerprint: str) -> bool:
        """
        Called from the TerminalConnectWorker thread when an unknown host key is
        encountered. The question has to run on the main thread: a
        QTimer.singleShot() fired from the worker never ran (the worker has no
        event loop), so every new host was rejected after 30 s with the generic
        "check host, credentials and network" error. The worker now waits for
        the answer, however long the user takes.
        """
        def ask() -> bool:
            from PyQt6.QtWidgets import QMessageBox
            body = tr("terminal.host_key_dialog.body").format(host=host, fingerprint=fingerprint)
            dlg = QMessageBox(self)
            dlg.setWindowTitle(tr("terminal.host_key_dialog.title"))
            dlg.setTextFormat(Qt.TextFormat.PlainText)
            dlg.setText(body)
            dlg.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            dlg.setDefaultButton(QMessageBox.StandardButton.No)
            return dlg.exec() == QMessageBox.StandardButton.Yes

        if self._terminal_invoker is None:
            return False
        return bool(self._terminal_invoker.call(ask, default=False))

    def _open_terminal_panel(self, conn_id: str, initial_input: str | None = None):
        """Switch the right panel to _PANEL_TERMINAL for conn_id, opening the first session."""
        if self._panel_mode in (_PANEL_EDIT, _PANEL_ADD):
            if not self._guard_leave_form():
                return

        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        if self._reject_ftp_action(conn, "ftp.ssh_unsupported"):
            return
        if conn_id in self._terminal_windows:   # its sessions are in a window
            self._open_terminal_window(conn_id, initial_input)
            return

        # If already showing terminal for same conn → just bring to front
        if self._panel_mode == _PANEL_TERMINAL and self._panel_conn_id == conn_id:
            return

        # Deactivate previous card highlight
        if self._panel_conn_id and self._panel_conn_id in self._cards:
            self._cards[self._panel_conn_id].set_info_active(False)

        self._panel_mode = _PANEL_TERMINAL
        self._panel_conn_id = conn_id

        self._set_right_panel_header("", conn.name.upper())
        self._rp_info_btn.setVisible(False)
        self._rp_edit_btn.setVisible(False)
        self._rp_terminal_btn.setVisible(False)
        self._rp_mount_btn.setVisible(False)
        self._rp_del_btn.setVisible(False)
        self._rp_save_top_btn.setVisible(False)
        self._rp_cancel_top_btn.setVisible(False)
        self._rp_close_btn.setVisible(True)
        self._rp_new_session_btn.setVisible(True)
        self._rp_btn_bar.setVisible(False)

        self._clear_right_panel_content()
        self._rp_scroll.setVisible(False)
        self._terminal_area.setVisible(True)

        # This conn's tabs, or the empty page until its first session is up.
        self._show_terminal_of(conn_id)
        if not self._terminal_conn_tabs.get(conn_id):
            started = self._create_terminal_session(conn_id, initial_input=initial_input)
            if not started and conn_id not in self._terminal_connecting:
                # Login question cancelled or no bridge: back to the details
                # instead of an empty terminal.
                self._open_info_panel(conn_id)
                return

        self._right_panel_widget.setVisible(True)
        self._ensure_panel_sized()

    def _show_terminal_of(self, conn_id: str) -> None:
        """
        Show the tabs of conn_id, or the empty page while it has none.

        All hosts share one stack. Up to 1.8.1 opening the terminal of a host
        without a session left the panel of the host before on screen, under
        the new host's name: what was typed for B ran on A.
        """
        self._rebuild_tab_bar(conn_id)
        active_key = self._terminal_active_tab.get(conn_id)
        if active_key in self._terminal_panels and active_key in self._terminal_conn_tabs.get(conn_id, []):
            self._switch_terminal_tab(conn_id, active_key)
        else:
            self._terminal_stack.setCurrentWidget(self._terminal_blank)

    def _create_terminal_session(self, conn_id: str, initial_input: str | None = None,
                                 target: str = "panel") -> bool:
        """
        Start a new SSH session for conn_id in the background and add its tab
        once connected. The actual SSH handshake (bridge_server.create_session_token)
        runs in a TerminalConnectWorker thread — paramiko's connect() only bounds the
        TCP/banner phase with its `timeout` argument, so a slow or unresponsive auth
        phase (default auth_timeout=30s) used to freeze the whole window when this
        ran directly on the Qt main thread.
        """
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return False

        if self._bridge_server is None:
            logger.error("Terminal bridge server not running")
            return False

        if conn_id in self._terminal_connecting:
            return False

        conn_auth = self._prepare_auth(conn)
        if conn_auth is None:
            return False

        idx = self._terminal_session_counter.get(conn_id, 0) + 1
        self._terminal_session_counter[conn_id] = idx
        session_key = f"{conn_id}#{idx}"

        self._terminal_targets[session_key] = target
        self._start_terminal_connect(session_key, conn_auth, initial_input)
        return True

    # ── terminal in a window of its own ───────────────────────────────────────

    def _open_terminal_window(self, conn_id: str, initial_input: str | None = None):
        """The window of conn_id to the front; its first session, or a new one
        that starts in a folder (initial_input, "Terminal here")."""
        conn = self._mgr.get_by_id(conn_id)
        if not conn or self._reject_ftp_action(conn, "ftp.ssh_unsupported"):
            return
        window = self._terminal_windows.get(conn_id)
        if window is not None:
            self._raise_window(window)
            if not initial_input:
                return
        self._create_terminal_session(conn_id, initial_input=initial_input, target="window")

    @staticmethod
    def _raise_window(window) -> None:
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    def _new_terminal_window(self, conn_id: str):
        from src.terminal.terminal_window import TerminalWindow
        conn = self._mgr.get_by_id(conn_id)
        name = conn.name if conn else conn_id
        window = TerminalWindow(conn_id, tr("terminal.window.title", name=name),
                                self._mgr.get_settings().theme or "dark")
        window.new_session_requested.connect(
            lambda cid: self._create_terminal_session(cid, target="window"))
        window.end_session_requested.connect(self._end_terminal_session)
        window.tab_requested.connect(self._switch_terminal_tab)
        window.close_requested.connect(self._on_terminal_window_close)
        window.snippets_requested.connect(self._show_snippets_menu)
        self._terminal_windows[conn_id] = window
        return window

    # ── command snippets ──────────────────────────────────────────────────────

    def _show_snippets_menu(self, conn_id: str, button) -> None:
        """The snippets for this host under *button*; a click types one into
        the active session."""
        from PyQt6.QtCore import QPoint
        from src.snippets import display_name, snippets_for
        menu = QMenu(button)
        shown = snippets_for(self._mgr.get_snippets(), conn_id)
        for snippet in shown:
            act = menu.addAction(display_name(snippet).replace("&", "&&"))
            act.setToolTip(snippet["command"])
            act.triggered.connect(lambda _checked=False, s=snippet: self._insert_snippet(conn_id, s))
        if not shown:
            empty = menu.addAction(tr("snippets.none"))
            empty.setEnabled(False)
        menu.setToolTipsVisible(True)
        menu.addSeparator()
        manage = menu.addAction(tr("snippets.manage"))
        manage.triggered.connect(lambda: self._manage_snippets(conn_id, button.window()))
        menu.exec(button.mapToGlobal(button.rect().topLeft()) - QPoint(0, menu.sizeHint().height()))

    def _insert_snippet(self, conn_id: str, snippet: dict) -> None:
        panel = self._terminal_panels.get(self._terminal_active_tab.get(conn_id))
        if panel is not None:
            panel.insert_text(snippet["command"], bool(snippet.get("enter")))

    def _manage_snippets(self, conn_id: str, parent=None) -> None:
        from src.ui.dialogs.snippets_dialog import SnippetsDialog
        conn = self._mgr.get_by_id(conn_id)
        dlg = SnippetsDialog(self._mgr.get_snippets(), conn_id, conn.name if conn else "",
                             parent or self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._mgr.save_snippets(dlg.result_snippets())

    def _on_terminal_window_close(self, conn_id: str):
        """The user closes a terminal window: it ends the sessions in it."""
        window = self._terminal_windows.get(conn_id)
        if window is None:
            return
        count = len(self._terminal_conn_tabs.get(conn_id, []))
        if count > 1 and not StyledMessageBox.question(
                window, tr("terminal.window.close_title"),
                tr("terminal.window.close_confirm", n=count),
                yes_text=tr("terminal.window.close_yes"), no_text=tr("dialog.cancel"),
                destructive=True):
            return
        self._teardown_all_terminal_sessions(conn_id)

    def _start_terminal_connect(self, session_key: str, conn_auth,
                                initial_input: str | None = None) -> None:
        conn_id = session_key.rsplit("#", 1)[0]
        self._terminal_connecting.add(conn_id)
        self._set_status(tr("terminal.connecting"))
        self._terminal_pending_conn[session_key] = conn_auth
        self._terminal_targets.setdefault(session_key, "panel")
        worker = TerminalConnectWorker(self._bridge_server, session_key, conn_auth, initial_input)
        worker.finished.connect(self._on_terminal_connected)
        self._terminal_connect_workers[session_key] = worker
        worker.start()

    def _on_terminal_connected(self, session_key: str, token: object):
        """TerminalConnectWorker finished: build the tab if the SSH session came up."""
        conn_id = session_key.rsplit("#", 1)[0]
        self._terminal_connecting.discard(conn_id)

        worker = self._terminal_connect_workers.pop(session_key, None)
        if worker:
            worker.deleteLater()
        conn_auth = self._terminal_pending_conn.pop(session_key, None)
        replaces = self._terminal_replaces.pop(session_key, None)
        target = self._terminal_targets.pop(session_key, "panel")

        if token is None:
            reason = self._bridge_server.take_connect_error(session_key) if self._bridge_server else ""
            self._err_popup(tr("terminal.connecting"), reason or tr("terminal.error_connect"))
            return

        theme = self._mgr.get_settings().theme or "dark"
        window = None
        if target == "window":
            window = self._terminal_windows.get(conn_id) or self._new_terminal_window(conn_id)
        from src.terminal.terminal_panel import TerminalPanel
        panel = TerminalPanel(self._bridge_server, session_key, conn_auth, theme, window or self,
                              font_size=getattr(self._mgr.get_settings(), "terminal_font_size", 13))
        panel.reconnect_requested.connect(lambda sk: self._on_terminal_reconnect(sk))
        panel.font_size_changed.connect(self._on_terminal_font_size)
        self._terminal_panels[session_key] = panel
        if window is not None:
            window.add_panel(panel)
        else:
            self._terminal_stack.addWidget(panel)
        panel.load_session(token)

        tabs = self._terminal_conn_tabs.setdefault(conn_id, [])
        if replaces in tabs:
            tabs[tabs.index(replaces)] = session_key
            self._teardown_session_key(replaces)
        else:
            tabs.append(session_key)
        self._terminal_active_tab[conn_id] = session_key

        if window is not None:
            # The window belongs to this host alone: the new session is its
            # active tab.
            self._rebuild_tab_bar(conn_id)
            self._switch_terminal_tab(conn_id, session_key)
        elif self._panel_mode == _PANEL_TERMINAL and self._panel_conn_id == conn_id:
            # Only on screen when this host is the one shown: a session that
            # comes up while another host is open must not take its place.
            self._show_terminal_of(conn_id)
        self._update_card_terminal_indicator(conn_id)
        if window is not None:
            self._raise_window(window)

    def _on_terminal_font_size(self, size: int):
        """Ctrl +/-/0 in one terminal: every terminal, and the stored setting."""
        from src.auth_manager import clamp_font_size
        size = clamp_font_size(size)
        settings = self._mgr.get_settings()
        if getattr(settings, "terminal_font_size", 13) != size:
            settings.terminal_font_size = size
            self._mgr.save_settings(settings)
        for panel in list(self._terminal_panels.values()):
            panel.set_font_size(size)
        # An open settings page shows the new size without counting as edited.
        stepper = getattr(self, "_sf_font_size", None)
        if self._panel_mode == _PANEL_SETTINGS and stepper is not None:
            try:
                clean = not self._settings_form_is_dirty()
                stepper.setValue(size)
                if clean:
                    self._settings_initial_snapshot = self._snapshot_settings_form()
            except RuntimeError:
                pass                             # the page was closed meanwhile

    def _rebuild_tab_bar(self, conn_id: str):
        """Rebuild the tab bar for the given conn_id."""
        window = self._terminal_windows.get(conn_id)
        if window is not None:
            window.set_tabs(self._terminal_conn_tabs.get(conn_id, []),
                            self._terminal_active_tab.get(conn_id))
            return
        layout = self._terminal_tab_bar_layout
        # Remove all tab buttons (keep the trailing stretch)
        while layout.count() > 1:
            item = layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        tabs = self._terminal_conn_tabs.get(conn_id, [])
        active_key = self._terminal_active_tab.get(conn_id)
        for n, sk in enumerate(tabs, start=1):
            label = tr("terminal.session_tab").format(n=n)
            btn = QPushButton(label)
            btn.setObjectName("terminalTabBtn")
            btn.setCheckable(True)
            btn.setChecked(sk == active_key)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setProperty("session_key", sk)
            btn.clicked.connect(lambda checked, _sk=sk: self._switch_terminal_tab(conn_id, _sk))
            layout.insertWidget(n - 1, btn)

        # Show tab bar only when there are multiple sessions
        self._terminal_tab_bar.setVisible(len(tabs) > 1)

    def _switch_terminal_tab(self, conn_id: str, session_key: str):
        """Activate the tab for session_key."""
        self._terminal_active_tab[conn_id] = session_key
        panel = self._terminal_panels.get(session_key)
        window = self._terminal_windows.get(conn_id)
        if window is not None:
            if panel:
                window.show_panel(panel)
            window.set_tabs(self._terminal_conn_tabs.get(conn_id, []), session_key)
            return
        if panel:
            self._terminal_stack.setCurrentWidget(panel)

        # Update checked state on all tab buttons
        layout = self._terminal_tab_bar_layout
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item:
                w = item.widget()
                if w and w.objectName() == "terminalTabBtn":
                    w.setChecked(w.property("session_key") == session_key)

    def _detach_terminal_area(self):
        """Hide the terminal area and restore the scroll area (session stays alive)."""
        self._terminal_area.setVisible(False)
        self._rp_scroll.setVisible(True)
        self._rp_new_session_btn.setVisible(False)

    def _teardown_session_key(self, session_key: str):
        """Destroy one terminal panel + SSH session."""
        panel = self._terminal_panels.pop(session_key, None)
        if panel is not None:
            panel.close_session()
            window = self._terminal_windows.get(session_key.rsplit("#", 1)[0])
            if window is None or not window.remove_panel(panel):
                self._terminal_stack.removeWidget(panel)
            panel.setParent(None)
            panel.deleteLater()
        elif self._bridge_server:
            self._bridge_server.close_session(session_key)

    def _teardown_all_terminal_sessions(self, conn_id: str):
        """Destroy all sessions for conn_id."""
        for sk in list(self._terminal_conn_tabs.get(conn_id, [])):
            self._teardown_session_key(sk)
        self._terminal_conn_tabs.pop(conn_id, None)
        self._terminal_active_tab.pop(conn_id, None)
        # _terminal_session_counter keeps counting: a session key is never
        # used twice, so nothing left of an old session can meet a new one.
        window = self._terminal_windows.pop(conn_id, None)
        if window is not None:
            window.force_close()
            window.deleteLater()
        self._update_card_terminal_indicator(conn_id)

    def _on_new_terminal_session(self):
        """Header button: open an additional SSH session for the current conn."""
        if self._panel_mode != _PANEL_TERMINAL or not self._panel_conn_id:
            return
        self._add_terminal_session(self._panel_conn_id)

    def _add_terminal_session(self, conn_id: str, initial_input: str | None = None) -> None:
        """Another session for conn_id."""
        self._create_terminal_session(conn_id, initial_input=initial_input)

    def _on_end_terminal_session(self):
        """'Session beenden' button: terminate active tab; if last → close terminal panel."""
        if self._panel_mode != _PANEL_TERMINAL or not self._panel_conn_id:
            return
        self._end_terminal_session(self._panel_conn_id)

    def _end_terminal_session(self, conn_id: str):
        """End the active session of conn_id (panel or window); the last one
        closes the panel or the window."""
        in_window = conn_id in self._terminal_windows
        active_key = self._terminal_active_tab.get(conn_id)
        if not active_key:
            return

        tabs = self._terminal_conn_tabs.get(conn_id, [])
        self._teardown_session_key(active_key)
        tabs = [sk for sk in tabs if sk != active_key]
        self._terminal_conn_tabs[conn_id] = tabs

        if not tabs:
            # No more sessions → close terminal panel (or the window)
            self._teardown_all_terminal_sessions(conn_id)
            if not in_window:
                self._close_right_panel_force()
        else:
            # Switch to last remaining tab
            self._terminal_active_tab[conn_id] = tabs[-1]
            self._rebuild_tab_bar(conn_id)
            self._switch_terminal_tab(conn_id, tabs[-1])
            self._update_card_terminal_indicator(conn_id)

    def _on_terminal_reconnect(self, session_key: str):
        """
        User pressed 'Reconnect' in the xterm.js overlay for session_key.

        The tab stays until the new session is connected and takes its place
        (_on_terminal_connected). Cancelling the password question or a server
        that does not answer leaves it with its Reconnect button.
        """
        conn_id = session_key.rsplit("#", 1)[0]
        if session_key not in self._terminal_conn_tabs.get(conn_id, []):
            return
        if conn_id in self._terminal_connecting or self._bridge_server is None:
            return
        conn = self._mgr.get_by_id(conn_id)
        if not conn:
            return
        conn_auth = self._prepare_auth(conn)
        if conn_auth is None or conn_id in self._terminal_connecting:
            return

        idx = self._terminal_session_counter.get(conn_id, 0) + 1
        self._terminal_session_counter[conn_id] = idx
        new_key = f"{conn_id}#{idx}"

        self._terminal_replaces[new_key] = session_key
        self._terminal_targets[new_key] = "window" if conn_id in self._terminal_windows else "panel"
        self._start_terminal_connect(new_key, conn_auth)

    def _update_card_terminal_indicator(self, conn_id: str):
        """Set SSH button accent color on card when active sessions exist for conn_id."""
        card = self._cards.get(conn_id)
        if card:
            has_sessions = bool(self._terminal_conn_tabs.get(conn_id))
            card.set_terminal_active(has_sessions)

