"""Import from the OpenSSH configuration and from PuTTY (src/connection_import.py)."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from src.connection_import import (  # noqa: E402
    parse_putty_sessions, parse_ssh_config, read_putty_sessions,
)


@pytest.fixture
def ssh_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    d = tmp_path / ".ssh"
    d.mkdir()
    (d / "id_web").write_text("key")
    (d / "id_default").write_text("key")
    return d


def _by_name(sites):
    return {s.name: s for s in sites}


def test_hosts_with_defaults_of_host_star(ssh_dir):
    (ssh_dir / "config").write_text(f"""
# my servers
Host web web.example.org
    HostName 203.0.113.10
    User deploy
    Port 2222
    IdentityFile ~/.ssh/id_web

host db
  hostname=db.internal.example.org
  user = postgres

Host *.example.org
    User fallback

Host *
    IdentityFile ~/.ssh/id_default
    User someone
    ServerAliveInterval 30
""")
    sites = _by_name(parse_ssh_config(str(ssh_dir / "config")))
    assert list(sites) == ["web", "db"]                   # one entry per block, no wildcards
    web, db = sites["web"], sites["db"]
    assert (web.host, web.user, web.port, web.auth_method) == ("203.0.113.10", "deploy", 2222, "key")
    assert web.key_path == os.path.normpath(str(ssh_dir / "id_web"))
    assert (db.host, db.user, db.port) == ("db.internal.example.org", "postgres", 22)
    assert db.key_path == os.path.normpath(str(ssh_dir / "id_default"))   # from Host *


def test_first_value_wins_and_negation(ssh_dir):
    (ssh_dir / "config").write_text("""
Host *
    User early
Host alpha
    User late
Host !alpha *
    Port 2200
Host beta
""")
    sites = _by_name(parse_ssh_config(str(ssh_dir / "config")))
    assert sites["alpha"].user == "early" and sites["alpha"].port == 22
    assert sites["beta"].user == "early" and sites["beta"].port == 2200


def test_include_and_match_blocks(ssh_dir):
    (ssh_dir / "conf.d").mkdir()
    (ssh_dir / "conf.d" / "a.conf").write_text("Host included\n  HostName inc.example.org\n")
    (ssh_dir / "config").write_text("""
Include conf.d/*.conf
Match host x
    User from-match
Host plain
    HostName plain.example.org
""")
    sites = _by_name(parse_ssh_config(str(ssh_dir / "config")))
    assert sites["included"].host == "inc.example.org"
    assert sites["plain"].user == ""                      # Match lines are skipped


def test_notes_for_proxy_missing_key_and_bad_host(ssh_dir):
    (ssh_dir / "config").write_text("""
Host hop
    HostName hop.example.org
    ProxyJump bastion.example.org
    IdentityFile ~/.ssh/missing
Host nokey
    HostName nokey.example.org
Host bad
    HostName "evil,host"
""")
    sites = _by_name(parse_ssh_config(str(ssh_dir / "config")))
    keys = [k for k, _ in sites["hop"].notes]
    assert keys == ["import.note.proxy", "import.note.key_missing"]
    assert sites["hop"].auth_method == "ask" and sites["hop"].supported
    assert sites["nokey"].auth_method == "ask"
    assert not sites["bad"].supported


SESSIONS = [
    ("Default%20Settings", {"HostName": "", "Protocol": "ssh"}),
    ("Web%20Server", {"HostName": "web.example.org", "PortNumber": 2222, "UserName": "deploy",
                      "Protocol": "ssh"}),
    ("router", {"HostName": "admin@192.0.2.1", "Protocol": "ssh"}),
    ("old%20switch", {"HostName": "192.0.2.9", "PortNumber": 23, "Protocol": "telnet"}),
    ("with%20key", {"HostName": "k.example.org", "Protocol": "ssh",
                    "PublicKeyFile": r"C:\keys\k.ppk"}),
    ("unc%20key", {"HostName": "u.example.org", "Protocol": "ssh",
                   "PublicKeyFile": r"\\server\share\k.ppk"}),
]


def test_putty_sessions():
    sites = _by_name(parse_putty_sessions(SESSIONS))
    assert list(sites) == ["Web Server", "router", "old switch", "with key", "unc key"]
    web = sites["Web Server"]
    assert (web.host, web.port, web.user, web.auth_method) == ("web.example.org", 2222, "deploy", "ask")
    assert (sites["router"].host, sites["router"].user) == ("192.0.2.1", "admin")
    telnet = sites["old switch"]
    assert not telnet.supported and telnet.protocol_label == "Telnet"
    key = sites["with key"]
    assert (key.auth_method, key.putty_key_path) == ("key", r"C:\keys\k.ppk")
    assert sites["unc key"].auth_method == "ask" and not sites["unc key"].putty_key_path


def test_putty_reader_is_used():
    assert [s.name for s in read_putty_sessions(lambda: SESSIONS[:2])] == ["Web Server"]


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_dialogs_read_their_source(qapp, ssh_dir, monkeypatch):
    from src.i18n import set_language
    from src.ui.dialogs import filezilla_import_dialog as d
    set_language("en")
    (ssh_dir / "config").write_text("Host web\n  HostName web.example.org\n  User u\n")
    existing = [SimpleNamespace(host="web.example.org", port=22, user="u", protocol="sftp")]
    dlg = d.SshConfigImportDialog(existing)
    assert dlg.windowTitle() == "Import from the OpenSSH configuration"
    assert [s.name for s in dlg._sites] == ["web"] and dlg.selected() == []   # already there
    monkeypatch.setattr("src.connection_import._registry_sessions", lambda: SESSIONS)
    putty = d.PuttyImportDialog([])
    assert putty._choose_btn.isHidden()
    assert [s.name for s in putty.selected()] == ["Web Server", "router", "with key", "unc key"]
    monkeypatch.setattr("src.connection_import._registry_sessions", lambda: [])
    empty = d.PuttyImportDialog([])
    assert empty._lead.text() == "PuTTY has no saved sessions on this computer."
