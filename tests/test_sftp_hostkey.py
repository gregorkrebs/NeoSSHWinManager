"""
Host-key verification of the SFTP client (file browser) against the local
paramiko test server: first contact, known key, changed key, other key type.
"""

import socket

import paramiko
import pytest

from src import sftp_client
from src.config import Connection
from src.sftp_client import HostKeyChanged, HostKeyRejected, HostKeyVerifier, SftpClient
from src.ui.host_key_utils import key_fingerprint, known_hosts_line
from tests.sftp_test_server import SftpTestServer


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sftp_client, "_session_keys", {})
    return tmp_path


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with SftpTestServer(str(root)) as srv:
        yield srv


def _conn(server):
    return Connection(name="t", host="127.0.0.1", user="user", password="pass", port=server.port)


def _known_hosts(home):
    return home / ".ssh" / "known_hosts"


def test_first_contact_asks_with_the_real_fingerprint_and_saves_it(home, server):
    asked = []
    client = SftpClient()
    client.connect(_conn(server), tofu_callback=lambda h, p, fp: asked.append(fp) or True)
    client.disconnect()
    assert asked == [key_fingerprint(server._key)]
    assert asked[0].startswith("2048 SHA256:") and asked[0].endswith("(RSA)")
    data = _known_hosts(home).read_bytes()
    assert data == (known_hosts_line(f"[127.0.0.1]:{server.port}", server._key) + "\n").encode()

    # Known now: no question, even without a callback.
    sftp_client._session_keys.clear()
    again = SftpClient()
    again.connect(_conn(server))
    again.disconnect()


def test_declined_key_is_rejected_and_not_saved(home, server):
    with pytest.raises(HostKeyRejected):
        SftpClient().connect(_conn(server), tofu_callback=lambda *_a: False)
    assert not _known_hosts(home).exists()


def test_changed_key_is_refused_without_asking(home, server):
    other = paramiko.RSAKey.generate(2048)
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(known_hosts_line(f"[127.0.0.1]:{server.port}", other) + "\n")
    asked = []
    with pytest.raises(HostKeyChanged) as info:
        SftpClient().connect(_conn(server), tofu_callback=lambda *a: asked.append(a) or True)
    assert not asked
    assert info.value.fingerprint == key_fingerprint(server._key)


def test_key_of_another_type_is_refused_for_a_known_host(home, server):
    """
    Someone in between who only offers a key type the user has not stored must
    not get the harmless first-contact question (OpenSSH refuses this too).
    """
    ecdsa = paramiko.ECDSAKey.generate()
    _known_hosts(home).parent.mkdir()
    # CRLF and no trailing newline, as older app versions wrote it.
    _known_hosts(home).write_bytes(
        (known_hosts_line(f"[127.0.0.1]:{server.port}", ecdsa)).encode() + b"\r")
    before = _known_hosts(home).read_bytes()
    asked = []
    with pytest.raises(HostKeyChanged) as info:
        SftpClient().connect(_conn(server), tofu_callback=lambda *a: asked.append(a) or True)
    assert not asked
    assert info.value.fingerprint == key_fingerprint(server._key)
    assert _known_hosts(home).read_bytes() == before


def test_known_key_next_to_one_of_another_type_connects_without_asking(home, server):
    ecdsa = paramiko.ECDSAKey.generate()
    name = f"[127.0.0.1]:{server.port}"
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(known_hosts_line(name, ecdsa) + "\n"
                                  + known_hosts_line(name, server._key) + "\n")
    client = SftpClient()
    client.connect(_conn(server))                       # no callback: must not ask
    client.disconnect()


