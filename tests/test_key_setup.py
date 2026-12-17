"""
An SSH key made here and installed on the server (src/key_setup.py), against
the test server with key login: it accepts a key listed in the served
folder's .ssh/authorized_keys, like OpenSSH, and the password "pass".
"""

import os
import stat

import paramiko
import pytest

from src import key_setup
from src.config import Connection
from tests import sftp_test_server as sts


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A Windows user folder of its own: ~/.ssh with known_hosts and the keys."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def server(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()

    def keys_allowed(self, username, key):
        path = root / ".ssh" / "authorized_keys"
        if username != "user" or not path.exists():
            return paramiko.AUTH_FAILED
        lines = path.read_text().splitlines()
        return paramiko.AUTH_SUCCESSFUL if any(key.get_base64() in l for l in lines) \
            else paramiko.AUTH_FAILED

    monkeypatch.setattr(sts._Server, "check_auth_publickey", keys_allowed, raising=False)
    monkeypatch.setattr(sts._Server, "get_allowed_auths", lambda self, u: "password,publickey")
    with sts.SftpTestServer(str(root)) as srv:
        srv.root_path = root
        yield srv


def _conn(server, password="pass"):
    return Connection(name="Web Server", host="127.0.0.1", port=server.port, user="user",
                      password=password, auth_method="password")


def test_key_is_created_installed_and_works(home, server):
    asked = []
    path = key_setup.setup_key(_conn(server), lambda *a: asked.append(a) or True)
    assert path == str(home / ".ssh" / "neossh_web_server_ed25519")
    assert len(asked) == 1                                 # unknown host: asked once
    key = paramiko.Ed25519Key.from_private_key_file(path)  # OpenSSH format, no passphrase
    public = (home / ".ssh" / "neossh_web_server_ed25519.pub").read_text()
    assert public.startswith("ssh-ed25519 " + key.get_base64())
    authorized = (server.root_path / ".ssh" / "authorized_keys").read_text()
    assert authorized == public
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # The connection works with the key alone.
    from src.sftp_client import SftpClient
    client = SftpClient()
    client.connect(Connection(name="x", host="127.0.0.1", port=server.port, user="user",
                              auth_method="key", key_path=path))
    client.disconnect()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL")
def test_private_key_is_readable_by_this_account_only(home, server):
    import win32security
    path = key_setup.setup_key(_conn(server), lambda *a: True)
    sd = win32security.GetFileSecurity(path, win32security.DACL_SECURITY_INFORMATION)
    dacl = sd.GetSecurityDescriptorDacl()
    sids = {win32security.LookupAccountSid(None, dacl.GetAce(i)[2])[0]
            for i in range(dacl.GetAceCount())}
    import getpass
    assert sids <= {getpass.getuser(), "SYSTEM"}


def test_second_run_adds_no_duplicate_and_keeps_other_keys(home, server):
    ssh = server.root_path / ".ssh"
    ssh.mkdir()
    (ssh / "authorized_keys").write_text("ssh-rsa AAAAother laptop")      # no newline at the end
    first = key_setup.setup_key(_conn(server), lambda *a: True)
    second = key_setup.setup_key(_conn(server), lambda *a: True)
    assert second.endswith("_ed25519_2") and first != second
    lines = (ssh / "authorized_keys").read_text().splitlines()
    assert lines[0] == "ssh-rsa AAAAother laptop" and len(lines) == 3
    line = (home / ".ssh" / "neossh_web_server_ed25519.pub").read_text().strip()
    path, added, before = key_setup.install_public_key(_sftp(server), line, False)
    assert added is False and len((ssh / "authorized_keys").read_text().splitlines()) == 3


def _sftp(server):
    client = server.connect()
    return client.sftp


def test_wrong_password_changes_nothing(home, server):
    from src.sftp_client import AuthenticationFailed
    with pytest.raises(AuthenticationFailed):
        key_setup.setup_key(_conn(server, password="wrong"), lambda *a: True)
    assert not (home / ".ssh").exists() or not list((home / ".ssh").glob("neossh_*"))
    assert not (server.root_path / ".ssh").exists()


def test_refused_key_is_taken_out_again(home, server, monkeypatch):
    monkeypatch.setattr(sts._Server, "check_auth_publickey",
                        lambda self, u, k: paramiko.AUTH_FAILED, raising=False)
    ssh = server.root_path / ".ssh"
    ssh.mkdir()
    (ssh / "authorized_keys").write_text("ssh-rsa AAAAother laptop\n")
    with pytest.raises(key_setup.KeyLoginFailed) as e:
        key_setup.setup_key(_conn(server), lambda *a: True)
    assert e.value.windows is False
    assert (ssh / "authorized_keys").read_text() == "ssh-rsa AAAAother laptop\n"
    assert not list((home / ".ssh").glob("neossh_*"))


def test_key_names():
    assert key_setup.key_file_base("Web Server (alt)") == "neossh_web_server_alt_ed25519"
    assert key_setup.key_file_base("Büro") == "neossh_b_ro_ed25519"
    assert key_setup.key_file_base("???") == "neossh_host_ed25519"


def test_result_switches_the_connection(monkeypatch):
    from types import SimpleNamespace
    from src.ui import main_window as mw
    conn = SimpleNamespace(id="c", name="web", auth_method="password", key_path="")
    updated, shown = [], []
    window = SimpleNamespace(
        _mgr=SimpleNamespace(get_by_id=lambda cid: conn, update=updated.append),
        _refresh_list=lambda: None, _set_status=lambda t: None, _panel_mode=None,
        _err_popup=lambda title, text: shown.append(("error", text)))
    monkeypatch.setattr(mw.StyledMessageBox, "information",
                        lambda *a: shown.append(("info", a[2])))
    mw.MainWindow._on_key_setup_done(window, "c", r"C:\Users\u\.ssh\neossh_web_ed25519", None)
    assert (conn.auth_method, conn.key_path) == ("key", r"C:\Users\u\.ssh\neossh_web_ed25519")
    assert updated == [conn] and shown[0][0] == "info"
    conn.auth_method = "password"
    mw.MainWindow._on_key_setup_done(window, "c", None, key_setup.KeyLoginFailed(True))
    assert conn.auth_method == "password" and "administrators_authorized_keys" in shown[-1][1]
