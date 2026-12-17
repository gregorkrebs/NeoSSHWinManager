"""
Defects found in the fifth review (up to 1.8.1), one section per area:

- the terminal of one host was shown, and typed into, under the name of another
- FTP listings without MLSD turned " backup" into "backup" and the link "a -> b" into "a"
- the terminal did not show that the session had ended until a key was pressed
- a file dropped onto the terminal replaced the page; OSC 8 links never opened
- a lockout for one name locked the login dialog for every account
- a deleted account passed its lockout on to a new account of the same name
- a second start brought any window with the app's name in its title to the front
- the CLI session always had 220 x 50 characters
- the named pipe could be taken over between two requests
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from tests.test_fourth_review import bridge  # noqa: E402,F401  (fixture)


def _main_window():
    from src.ui.main_window import MainWindow
    return MainWindow


# ── terminal of the right host ───────────────────────────────────────────────

class _Stack:
    def __init__(self):
        self.current = None

    def setCurrentWidget(self, widget):
        self.current = widget


class _Shown:
    """The part of MainWindow that decides which terminal is on screen."""

    def __init__(self):
        self._terminal_blank = "blank"
        self._terminal_stack = _Stack()
        self._terminal_conn_tabs = {"a": ["a#1"]}
        self._terminal_active_tab = {"a": "a#1"}
        self._terminal_panels = {"a#1": "panel of a"}
        self.tab_bars = []

    def _rebuild_tab_bar(self, conn_id):
        self.tab_bars.append(conn_id)

    def _switch_terminal_tab(self, conn_id, key):
        self._terminal_stack.setCurrentWidget(self._terminal_panels[key])


def test_a_host_without_session_shows_the_empty_page():
    window, shown = _main_window(), _Shown()
    window._show_terminal_of(shown, "a")
    assert shown._terminal_stack.current == "panel of a"
    window._show_terminal_of(shown, "b")                    # B has no session yet
    assert shown._terminal_stack.current == "blank"
    assert shown.tab_bars == ["a", "b"]                      # B's (empty) tab bar


def test_opening_the_terminal_of_another_host_never_shows_the_first_one():
    from src.ui import main_window as mw
    window = _main_window()
    stub = MagicMock()
    stub._panel_mode, stub._panel_conn_id = mw._PANEL_INFO, "b"
    stub._terminal_conn_tabs = {"a": ["a#1"]}
    stub._terminal_connecting = set()
    stub._reject_ftp_action.return_value = False
    stub._create_terminal_session.return_value = False      # login question cancelled
    window._open_terminal_panel(stub, "b")
    stub._show_terminal_of.assert_called_once_with("b")
    stub._open_info_panel.assert_called_once_with("b")      # back to B's details

    stub = MagicMock()
    stub._panel_mode, stub._panel_conn_id = mw._PANEL_INFO, "b"
    stub._terminal_conn_tabs, stub._terminal_connecting = {}, {"b"}
    stub._reject_ftp_action.return_value = False
    stub._create_terminal_session.side_effect = lambda *a, **k: False   # already connecting
    window._open_terminal_panel(stub, "b")
    stub._show_terminal_of.assert_called_once_with("b")
    stub._open_info_panel.assert_not_called()


def test_a_session_that_comes_up_for_another_host_stays_in_the_background(monkeypatch):
    import sys
    from src.ui import main_window as mw

    class Panel:
        def __init__(self, *args, **kwargs):
            self.reconnect_requested = SimpleNamespace(connect=lambda slot: None)
            self.font_size_changed = SimpleNamespace(connect=lambda slot: None)

        def load_session(self, token):
            pass
    monkeypatch.setitem(sys.modules, "src.terminal.terminal_panel",
                        SimpleNamespace(TerminalPanel=Panel))
    window = _main_window()
    stub = MagicMock()
    stub._terminal_connecting = {"a"}
    stub._terminal_connect_workers, stub._terminal_pending_conn = {}, {}
    stub._terminal_replaces, stub._terminal_panels = {}, {}
    stub._terminal_conn_tabs, stub._terminal_active_tab = {}, {}
    stub._terminal_targets, stub._terminal_windows = {}, {}          # side panel
    stub._panel_mode, stub._panel_conn_id = mw._PANEL_TERMINAL, "b"   # B is on screen
    window._on_terminal_connected(stub, "a#1", "token")
    stub._show_terminal_of.assert_not_called()
    assert stub._terminal_conn_tabs == {"a": ["a#1"]} and stub._terminal_active_tab == {"a": "a#1"}

    stub._panel_conn_id = "a"
    window._on_terminal_connected(stub, "a#2", "token")
    stub._show_terminal_of.assert_called_once_with("a")


# ── FTP listings without MLSD ────────────────────────────────────────────────

def test_ftp_list_keeps_leading_spaces_and_leaves_out_ambiguous_links():
    from tests.test_audit_fixes import _ListFtp, _client_with
    ftp = _ListFtp([
        "drwxr-xr-x 2 u g 4096 Dec 15 12:34  backup",           # the folder " backup"
        "drwxr-xr-x 2 u g 4096 Dec 15 12:34 backup",
        "lrwxrwxrwx 1 u g 1 Dec 15 12:34 a -> b -> c",          # link "a -> b" or "a"?
        "lrwxrwxrwx 1 u g 1 Dec 15 12:34 www -> public_html",
        "-rw-r--r-- 1 u g 10 Dec 15 12:34 a",
        "-rw-r--r-- 1 u g 10 Dec 15  2023 old.txt",            # year instead of time
        "-rw-r--r-- 1 u g 10 Dec  5  2023 older.txt",
    ], dirs={"/www"})
    entries = _client_with(ftp).list_directory("/www")
    paths = sorted(e.path for e in entries)
    assert paths == ["/www/ backup", "/www/a", "/www/backup", "/www/old.txt",
                     "/www/older.txt", "/www/www"]
    assert len(set(paths)) == len(paths)                         # no two rows for one path


def test_ftp_list_line_names():
    from src.ftp_client import _parse_list_line
    assert _parse_list_line("-rw-r--r-- 1 u g 10 Jan  1 09:00 notes .txt")[0] == "notes .txt"
    assert _parse_list_line("-rw-r--r-- 1 u g 10 Jan  1 09:00   two spaces")[0] == "  two spaces"
    assert _parse_list_line("lrwxrwxrwx 1 u g 1 Jan  1 09:00 a -> b -> c") is None
    assert _parse_list_line("-rw-r--r-- 1 u g 10 Jan  1 09:00 a -> b")[0] == "a -> b"  # a file


# ── end of a terminal session ────────────────────────────────────────────────

def test_the_page_learns_at_once_that_the_session_has_ended(bridge, monkeypatch):
    import time
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    from tests.test_fourth_review import _Shell
    server, conn = bridge
    monkeypatch.setattr(_Shell, "notice", b"logout\r\n")
    token = server.create_session_token("c#1", conn)
    got, closed = b"", None
    with connect(f"ws://127.0.0.1:{server.port}/ws/{token}") as ws:
        started = time.time()
        try:
            while True:                              # nothing is typed
                got += ws.recv(timeout=5)
        except ConnectionClosed as e:
            closed = e.rcvd.code if e.rcvd else None
        except TimeoutError:
            pass
        waited = time.time() - started
    assert got == b"logout\r\n"                      # the last output comes first
    assert closed == 1000 and waited < 4


# ── links and drops in the terminal page ─────────────────────────────────────

def test_terminal_links_only_reach_the_browser_as_http():
    from src.terminal.web_channel_bridge import shown_address, web_url
    assert web_url("https://example.com/a?b=c") is not None
    for bad in ("file:///C:/Windows/win.ini", "ms-msdt:/id x", "search-ms:query=x",
                "javascript:alert(1)", "https://", "\\\\host\\share", "http:/x"):
        assert web_url(bad) is None, bad
    # a look-alike host is shown as what it is, long addresses can wrap
    assert "xn--" in shown_address(web_url("https://p\u0430ypal.com/"))
    long_address = shown_address(web_url("https://example.com/" + "a" * 200))
    assert "\u200b" in long_address and long_address.replace("\u200b", "").endswith("a" * 200)


def test_osc8_links_ask_first_and_open_in_the_browser(monkeypatch):
    from PyQt6.QtGui import QDesktopServices
    from src.terminal.web_channel_bridge import TerminalWebBridge
    from src.ui.dialogs import styled_message_box
    opened, asked = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))

    def question(parent, title, text, **kw):
        asked.append(text)
        return answer
    monkeypatch.setattr(styled_message_box.StyledMessageBox, "question", staticmethod(question))
    bridge = TerminalWebBridge(SimpleNamespace(), "c#1")
    answer = False
    bridge.openLink("https://example.com/report")
    assert opened == [] and "https://example.com/report" in asked[0]
    answer = True
    bridge.openLink("https://example.com/report")
    bridge.openLink("file:///C:/Windows/win.ini")            # never asked, never opened
    assert opened == ["https://example.com/report"] and len(asked) == 2


def test_terminal_page_handles_drops_and_hyperlinks_itself():
    import pathlib
    page = (pathlib.Path(__file__).resolve().parent.parent / "assets" / "terminal" / "index.html"
            ).read_text(encoding="utf-8")
    assert "linkHandler" in page and "bridge.openLink(uri)" in page
    assert "allowNonHttpProtocols: false" in page
    assert "'dragover', 'drop'" in page and "preventDefault" in page
    source = (pathlib.Path(__file__).resolve().parent.parent / "src" / "terminal" / "terminal_panel.py"
              ).read_text(encoding="utf-8")
    assert "NavigateOnDropEnabled, False" in source and "self._page = TerminalPage(" in source


# ── login lockout ────────────────────────────────────────────────────────────

from tests.test_login_dialog import app, env  # noqa: E402,F401  (fixtures)


def _lock(name, seconds=30):
    import time
    import src.auth_manager as am
    am._login_attempts[name] = {"count": 5, "locked_until": time.time() + seconds}
    am._persist_login_attempt(name, am._login_attempts[name])


def test_a_lockout_for_one_name_lets_another_account_sign_in(app, env):
    from src.auth_manager import AuthManager, Session
    from src.ui.dialogs.login_dialog import LoginDialog
    AuthManager.register("alice", "password-1")
    AuthManager.register("bob", "password-2")
    _lock("bob")
    dlg = LoginDialog()
    dlg._login_user.setText("Bob")
    dlg._login_pw.setText("password-2")
    dlg._do_login()                                          # bob is locked
    assert dlg._lockout_remaining > 0 and not dlg._login_pw.isEnabled()
    assert dlg._login_user.isEnabled() and Session.current() is None

    dlg._login_user.setText("bob ")                          # still bob: stays locked
    assert dlg._lockout_remaining > 0 and not dlg._login_pw.isEnabled()

    dlg._login_user.setText("alice")
    assert dlg._lockout_remaining == 0 and dlg._login_pw.isEnabled()
    assert dlg._login_alert.isHidden()
    dlg._login_pw.setText("password-1")
    assert dlg._login_btn.isEnabled()
    dlg._do_login()
    assert Session.current() is not None and Session.current().username == "alice"


def test_a_new_account_does_not_inherit_the_lockout_of_a_deleted_one(env):
    import src.auth_manager as am
    from src.auth_manager import AuthManager, LoginLockedError, Session
    from src.database import get_connection
    am._ensure_login_attempts_table()                        # created at startup in the app
    admin = AuthManager.register("alice", "password-1")
    bob = AuthManager.register("bob", "password-2")
    _lock("bob")
    with pytest.raises(LoginLockedError):
        AuthManager.authenticate("bob", "password-2")
    Session.login(admin)
    AuthManager.delete_user(bob.id)
    assert "bob" not in am._login_attempts
    with get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0
    AuthManager.register("bob", "password-3")
    assert AuthManager.authenticate("bob", "password-3") is not None


def test_guesses_for_a_name_before_its_account_existed_do_not_lock_it(env):
    from src.auth_manager import AuthManager
    AuthManager.register("alice", "password-1")
    _lock("carol")                                           # guessed while carol did not exist
    AuthManager.register("carol", "password-4")
    assert AuthManager.authenticate("carol", "password-4") is not None


# ── second start ─────────────────────────────────────────────────────────────

def test_a_second_start_only_brings_the_apps_own_window_to_the_front(monkeypatch):
    import sys
    from src import single_instance
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\NeoSSHWinManager\NeoSSHWinManager.exe")
    assert single_instance.is_app_window("NEO SSH-Win Manager", "neosshwinmanager.exe")
    # the website open in a browser has the same title
    assert not single_instance.is_app_window("NEO SSH-Win Manager - Google Chrome", "chrome.exe")
    assert not single_instance.is_app_window("NEO SSH-Win Manager", "msedge.exe")
    assert not single_instance.is_app_window("Explorer", "neosshwinmanager.exe")


# ── CLI session size ─────────────────────────────────────────────────────────

def test_the_cli_session_follows_the_console_size(monkeypatch):
    import shutil
    from src import ssh_launcher
    monkeypatch.setattr(shutil, "get_terminal_size", lambda fallback: os.terminal_size((132, 43)))
    assert ssh_launcher._console_size() == (132, 43)

    resized, sizes, now = [], iter([(132, 43), (100, 30), (100, 30)]), [0.0]
    channel = SimpleNamespace(resize_pty=lambda width, height: resized.append((width, height)))
    watch = ssh_launcher._ConsoleSizeWatch(channel, (132, 43), read_size=lambda: next(sizes),
                                           clock=lambda: now[0])
    watch.poll()                                             # too soon: not read
    for t in (0.3, 0.6, 0.9):
        now[0] = t
        watch.poll()
    assert resized == [(100, 30)]                            # once, when it changed
    source = open(ssh_launcher.__file__, encoding="utf-8").read()
    assert "width=220" not in source


# ── named pipe ───────────────────────────────────────────────────────────────

def test_every_pipe_instance_must_be_the_first_and_clients_allow_no_impersonation():
    import inspect
    from src import ipc_security
    from src.ui.main_window import MainWindow
    listener = inspect.getsource(MainWindow)
    assert "SERVER_OPEN_MODE | ipc_security.FILE_FLAG_FIRST_PIPE_INSTANCE" in listener
    assert "first_instance" not in listener                  # no longer only the first one
    # A leaked instance of our own would refuse every later one: the handle is
    # closed in a finally around the whole request.
    import ast
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(MainWindow._ipc_listener)))
    guarded = [node for node in ast.walk(tree) if isinstance(node, ast.Try) and node.finalbody
               and "ConnectNamedPipe" in ast.unparse(node.body[0])
               and "CloseHandle(pipe)" in ast.unparse(node.finalbody)]
    assert len(guarded) == 1
    assert ast.unparse(guarded[0]).count("CloseHandle(pipe)") == 1  # closed once, not twice
    connect = inspect.getsource(ipc_security._connect)
    assert "_SECURITY_SQOS_PRESENT | _SECURITY_IDENTIFICATION" in connect
    assert ipc_security._SECURITY_SQOS_PRESENT == 0x00100000
    assert ipc_security._SECURITY_IDENTIFICATION == 0x00010000


# ── Windows programs by full path ────────────────────────────────────────────

def test_windows_programs_are_started_by_full_path(monkeypatch):
    import pathlib
    import re
    from src.utils import system_programs
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    assert system_programs.system_program("taskkill.exe") == r"C:\Windows\System32\taskkill.exe"
    assert system_programs.system_program("explorer.exe") == r"C:\Windows\explorer.exe"
    assert system_programs.current_session_id() is not None
    root = pathlib.Path(__file__).resolve().parent.parent / "src"
    bare = re.compile(r"""\[\s*["'](taskkill|net|explorer|label|powershell|cmd|tasklist)(\.exe)?["']\s*,""")
    hits = [f"{p.relative_to(root)}:{n}" for p in root.rglob("*.py")
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if bare.search(line)]
    assert hits == []


def test_restart_explorer_only_ends_the_explorer_of_this_session(monkeypatch):
    import subprocess
    from src import sshfs_controller
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(sshfs_controller.time, "sleep", lambda s: None)
    monkeypatch.setattr(sshfs_controller, "current_session_id", lambda: 7)
    assert sshfs_controller.SSHFSController.restart_explorer()
    kill, start = calls
    assert kill[0].lower().endswith(r"\system32\taskkill.exe")
    assert kill[-2:] == ["/FI", "SESSION eq 7"]
    assert start[0].lower().endswith(r"\explorer.exe")
    calls.clear()
    monkeypatch.setattr(sshfs_controller, "current_session_id", lambda: None)
    assert not sshfs_controller.SSHFSController.restart_explorer() and calls == []