def test_known_rsa_key_prefers_all_rsa_signature_algorithms(home):
    rsa = paramiko.RSAKey.generate(2048)
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(known_hosts_line("example.org", rsa) + "\n")
    verifier = HostKeyVerifier("Example.org", 22, str(_known_hosts(home)), None)
    assert set(verifier.known) == {"ssh-rsa"}           # host names match case-insensitively
    a, b = socket.socketpair()
    try:
        transport = verifier.transport_factory(a)
        order = transport.get_security_options().key_types
        # Every RSA algorithm paramiko offers comes first. Since paramiko 5
        # that is rsa-sha2-512 and rsa-sha2-256: SHA-1 "ssh-rsa" is gone.
        offered = [k for k in ("rsa-sha2-512", "rsa-sha2-256", "ssh-rsa")
                   if k in paramiko.Transport._preferred_keys]
        assert {"rsa-sha2-512", "rsa-sha2-256"} <= set(offered)
        assert set(order[:len(offered)]) == set(offered)
        transport.close()
    finally:
        a.close()
        b.close()


def test_session_cache_allows_reconnect_when_known_hosts_is_not_writable(home, server, monkeypatch):
    def fail(*_a, **_k):
        raise OSError("read-only")
    monkeypatch.setattr(sftp_client, "append_known_hosts", fail)
    client = SftpClient()
    client.connect(_conn(server), tofu_callback=lambda *_a: True)
    client.disconnect()
    again = SftpClient()
    again.connect(_conn(server))                        # no callback: must not ask again
    again.disconnect()


def test_marker_lines_do_not_hide_the_stored_keys(home, server):
    # paramiko.HostKeys() gives up on the whole file at "@cert-authority" or
    # "@revoked": every host then looked unknown, and a server presenting
    # another key got the first-contact question instead of a refusal.
    ca = paramiko.ECDSAKey.generate()
    other = paramiko.ECDSAKey.generate()
    name = f"[127.0.0.1]:{server.port}"
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(
        "@cert-authority *.corp.example " + known_hosts_line("x", ca).split(" ", 1)[1] + "\n"
        + "this line is not a key\n"
        + known_hosts_line(name, other) + "\n")
    with pytest.raises(HostKeyChanged):
        SftpClient().connect(_conn(server), tofu_callback=lambda *_a: True)
    _known_hosts(home).write_text(
        "@cert-authority *.corp.example " + known_hosts_line("x", ca).split(" ", 1)[1] + "\n"
        + known_hosts_line(name, server._key) + "\n")
    client = SftpClient()
    client.connect(_conn(server))                       # known: no question
    client.disconnect()


def test_revoked_key_is_refused_even_when_listed_for_the_host(home, server):
    from src.sftp_client import HostKeyRevoked
    name = f"[127.0.0.1]:{server.port}"
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(
        "@revoked * " + known_hosts_line("x", server._key).split(" ", 1)[1] + "\n"
        + known_hosts_line(name, server._key) + "\n")
    with pytest.raises(HostKeyRevoked):
        SftpClient().connect(_conn(server), tofu_callback=lambda *_a: True)


def test_cli_checks_host_keys_like_the_file_browser(home, server, capfd):
    # The CLI used paramiko's own check (load_host_keys + RejectPolicy), which
    # read nothing after a marker line and preferred only the first stored key
    # type. It now uses HostKeyVerifier: unknown hosts are refused without a
    # question, a known key connects even behind a marker line.
    from src import ssh_launcher
    data = {"host": "127.0.0.1", "port": server.port, "user": "user",
            "auth_method": "password", "password": "pass"}
    assert ssh_launcher.launch_ssh_in_current_terminal(data, exec_command="true") == 1
    assert "SSH-Verbindung fehlgeschlagen" in capfd.readouterr().err
    assert not _known_hosts(home).exists()                  # nothing saved

    ca = paramiko.ECDSAKey.generate()
    _known_hosts(home).parent.mkdir()
    _known_hosts(home).write_text(
        "@cert-authority *.corp " + known_hosts_line("x", ca).split(" ", 1)[1] + "\n"
        + known_hosts_line(f"[127.0.0.1]:{server.port}", server._key) + "\n")
    ssh_launcher.launch_ssh_in_current_terminal(data, exec_command="true")
    err = capfd.readouterr().err
    assert "SSH-Verbindung fehlgeschlagen" not in err      # connected; the test
    assert "Fehler beim Ausf" in err                        # server has no exec
