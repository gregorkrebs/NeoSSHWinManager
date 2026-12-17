"""
Fixes from the second security review of 1.8.0: input checks for values that
reach command lines and URLs, and the bugs found alongside.
"""

import pytest

from src.config import Connection


# ── Host and user names ─────────────────────────────────────────────────────

@pytest.mark.parametrize("host", [
    "example.org", "srv-01.example.org", "10.0.0.1", "my_host", "münchen.de",
    "::1", "[::1]", "fe80::1%eth0", "2001:db8::5",
])
def test_valid_hosts(host):
    from src.ssh_args import is_valid_host
    assert is_valid_host(host)


@pytest.mark.parametrize("host", [
    "", "-oProxyCommand=calc", ".hidden", "ftp.example.com,\\\\203.0.113.7\\pub",
    "a b", "a@b", "a/b", "a\\b", 'a"b', "x:22", "[example.org]", "fe80::1%x\" & calc",
    "a" * 254,
])
def test_invalid_hosts(host):
    from src.ssh_args import is_valid_host
    assert not is_valid_host(host)


def test_sshfs_values_cygwin_would_reinterpret_are_refused():
    from src.ssh_args import is_safe_sshfs_value
    for ok in ("root", "DOMAIN\\user", "user@corp.local", "John Doe", "jürgen"):
        assert is_safe_sshfs_value(ok), ok
    for bad in ("@\\\\srv\\share\\x", "~x", "'-'oProxyCommand=x", "{-oX,a}", "a*", "a?",
                "-x", ""):
        assert not is_safe_sshfs_value(bad), bad


def test_ipv6_scope_cannot_smuggle_characters_past_the_ssh_check():
    from src.ssh_launcher import _is_safe_ssh_identifier
    assert _is_safe_ssh_identifier("fe80::1%eth0")
    assert not _is_safe_ssh_identifier('::1%x" & calc & "')
    assert not _is_safe_ssh_identifier('root@::1%x" & calc & "')


def test_sshfs_mount_refuses_a_user_cygwin_would_read_as_a_file(monkeypatch):
    from src import sshfs_controller
    monkeypatch.setattr(sshfs_controller, "_find_sshfs_exe", lambda: "sshfs.exe")
    monkeypatch.setattr(sshfs_controller, "_drive_letter_in_use", lambda letter: False)
    ctrl = sshfs_controller.SSHFSController.__new__(sshfs_controller.SSHFSController)
    for user, host in (("@\\\\203.0.113.7\\x", "example.org"), ("root", "a,\\\\b\\c")):
        conn = Connection(name="t", host=host, user=user, password="x")
        result = ctrl._mount_direct(conn)
        assert not result.success and "Ungültig" in result.message


def test_filezilla_site_with_a_hostile_host_is_not_imported():
    from src.filezilla_import import parse_site_manager
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<FileZilla3><Servers>
  <Server><Host>ftp.example.com,\\\\203.0.113.7\\pub</Host><Port>21</Port>
    <Protocol>6</Protocol><Type>0</Type><User>anonymous</User><Logontype>0</Logontype>
    <Name>Our server</Name></Server>
  <Server><Host>ftp.example.com</Host><Port>21</Port><Protocol>6</Protocol>
    <Type>0</Type><Logontype>0</Logontype><Name>Good</Name></Server>
