"""
Smaller fixes from the security review of 1.8.0, each with the case that
failed before.
"""

import base64
import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ── PuTTY keys (.ppk) for paramiko ───────────────────────────────────────────

def _s(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b


def _mp(i: int) -> bytes:
    return _s(i.to_bytes((i.bit_length() + 8) // 8, "big") if i else b"")


def _ppk(path, algorithm, public, private, version=3, encryption="none"):
    def lines(blob):
        text = base64.b64encode(blob).decode()
        return [text[i:i + 64] for i in range(0, len(text), 64)]
    out = [f"PuTTY-User-Key-File-{version}: {algorithm}", f"Encryption: {encryption}",
           "Comment: test key"]
    for name, blob in (("Public", public), ("Private", private)):
        out += [f"{name}-Lines: {len(lines(blob))}"] + lines(blob)
    path.write_text("\n".join(out + ["Private-MAC: 00", ""]), newline="\r\n")
    return str(path)


def _keys():
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
    r = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_numbers()
    yield ("ssh-rsa", _s(b"ssh-rsa") + _mp(r.public_numbers.e) + _mp(r.public_numbers.n),
           _mp(r.d) + _mp(r.p) + _mp(r.q) + _mp(r.iqmp))
    e = ed25519.Ed25519PrivateKey.generate()
    seed = e.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())
    pub = e.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
    # PuTTY writes the secret as a number without its high zero bytes
    yield "ssh-ed25519", _s(b"ssh-ed25519") + _s(pub), _s(seed.rstrip(b"\0"))
    c = ec.generate_private_key(ec.SECP256R1())
    q = c.public_key().public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
    yield ("ecdsa-sha2-nistp256", _s(b"ecdsa-sha2-nistp256") + _s(b"nistp256") + _s(q),
           _mp(c.private_numbers().private_value))


@pytest.mark.parametrize("version", [2, 3])
def test_ppk_keys_load_for_paramiko(tmp_path, version):
    from src.ppk import load_ppk
    for algorithm, public, private in _keys():
        key = load_ppk(_ppk(tmp_path / f"{algorithm}.ppk", algorithm, public, private, version))
        assert key.get_name() == algorithm
        assert key.asbytes() == public and key.can_sign()


def test_ppk_with_passphrase_gets_a_clear_message(tmp_path):
    from src.ppk import PpkEncrypted, load_ppk
    from src.sftp_client import SftpClientError, load_putty_key
    algorithm, public, private = next(_keys())
    path = _ppk(tmp_path / "k.ppk", algorithm, public, private, encryption="aes256-cbc")
    with pytest.raises(PpkEncrypted):
        load_ppk(path)
    with pytest.raises(SftpClientError) as info:
        load_putty_key(path)
    assert "PuTTYgen" in str(info.value)


# ── FileZilla import ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, expected", [
    ("Büro Köln", "Buero Koeln"), ("web (2)", "web 2"), ("R&D @home", "R and D at home"),
    ("客户服务器", "srv-01.example.com"), ("kunde.de/live", "kunde.de live"), ("", "srv-01.example.com"),
])
def test_imported_names_can_be_mounted(name, expected):
    from src.filezilla_import import import_name, unique_name
    from src.sshfs_controller import _is_safe_label
    cleaned = import_name(name, "srv-01.example.com")
    assert cleaned == expected and _is_safe_label(cleaned)
    assert _is_safe_label(unique_name(cleaned, {cleaned.lower()}))


SITE = """<?xml version="1.0"?><FileZilla3><Servers><Server>
<Host>h.example.com</Host><Port>22</Port><Protocol>1</Protocol><User>u</User>
<Logontype>5</Logontype><Keyfile>{key}</Keyfile><Name>n</Name></Server></Servers></FileZilla3>"""


@pytest.mark.parametrize("key", [r"\\attacker.example\share\id", "//attacker.example/share/id",
                                 r"C:\keys\id -oProxyCommand=x%TEMP%", "id_rsa"])
