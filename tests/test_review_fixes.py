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

    def run(host):
        popen = Mock()
        ns = {"subprocess": SimpleNamespace(Popen=popen), "tr": lambda k, **kw: k,
              "quote": quote, "PROTOCOL_FTP": PROTOCOL_FTP, "is_valid_host": is_valid_host}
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
    popen.assert_called_once_with(["explorer.exe", "ftp://u@[2001:db8::5]/pub"])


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
