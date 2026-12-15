"""
Command lines of the external programs: ssh.exe through cmd.exe, sshfs.exe,
plink.exe, and the CLI's --exec output.

- cmd.exe got subprocess's own quoting, which it does not understand: a key
  path with a space split into several ssh arguments (and could add options),
  a known_hosts path with a space ("C:\\Users\\John Smith") broke every call.
- sshfs and the system info passed paths with spaces unquoted, so ssh split
  them: mounting failed for such Windows profiles.
- The system info refused every plink path ("\\" counted as dangerous).
- --exec read stdout to the end before stderr and hung on a lot of stderr.
"""

import os
import subprocess
import sys

import pytest

from src import ssh_launcher, sshfs_controller
from src.config import AppSettings, Connection
from src.ssh_launcher import _cmd_line, _is_safe_ssh_identifier, _read_exec_output
from src.ui.host_key_utils import openssh_config_path

HELPER = "import sys\nfor a in sys.argv[1:]: print(repr(a))\n"


def _argv_through_cmd(tmp_path, args):
    """What a program gets from the cmd.exe line built by _cmd_line (with /c)."""
    script = tmp_path / "show.py"
    script.write_text(HELPER)
    line = _cmd_line("title t SSH", [sys.executable, "-I", str(script)] + args)
    out = subprocess.run(line.replace(" /k ", " /c ", 1), capture_output=True, text=True)
    return [eval(x) for x in out.stdout.splitlines()]


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_cmd_line_passes_every_argument_unchanged(tmp_path):
    args = ["-o", "UserKnownHostsFile=" + openssh_config_path(r"C:\Users\John Smith\.ssh\known_hosts"),
            "-i", r"C:\My Keys\R&D id", "-p", "22", "user@host"]
    assert _argv_through_cmd(tmp_path, args) == args


@pytest.mark.parametrize("arg", [r"C:\a%PATH%b", 'x"y', "trailing\\", "a\nb"])
def test_cmd_line_refuses_what_cmd_would_read(arg):
    with pytest.raises(ValueError):
        _cmd_line("title t", ["ssh.exe", arg])


def test_key_path_must_be_a_plain_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_launcher, "_find_native_ssh", lambda: "ssh.exe")
    started = []
    monkeypatch.setattr(ssh_launcher.subprocess, "Popen", lambda *a, **k: started.append(a))
    conn = Connection(name="web", host="example.org", user="deploy", auth_method="key",
                      key_path=r"C:\k -oProxyCommand=x.exe -i y")
    ok, _msg = ssh_launcher._launch_native_ssh(conn, AppSettings())
    assert not ok and not started
    key = tmp_path / "my key"
    key.write_text("k")
    conn.key_path = str(key)
    ok, msg = ssh_launcher._launch_native_ssh(conn, AppSettings())
    assert ok, msg
    line = started[0][0]
    assert f'"-i" "{key}"' in line
    assert "UserKnownHostsFile=" in line


def test_ppk_only_connection_starts_putty_or_explains(tmp_path, monkeypatch):
    conn = Connection(name="web", host="example.org", user="deploy", auth_method="key",
                      putty_key_path=r"C:\keys\web.ppk")
    ok, msg = ssh_launcher.launch_ssh_terminal(conn, AppSettings())
    assert not ok and ".ppk" in msg
    called = []
    monkeypatch.setattr(ssh_launcher, "_launch_putty", lambda c, p, s: called.append(p) or (True, ""))
    settings = AppSettings(use_putty=True, putty_path=r"C:\PuTTY\putty.exe")
    assert ssh_launcher.launch_ssh_terminal(conn, settings) == (True, "")
    assert called


@pytest.mark.parametrize("value, ok", [
    ("fe80::1", True), ("deploy@2001:db8::5", True), ("::1", True),
    ("-oProxyCommand=x", False), ("a:b", False), ("host name", False),
])
def test_ipv6_addresses_are_accepted_as_hosts(value, ok):
    assert _is_safe_ssh_identifier(value) is ok