def test_import_refuses_key_files_that_are_not_local(key):
    from src.filezilla_import import parse_site_manager
    site = parse_site_manager(SITE.format(key=key).encode())[0]
    assert site.key_path == "" and site.putty_key_path == ""
    assert site.auth_method == "ask"
    assert site.notes[0][0] == "import.fz.note.key_not_local"


def test_import_takes_a_local_key():
    from src.filezilla_import import parse_site_manager
    site = parse_site_manager(SITE.format(key=r"C:\Users\me\.ssh\id_ed25519").encode())[0]
    assert site.key_path == r"C:\Users\me\.ssh\id_ed25519" and site.auth_method == "key"


# ── opening files from the server ────────────────────────────────────────────

@pytest.mark.parametrize("name, program, runs", [
    ("deploy.bat", "%1", True), ("x.bat. ", "%1", True), ("app.js", r"C:\Windows\System32\WScript.exe", True),
    ("app.js", r"C:\Program Files\Microsoft VS Code\Code.exe", False),
    ("tool.jar", r"C:\Java\bin\javaw.exe", True), ("notes.txt", "notepad.exe", False),
    ("README", "", False), (".bashrc", "", False),
    # Types outside the list count by the program Windows assigns (fifth review).
    ("report.pyc", r"C:\Windows\py.exe", True), ("report.pyo", r"C:\Windows\py.exe", True),
    ("report.pyo", "", True), ("tool.rb", r"C:\Ruby33\bin\ruby.exe", True),
    ("tool.pl", r"C:\Strawberry\perl\bin\perl.exe", True),
    ("macro.ahk", r"C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe", True),
    ("x.tcl", r"C:\Tcl\bin\wish86t.exe", True), ("x.foo", r"C:\Python312\python3.12.exe", True),
    ("tool.rb", r"C:\Windows\System32\OpenWith.exe", False),
    ("site.zip", r"C:\WINDOWS\Explorer.exe", False), ("photo.jpg", "", False),
    ("photo.jpg", r"C:\Windows\System32\rundll32.exe", False),
    ("notes.md", r"C:\Program Files\Microsoft VS Code\Code.exe", False),
])
def test_runs_on_open(name, program, runs):
    from src.filebrowser.model import runs_on_open
    assert runs_on_open(name, lambda ext: program) is runs


@pytest.mark.parametrize("path, ok", [
    (r"C:\Temp\notes.txt", True), (r"C:\Temp\notes&calc&.txt", False),
    (r"C:\Temp\a%PATH%.txt", False), (r"C:\Temp\a^b.txt", False), (r"C:\Temp\a!b.txt", False),
])
def test_batch_programs_get_no_name_cmd_would_read(path, ok):
    from src.filebrowser.model import is_batch_file, is_safe_batch_argument
    assert is_batch_file(r"C:\Tools\code.cmd") and is_batch_file("x.BAT") and not is_batch_file("x.exe")
    assert is_safe_batch_argument(path) is ok


# ── accounts ─────────────────────────────────────────────────────────────────