</Servers></FileZilla3>"""
    bad, good = parse_site_manager(xml)
    assert not bad.supported
    assert ("import.fz.note.invalid_host", {"host": bad.host}) in bad.notes
    assert good.supported


def _method(name):
    """One MainWindow method, compiled without importing Qt."""
    import ast
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "src/ui/main_window.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    main = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow")
    method = next(n for n in main.body if isinstance(n, ast.FunctionDef) and n.name == name)
    method.decorator_list = []
    return compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])),
                   str(source), "exec")


def test_ftp_explorer_refuses_a_host_explorer_would_split():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from urllib.parse import quote
    from src.config import PROTOCOL_FTP
    from src.ssh_args import is_valid_host
    from src.utils.system_programs import system_program

    def run(host):
        popen = Mock()
        ns = {"subprocess": SimpleNamespace(Popen=popen), "tr": lambda k, **kw: k,
              "quote": quote, "PROTOCOL_FTP": PROTOCOL_FTP, "is_valid_host": is_valid_host,
              "system_program": system_program}
        exec(_method("_open_ftp_in_explorer"), ns)
        conn = SimpleNamespace(is_ftp=True, protocol=PROTOCOL_FTP, protocol_label="FTP",
                               user="u", host=host, port=21, remote_path="/pub", name="n")
        fake = SimpleNamespace(_mgr=SimpleNamespace(get_by_id=lambda _id: conn),
                               _err_popup=Mock(), _set_status=Mock())
        ns["_open_ftp_in_explorer"](fake, "id")
        return popen, fake

    popen, fake = run("ftp.example.com,\\\\203.0.113.7\\pub")
    popen.assert_not_called()
    fake._err_popup.assert_called_once()
    popen, _ = run("2001:db8::5")
    popen.assert_called_once_with([system_program("explorer.exe"), "ftp://u@[2001:db8::5]/pub"])


# ── F2 debug shortcut ────────────────────────────────────────────────────────

def test_f2_debug_never_shows_a_password_and_needs_debug_mode():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PyQt6 import sip
    from PyQt6.QtWidgets import QApplication, QLineEdit
    app = QApplication.instance() or QApplication([])  # noqa: F841
    logged = []
    logger = SimpleNamespace(debug=logged.append)
    ns = {"QLineEdit": QLineEdit, "logger": logger, "sip": sip}
    exec(_method("_log_widget_debug_info"), ns)
    exec(_method("_debug_widget_under_mouse"), ns)

    field = QLineEdit("s3cret-pass")
    field.setEchoMode(QLineEdit.EchoMode.Password)
    status = Mock()
    fake = SimpleNamespace(statusBar=lambda: status, _debug_window=None)
    ns["_log_widget_debug_info"](fake, field)
    shown = status.showMessage.call_args[0][0]
    assert "s3cret" not in shown and "s3cret" not in "".join(logged)
    assert "<hidden>" in "".join(logged)

    # Outside debug mode F2 does nothing at all.
    off = SimpleNamespace(_mgr=SimpleNamespace(get_settings=lambda: SimpleNamespace(debug_mode=False)),
                          _log_widget_debug_info=Mock())
    ns["_debug_widget_under_mouse"](off)
    off._log_widget_debug_info.assert_not_called()


# ── Start with Windows ───────────────────────────────────────────────────────

@pytest.fixture
def run_key(monkeypatch):
    """A throwaway key instead of the real HKCU Run key."""
    import sys
    import uuid
    import winreg
    from src import autostart
    sub = rf"Software\NeoSSHWinManager-tests\Run-{uuid.uuid4().hex}"
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, sub).Close()
    monkeypatch.setattr(autostart, "RUN_KEY", sub)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\NeoSSHWinManager\NeoSSHWinManager.exe")
    yield sub
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\NeoSSHWinManager-tests")
    except OSError:
        pass


def test_start_with_windows_writes_and_removes_the_installer_run_value(run_key):
    import winreg
    from src import autostart
    assert autostart.is_enabled() is False
    assert autostart.set_enabled(True)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as key:
        value, _ = winreg.QueryValueEx(key, "NeoSSHWinManager")     # the installer's name
    assert value == r'"C:\Program Files\NeoSSHWinManager\NeoSSHWinManager.exe"'
    assert autostart.is_enabled() is True
    assert autostart.set_enabled(False)
    assert autostart.is_enabled() is False
    assert autostart.set_enabled(False)                              # already gone: fine


def test_start_with_windows_is_left_alone_in_a_development_run(monkeypatch):
    import sys
    from src import autostart
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert autostart.is_enabled() is None
    assert autostart.set_enabled(True) is False


# ── Connection form ──────────────────────────────────────────────────────────

def test_template_names_can_be_saved():
    from types import SimpleNamespace
    from src.sshfs_controller import _is_safe_label
    ns = {}
    exec(_method("_next_unique_name"), ns)
    taken = [SimpleNamespace(name=n) for n in ("web", "Web 2")]
    fake = SimpleNamespace(_mgr=SimpleNamespace(get_all=lambda include_templates=False: taken))
    name = ns["_next_unique_name"](fake, "web")
    assert name == "web 3" and _is_safe_label(name)
    assert ns["_next_unique_name"](fake, "db") == "db"


def test_password_field_keeps_leading_and_trailing_spaces():
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    ns = {}
    exec(_method("_safe_lineedit_raw"), ns)
    fake = SimpleNamespace(_ef_pw=SimpleNamespace(text=lambda: " pa ss "))
    assert ns["_safe_lineedit_raw"](fake, "_ef_pw") == " pa ss "
    source = (Path(__file__).resolve().parents[1] / "src/ui/main_window.py").read_text(encoding="utf-8")
    assert '_safe_lineedit_text("_ef_pw")' not in source
    ast.parse(source)


# ── Logout and "Install now" ask about running transfers first ──────────────

def test_logout_cancelled_at_the_transfer_question_keeps_the_session():
    from types import SimpleNamespace
    from unittest.mock import Mock
    import types
    session = SimpleNamespace(logout=Mock())
    dialog_module = types.ModuleType("src.ui.dialogs.logout_dialog")
    dialog_module.LogoutConfirmDialog = SimpleNamespace(ask=lambda parent: "logout")
    import sys
    sys.modules["src.ui.dialogs.logout_dialog"] = dialog_module
    try:
        ns = {"Session": session}
        exec(_method("_on_logout"), ns)
        fake = SimpleNamespace(_confirm_quit_with_transfers=lambda: False, quit_app=Mock())
        ns["_on_logout"](fake)
        session.logout.assert_not_called()
        fake.quit_app.assert_not_called()
        fake._confirm_quit_with_transfers = lambda: True
        ns["_on_logout"](fake)
        session.logout.assert_called_once()
        fake.quit_app.assert_called_once_with(unmount=True, confirm=False)
    finally:
        del sys.modules["src.ui.dialogs.logout_dialog"]


def test_install_now_does_not_start_setup_when_the_user_keeps_transfers(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from unittest.mock import Mock
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import QApplication, QWidget
    from src.ui.dialogs import update_dialog
    app = QApplication.instance() or QApplication([])  # noqa: F841

    class Dialog(QObject):
        install_now = pyqtSignal()
        schedule_changed = pyqtSignal(bool)
        browser_opened = pyqtSignal()
        rejected = pyqtSignal()
        start_background_download = pyqtSignal()

    class Main(QWidget):
        answer = False

        def _confirm_quit_with_transfers(self):
            return self.answer

        def quit_app(self, unmount=True, confirm=True):
            pass
    main = Main()
    launched = Mock(return_value=True)
    import src.telemetry
    import src.updater
    monkeypatch.setattr(src.updater, "launch_pending_installer", launched)
    monkeypatch.setattr(src.telemetry, "send_telemetry_async", Mock())
    updater = Mock()
    updater.pending_update.return_value = {"version": "9.9.9"}
    dlg = Dialog()
    dlg.version = "9.9.9"
    update_dialog._wire(dlg, updater)
    dlg.install_now.emit()
    launched.assert_not_called()
    main.answer = True
    dlg.install_now.emit()
    launched.assert_called_once()
    main.deleteLater()


# ── System information ───────────────────────────────────────────────────────

def test_system_info_uses_the_stored_key_or_password_for_ask_connections():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from src.ui.system_info_panel import AuthLevelError, SSHSystemInfoThread
    key = SSHSystemInfoThread(Connection(name="k", host="h", user="u", auth_method="ask",
                                         key_path=r"C:\keys\id_ed25519", password="pw"))
    key._validate_auth()
    assert key._conn.auth_method == "key"
    pw = SSHSystemInfoThread(Connection(name="p", host="h", user="u", auth_method="ask",
                                        password="pw"))
    pw._validate_auth()
    assert pw._conn.auth_method == "password"
    none = SSHSystemInfoThread(Connection(name="n", host="h", user="u", auth_method="ask"))
    with pytest.raises(AuthLevelError):
        none._validate_auth()
    original = Connection(name="o", host="h", user="u", auth_method="ask", password="pw")
    SSHSystemInfoThread(original)
    assert original.auth_method == "ask"                 # the stored connection is unchanged


def test_external_console_starts_off_the_ui_thread(monkeypatch):
    import os
    import threading
    import time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QApplication
    import src.ssh_launcher
    app = QApplication.instance() or QApplication([])
    seen = []

    def slow_launch(conn, settings):
        seen.append(threading.current_thread() is threading.main_thread())
        time.sleep(0.3)                          # like confirm_host_key() waiting
        return True, ""
    monkeypatch.setattr(src.ssh_launcher, "launch_ssh_terminal", slow_launch)
    ns = {"tr": lambda key, **kw: key}
    exec(_method("_launch_console"), ns)
    parent = QObject()
    fake = SimpleNamespace(_console_runner=None, _set_status=Mock(), _err_popup=Mock())
    # TaskRunner(self) needs a QObject parent: give the fake one through a property-less hook.
    import src.filebrowser.threads as threads
    real = threads.TaskRunner
    monkeypatch.setattr(threads, "TaskRunner", lambda _owner: real(parent))
    started = time.time()
    ns["_launch_console"](fake, SimpleNamespace(name="web"), SimpleNamespace(), "SSH")
    assert time.time() - started < 0.2            # returned at once
    deadline = time.time() + 5
    while not fake._set_status.called and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert seen == [False]
    fake._set_status.assert_called_once()
    fake._err_popup.assert_not_called()


# ── Desktop shortcut ─────────────────────────────────────────────────────────

def test_desktop_shortcut_with_an_apostrophe_on_a_moved_desktop(tmp_path, monkeypatch):
    import pythoncom
    from win32com.shell import shell, shellcon
    desktop = tmp_path / "O'Brien" / "OneDrive" / "Desktop"
    desktop.mkdir(parents=True)
    real = shell.SHGetKnownFolderPath
    monkeypatch.setattr(shell, "SHGetKnownFolderPath",
                        lambda fid, flags, token: str(desktop) if fid == shellcon.FOLDERID_Desktop
                        else real(fid, flags, token))
    from pathlib import Path
    ns = {"os": __import__("os"), "sys": __import__("sys"),
          "__file__": str(Path(__file__).resolve().parents[1] / "src" / "ui" / "main_window.py")}
    exec(_method("_create_desktop_shortcut"), ns)
    ok, where = ns["_create_desktop_shortcut"]()
    assert ok, where
    lnk = desktop / "NEO SSH-Win Manager.lnk"
    assert lnk.exists()
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                      pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(lnk))
    import sys
    assert link.GetPath(0)[0].lower() == sys.executable.lower()