def test_openssh_config_path_quotes_spaces_and_uses_forward_slashes():
    assert openssh_config_path(r"C:\Users\me\.ssh\known_hosts") == "C:/Users/me/.ssh/known_hosts"
    assert openssh_config_path(r"C:\Users\John Smith\.ssh\id") == '"C:/Users/John Smith/.ssh/id"'


@pytest.mark.skipif(not os.path.exists(r"C:\Program Files\SSHFS-Win\bin\ssh.exe"),
                    reason="SSHFS-Win not installed")
@pytest.mark.parametrize("ssh", [r"C:\Program Files\SSHFS-Win\bin\ssh.exe",
                                 r"C:\Windows\System32\OpenSSH\ssh.exe"])
def test_both_ssh_versions_read_the_quoted_path(ssh):
    if not os.path.exists(ssh):
        pytest.skip(ssh)
    path = r"C:\Users\John Smith\O'Brien\.ssh\known_hosts"
    out = subprocess.run([ssh, "-G", "-o", "UserKnownHostsFile=" + openssh_config_path(path),
                          "host.invalid"], capture_output=True, text=True, timeout=30).stdout
    assert "userknownhostsfile C:/Users/John Smith/O'Brien/.ssh/known_hosts" in out


def test_sshfs_mounts_ipv6_hosts_with_brackets(monkeypatch, tmp_path):
    from tests.test_ssh_identities import _mount
    monkeypatch.setattr(sshfs_controller, "default_identity_files", lambda: [])
    original = Connection.__init__

    def ipv6(self, *a, **k):
        original(self, *a, **k)
        self.host = "2001:db8::5"
    monkeypatch.setattr(Connection, "__init__", ipv6)
    _result, cmd, _kwargs = _mount(monkeypatch, tmp_path, [], code=1)
    assert any(a.endswith("@[2001:db8::5]:/home/alice") for a in cmd)


def test_plink_path_with_backslashes_is_accepted(tmp_path):
    from src.ui.system_info_panel import _is_safe_file_path
    plink = tmp_path / "Program Files (x86)" / "PuTTY" / "plink.exe"
    plink.parent.mkdir(parents=True)
    plink.write_text("")
    assert _is_safe_file_path(str(plink))
    assert not _is_safe_file_path("-oProxyCommand=x")
    assert not _is_safe_file_path(str(tmp_path / "missing.exe"))


def test_system_info_never_puts_the_password_on_plinks_command_line(monkeypatch):
    from src.ui.system_info_panel import SSHSystemInfoThread
    conn = Connection(name="t", host="example.org", user="u", password="pw", auth_method="password")
    thread = SSHSystemInfoThread(conn, settings=AppSettings(use_putty=True, security_level=1))
    monkeypatch.setattr(thread, "_find_plink", lambda: r"C:\PuTTY\plink.exe")
    monkeypatch.setattr(thread, "_find_ssh", lambda: r"C:\Windows\System32\OpenSSH\ssh.exe")
    assert thread._find_ssh_client()[1] == "ssh"


class _Channel:
    """A channel whose server writes a lot to stderr before stdout ends."""

    def __init__(self, out: bytes, err: bytes):
        self._out, self._err = bytearray(out), bytearray(err)
        self.closed = False

    @property
    def eof_received(self):
        return not self._out and not self._err

    def recv_ready(self):
        return bool(self._out)

    def recv_stderr_ready(self):
        return bool(self._err)

    def recv(self, n):
        # stdout only moves on once stderr has been read (a full window)
        if len(self._err) > 2 * 1024 * 1024 // 2:
            return b""
        data, self._out[:n] = bytes(self._out[:n]), b""
        return data

    def recv_stderr(self, n):
        data, self._err[:n] = bytes(self._err[:n]), b""
        return data

    def exit_status_ready(self):
        return self.eof_received


def test_exec_reads_stdout_and_stderr_together():
    out, err = b"o" * 300_000, b"e" * 3_000_000
    got_out, got_err = bytearray(), bytearray()
    o, e = _read_exec_output(_Channel(out, err), got_out.extend, got_err.extend, timeout=5)
    assert (o, e) == (out, err)
    assert bytes(got_out) == out and bytes(got_err) == err