@pytest.fixture
def accounts(tmp_path, monkeypatch):
    """Fresh database and an in-memory Credential Manager (never the real one)."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    import src.auth_manager as am
    from src.database import init_db
    store: dict[str, str] = {}
    monkeypatch.setattr(am, "is_keyring_available", lambda: True)
    monkeypatch.setattr(am, "store_key_in_credential_manager",
                        lambda value, name: store.__setitem__(name, value) or True)
    monkeypatch.setattr(am, "retrieve_key_from_credential_manager", store.get)
    monkeypatch.setattr(am, "delete_key_from_credential_manager",
                        lambda name: store.pop(name, None) is not None)
    monkeypatch.setattr(am, "_login_attempts", {})
    init_db()
    yield store
    am.Session.logout()


def test_password_reset_leaves_no_empty_connections(accounts):
    from src.auth_manager import AuthManager, Session, UserConnectionManager
    from src.config import Connection
    AuthManager.register("admin", "Admin-pass-123", is_admin=True)
    AuthManager.register("bob", "Bob-pass-12345")
    bob = AuthManager.authenticate("bob", "Bob-pass-12345")
    UserConnectionManager(bob).add(Connection(name="web", host="web.example.org", user="deploy",
                                              auth_method="key", key_path=r"C:\k\id"))
    Session.login(AuthManager.authenticate("admin", "Admin-pass-123"))
    new_pw = AuthManager.admin_reset_password(bob.id)
    connections = UserConnectionManager(AuthManager.authenticate("bob", new_pw)).get_connections()
    assert connections == []                            # used to be one with an empty name and host


def test_single_user_lockout_from_guessing_does_not_block_the_automatic_login(accounts):
    from src.auth_manager import AuthManager, LoginLockedError
    assert AuthManager.sign_in_automatically() is not None      # first start: set up
    for _ in range(10):
        try:
            AuthManager.authenticate("default", "guess")
        except LoginLockedError:
            break
    assert AuthManager.authenticate_single_user() is not None


def test_missing_credential_is_recognised_and_start_over_keeps_the_old_file(accounts):
    from src.auth_manager import AuthManager
    from src.database import data_dir
    assert AuthManager.sign_in_automatically() is not None
    accounts.clear()                                             # e.g. Windows reinstalled
    assert AuthManager.sign_in_automatically() is None
    assert AuthManager.single_user_sign_in_failed()
    name = AuthManager.start_over()
    assert (data_dir() / name).exists()
    assert AuthManager.sign_in_automatically() is not None      # like the first start


def test_admin_password_reset_lifts_the_lockout(accounts):
    from src.auth_manager import AuthManager, LoginLockedError, Session
    AuthManager.register("admin", "Admin-pass-123", is_admin=True)
    bob = AuthManager.register("Bob", "Bob-pass-12345")
    locked = False
    for _ in range(30):
        try:
            AuthManager.authenticate("bob", "wrong")
        except LoginLockedError:
            locked = True
            break
    assert locked
    Session.login(AuthManager.authenticate("admin", "Admin-pass-123"))
    new_pw = AuthManager.admin_reset_password(bob.id)
    assert AuthManager.authenticate("bob", new_pw) is not None      # no "locked for 10 min"


def test_start_over_keeps_the_password_of_the_database_it_sets_aside(accounts):
    from src.auth_manager import AuthManager
    assert AuthManager.sign_in_automatically() is not None
    old = accounts[AuthManager._SINGLE_CREDENTIAL]
    name = AuthManager.start_over()
    assert accounts[f"{AuthManager._SINGLE_CREDENTIAL}.{name}"] == old
    assert AuthManager.sign_in_automatically() is not None          # a new database
    assert accounts[AuthManager._SINGLE_CREDENTIAL] != old
    assert accounts[f"{AuthManager._SINGLE_CREDENTIAL}.{name}"] == old  # still there


def test_setting_up_single_user_mode_never_drops_an_existing_entry(accounts):
    from src.auth_manager import AuthManager
    accounts[AuthManager._SINGLE_CREDENTIAL] = "password-of-another-database"
    assert AuthManager.initialize_single_user_mode() is not None
    kept = [k for k, v in accounts.items() if v == "password-of-another-database"]
    assert kept and kept[0].startswith(AuthManager._SINGLE_CREDENTIAL + ".before-")


# ── "Always run as administrator" ────────────────────────────────────────────

def test_admin_setting_reaches_the_file_main_reads(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from src.config import AppSettings, get_config_path, save_startup_flags
    get_config_path().write_text(json.dumps({"connections": [{"name": "old"}]}))
    save_startup_flags(AppSettings(require_admin=True))
    data = json.loads(get_config_path().read_text())
    assert data["settings"]["require_admin"] is True and data["connections"] == [{"name": "old"}]
    save_startup_flags(AppSettings(require_admin=False))
    assert json.loads(get_config_path().read_text())["settings"]["require_admin"] is False


# ── quitting ends only this app's mounts ─────────────────────────────────────

def test_quit_ends_only_the_processes_of_its_own_drives(monkeypatch):
    from src import sshfs_controller
    killed = []
    monkeypatch.setattr(sshfs_controller, "_find_sshfs_pid_for_drive",
                        lambda letter: {"X": 101}.get(letter))
    monkeypatch.setattr(sshfs_controller.subprocess, "run",
                        lambda cmd, **kw: killed.append(cmd))
    remaining = sshfs_controller.SSHFSController().kill_mount_processes(["X:", "Y:"])
    from src.utils.system_programs import system_program
    assert killed == [[system_program("taskkill.exe"), "/F", "/PID", "101"]]
    assert remaining == ["Y:"]


def test_sshfs_process_of_another_account_is_not_this_drive(monkeypatch):
    from src import sshfs_controller

    class Proc:
        def __init__(self, pid, user):
            self.info = {"pid": pid, "name": "sshfs.exe", "cmdline": ["sshfs.exe", "u@h:/", "X:"],
                         "username": user}
    monkeypatch.setattr(sshfs_controller.psutil, "process_iter",
                        lambda attrs: [Proc(1, "OTHER\\bob"), Proc(2, "ME\\alice")])
    monkeypatch.setattr(sshfs_controller.psutil, "Process",
                        lambda: type("P", (), {"username": lambda self: "ME\\alice"})())
    assert sshfs_controller._find_sshfs_pid_for_drive("X:") == 2


# ── permission repair ────────────────────────────────────────────────────────

def test_repair_refuses_folders_other_than_the_data_folder(tmp_path):
    from src.permission_repair import _is_own_data_path
    other = tmp_path / "Program Files" / "Service"
    other.mkdir(parents=True)
    data = tmp_path / "SSHWinManager"
    data.mkdir()
    assert not _is_own_data_path(other)
    assert _is_own_data_path(data)


@pytest.mark.skipif(os.name != "nt", reason="junctions")
def test_repair_does_not_enter_junctions(tmp_path, monkeypatch):
    import subprocess
    from src import permission_repair
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "service.exe").write_text("x")
    data = tmp_path / "SSHWinManager"
    data.mkdir()
    (data / "data.db").write_text("db")
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(data / "j"), str(outside)],
                      capture_output=True).returncode:
        pytest.skip("cannot create a junction here")
    touched = []
    monkeypatch.setattr(permission_repair, "_take_ownership_one",
                        lambda handle, path, sid: touched.append(path) or True)
    permission_repair.repair_owner([data])
    assert data / "data.db" in touched
    assert not any("outside" in str(p) or p.name in ("j", "service.exe") for p in touched)
    junction = tmp_path / "SSHWinManager2"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
    assert not permission_repair._is_own_data_path(junction)


# ── FTP ──────────────────────────────────────────────────────────────────────

def test_ftp_list_times_are_corrected_to_utc_with_mdtm():
    import calendar
    from datetime import datetime
    from src.ftp_client import FtpClient
    listed = datetime(2026, 12, 15, 19, 30)                    # server shows UTC+1
    utc = calendar.timegm(datetime(2026, 12, 15, 18, 30, 45).timetuple())

    class Ftp:
        def retrlines(self, cmd, callback):
            callback("-rw-r--r-- 1 u g 10 Dec 15 19:30 a.txt")

        def sendcmd(self, cmd):
            assert cmd == "MDTM /a.txt"
            return "213 20261215183045"
    entries = FtpClient()._list_line_based(Ftp(), "/")
    assert abs(entries[0].modified - utc) < 60
    assert abs(calendar.timegm(listed.timetuple()) - 3600 - entries[0].modified) < 60


def test_ftp_finds_files_the_listing_hides():
    from src.filebrowser.fs import FtpFS

    class Client:
        is_connected = True

        def mlst(self, path):
            raise RuntimeError("MLST unsupported")

        def list_directory(self, path):
            if path != "/www":
                raise RuntimeError("550 No such directory")
            return []                                           # vsftpd hides dotfiles

        def command(self, cmd):
            if cmd == "SIZE /www/.htaccess":
                return "213 42"
            if cmd == "MDTM /www/.htaccess":
                return "213 20261215120000"
            raise RuntimeError("550")
    ftp = FtpFS(Client(), factory=lambda: None)
    entry = ftp.stat("/www/.htaccess")
    assert entry is not None and entry.size == 42 and not entry.is_dir
    assert ftp.stat("/www/missing.txt") is None


def test_ftps_data_connections_resume_the_tls_session():
    from src import ftp_client
    wrapped = []

    class Context:
        def wrap_socket(self, sock, **kw):
            wrapped.append(kw)
            return sock
    ftp = ftp_client._FTP_TLS.__new__(ftp_client._FTP_TLS)
    ftp.context, ftp.host, ftp._prot_p = Context(), "ftp.example.com", True
    ftp.sock = type("S", (), {"session": "SESSION"})()
    import ftplib
    original = ftplib.FTP.ntransfercmd
    ftplib.FTP.ntransfercmd = lambda self, cmd, rest=None: ("conn", 0)
    try:
        ftp.ntransfercmd("RETR x")
    finally:
        ftplib.FTP.ntransfercmd = original
    assert wrapped == [{"server_hostname": "ftp.example.com", "session": "SESSION"}]


# ── terminal ─────────────────────────────────────────────────────────────────

def test_reconnect_button_reaches_python():
    from PyQt6.QtCore import QMetaObject, Qt
    from PyQt6.QtWidgets import QApplication
    from src.terminal.web_channel_bridge import TerminalWebBridge
    QApplication.instance() or QApplication([])
    bridge = TerminalWebBridge(None, "c#1")
    hits = []
    bridge.reconnect_requested.connect(lambda: hits.append(1))
    # what QWebChannel does when the page calls bridge.reconnect()
    QMetaObject.invokeMethod(bridge, "reconnect", Qt.ConnectionType.DirectConnection)
    assert hits == [1]
    html = open(os.path.join(os.path.dirname(__file__), "..", "assets", "terminal", "index.html"),
                encoding="utf-8").read()
    assert "bridge.reconnect()" in html and "resize(-1, -1)" not in html


# ── FTP: names, links, hidden files, unknown times ──────────────────────────

class _ListFtp:
    """ftplib stand-in: answers LIST/MLSD from fixed lines and tracks CWD."""

    def __init__(self, lines, *, list_a=True, mlsd=None, dirs=()):
        self.lines, self.list_a, self.mlsd_rows, self.dirs = lines, list_a, mlsd, set(dirs)
        self.sent, self.cwd_path = [], "/"

    def retrlines(self, cmd, callback):
        self.sent.append(cmd)
        if cmd == "LIST -a" and not self.list_a:
            import ftplib
            raise ftplib.error_perm("550 -a: No such file or directory")
        for line in self.lines:
            if cmd == "LIST" and line.split()[-1].startswith("."):
                continue                                   # plain LIST hides dotfiles
            callback(line)

    def mlsd(self, facts=None):
        if self.mlsd_rows is None:
            import ftplib
            raise ftplib.error_perm("500 MLSD not understood")
        return iter(self.mlsd_rows)

    def cwd(self, path):
        if path not in self.dirs:
            import ftplib
            raise ftplib.error_perm("550 not a directory")
        self.cwd_path = path

    def sendcmd(self, cmd):
        raise RuntimeError("no MDTM")


def _client_with(ftp):
    from src.ftp_client import FtpClient
    client = FtpClient()
    client._ftp, client._connected = ftp, True
    client._require_connected = lambda: ftp
    return client


def test_ftp_listing_drops_names_with_path_separators():
    ftp = _ListFtp([
        "drwxr-xr-x 2 u g 4096 Dec 15 12:00 ..\\..\\public_html",
        "-rw-r--r-- 1 u g 10 Dec 15 12:00 a\\b.txt",
        "-rw-r--r-- 1 u g 10 Dec 15 12:00 ok.txt",
    ], dirs={"/uploads"})
    names = [e.name for e in _client_with(ftp).list_directory("/uploads")]
    assert names == ["ok.txt"]
    ftp = _ListFtp([], mlsd=[("..\\x", {"type": "dir"}), ("y", {"type": "file"})],
                   dirs={"/uploads"})
    assert [e.name for e in _client_with(ftp).list_directory("/uploads")] == ["y"]


def test_ftp_listing_shows_hidden_files_and_falls_back_to_plain_list():
    lines = ["-rw-r--r-- 1 u g 10 Dec 15 12:00 .htaccess",
             "-rw-r--r-- 1 u g 10 Dec 15 12:00 index.php"]
    ftp = _ListFtp(lines, dirs={"/www"})
    assert {e.name for e in _client_with(ftp).list_directory("/www")} == {".htaccess", "index.php"}
    old = _ListFtp(lines, list_a=False, dirs={"/www"})
    client = _client_with(old)
    assert [e.name for e in client.list_directory("/www")] == ["index.php"]
    client.list_directory("/www")
    assert old.sent == ["LIST -a", "LIST", "LIST"]          # "-a" is not tried again


def test_ftp_links_to_folders_open_and_are_never_emptied():
    from src.filebrowser.fs import FtpFS
    ftp = _ListFtp([
        "lrwxrwxrwx 1 u g 11 Dec 15 12:00 www -> public_html",
        "lrwxrwxrwx 1 u g 8 Dec 15 12:00 cfg -> conf.ini",
        "drwxr-xr-x 2 u g 4096 Dec 15 12:00 public_html",
    ], dirs={"/", "/www", "/public_html"})
    entries = {e.name: e for e in _client_with(ftp).list_directory("/")}
    assert entries["www"].is_dir and entries["www"].is_link
    assert not entries["cfg"].is_dir and entries["cfg"].is_link
    assert not entries["public_html"].is_link

    removed = []

    class Client:
        is_connected = True

        def list_directory(self, path):
            return list(entries.values()) if path == "/" else []

        def mlst(self, path):
            return {"type": "dir"}                 # MLST follows the link

        def remove(self, path, is_dir=False):
            removed.append((path, is_dir))
    fs = FtpFS(Client(), factory=lambda: None)
    assert fs.lstat("/www").is_link
    fs.rmtree("/www")
    assert removed == [("/www", False)]            # the link, not the folder behind it


def test_two_way_sync_does_not_overwrite_when_a_time_is_unknown():
    from src.filebrowser.model import FileEntry, SyncSide, compare_trees, SYNC_BOTH
    def side(entry):
        s = SyncSide()
        s.files["a.txt"] = entry
        return s
    local = FileEntry("a.txt", "C:/a.txt", False, size=5, mtime=1_700_000_000)
    unknown = FileEntry("a.txt", "/a.txt", False, size=6, mtime=0.0)
    assert compare_trees(side(local), side(unknown), SYNC_BOTH) == []
    # LIST only shows the day for older files: within that day nobody wins.
    day = FileEntry("a.txt", "/a.txt", False, size=6, mtime=1_700_000_000 - 3600,
                    mtime_precision=86400.0)
    assert compare_trees(side(local), side(day), SYNC_BOTH) == []
