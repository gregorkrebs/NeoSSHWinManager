"""
Defects found in the third review of 1.8.0, one section per area:

- an FTP path lost the spaces at its end: deleting "photos " emptied "photos"
- fish reads \\' inside '...' as an escape: a file name could run commands
- the Mark of the Web went to a second, empty file for "x.docm."
- a folder uploaded as archive was writable for every account when root unpacks it
- sync took what lies below a link or junction for missing (mirror deleted it)
- packing "site.zip" into "site.zip" destroyed the file
- a transfer between a mounted drive and the same server folder emptied the file
- a large paste ended the terminal session
- the archive of "Download as archive" was readable for others and stayed behind
- the elevated permission repair could be led out of the data folder
- two mounts that start at the same moment got the same drive letter
"""

import asyncio
import copy
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.filebrowser import commands, transfers  # noqa: E402
from src.filebrowser.fs import FsError, LocalFS, SftpFS  # noqa: E402
from src.filebrowser.model import (  # noqa: E402
    ACT_DELETE_REMOTE, ACT_NONE, ACT_UPLOAD, KEEP_BOTH, OVERWRITE, SYNC_BOTH, SYNC_DOWNLOAD,
    SYNC_UPLOAD, FileEntry, SyncItem, SyncSide, compare_trees, mark_from_internet,
)
from src.filebrowser.settings import MemoryStore, SettingsManager  # noqa: E402
from src.filebrowser.transfers import (  # noqa: E402
    CANCELLED, DONE, FAILED, PAUSED, SKIPPED, TransferQueue,
)
from tests.sftp_test_server import SftpTestServer  # noqa: E402

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows")


def _shell(name: str) -> str:
    """A POSIX shell: Git for Windows brings sh, bash and dash."""
    if os.name != "nt":
        found = shutil.which(name)
    else:
        found = None
        folder = os.path.dirname(os.path.realpath(shutil.which("git") or ""))
        for _ in range(3):                           # git.exe is in cmd, bin or mingw64\\bin
            folder = os.path.dirname(folder)
            path = os.path.join(folder, "usr", "bin", name + ".exe")
            if os.path.exists(path):
                found = path
                break
    if not found:
        pytest.skip(f"no {name} here")
    return found


def _junction(link, target) -> None:
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                      capture_output=True).returncode:
        pytest.skip("cannot create a junction here")


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def remote_root(tmp_path):
    root = tmp_path / "remote"
    (root / "srv").mkdir(parents=True)
    return root


@pytest.fixture
def fs(remote_root):
    with SftpTestServer(str(remote_root)) as server:
        sftp_fs = SftpFS(server.connect(), reconnect=server.connect)
        yield sftp_fs
        sftp_fs.close()


@pytest.fixture
def shell_fs(fs, remote_root, monkeypatch):
    """fs whose run() executes the commands in a real shell, "/srv" being the test folder."""
    sh = _shell("sh")
    fs.commands = []

    def run(command, timeout=120.0, should_stop=None):
        fs.commands.append(command)
        # Cygwin paths: GNU tar reads "C:/x" as a host name.
        folder = (remote_root / "srv").as_posix()
        if os.name == "nt":
            folder = "/" + folder[0].lower() + folder[2:]
        path = os.path.dirname(sh) + os.pathsep + os.environ["PATH"]
        r = subprocess.run([sh, "-c", command.replace("/srv", folder)], capture_output=True,
                           text=True, env={**os.environ, "PATH": path})
        return r.returncode, r.stdout, r.stderr
    monkeypatch.setattr(fs, "run", run)
    return fs


def _queue(fs, resolver=None, **settings):
    q = TransferQueue(fs, SettingsManager(MemoryStore(settings)),
                      resolver or (lambda info: (KEEP_BOTH, False)))
    q.errors = []
    q.message.connect(q.errors.append)
    return q


def _wait(qapp, done, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if done():
            qapp.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _idle(queue):
    return lambda: queue.active_count() == 0


# ── FTP paths ────────────────────────────────────────────────────────────────

def test_ftp_paths_keep_their_spaces():
    from src.ftp_client import _normalize
    assert _normalize("/x/photos ") == "/x/photos "
    assert _normalize("/x/ a.txt") == "/x/ a.txt"
    assert _normalize("x//y/") == "/x/y"
    assert _normalize("") == "/"


def test_deleting_an_ftp_folder_with_a_trailing_space_spares_its_neighbour():
    from src.filebrowser.fs import FtpFS
    from src.ftp_client import FtpClient
    tree = {"/x": ["photos", "photos "], "/x/photos": ["keep.jpg"], "/x/photos ": ["old.jpg"]}
    sent = []

    class Ftp:
        def cwd(self, path):
            self.folder = path

        def mlsd(self, facts=()):
            for name in tree[self.folder]:
                kind = "dir" if f"{self.folder}/{name}" in tree else "file"
                yield name, {"type": kind, "size": "1"}

        def delete(self, path):
            sent.append(path)

        def rmd(self, path):
            sent.append(path)
    client = FtpClient()
    session = Ftp()
    client._require_connected = lambda: session
    ftp_fs = FtpFS(client, factory=lambda: client)
    entry = next(e for e in ftp_fs.listdir("/x") if e.name == "photos ")
    ftp_fs.rmtree(entry.path, _entry=entry)
    assert sent == ["/x/photos /old.jpg", "/x/photos "]


def test_the_path_bar_opens_a_folder_with_a_trailing_space_itself(qapp):
    from src.filebrowser.ui.pane import Breadcrumbs, CrumbButton
    bar = Breadcrumbs(local=False)
    bar.resize(800, 28)
    opened, typed = [], []
    bar.navigate.connect(opened.append)
    bar.typed.connect(typed.append)
    bar.set_path("/x/photos /2026")
    next(b for b in bar.findChildren(CrumbButton) if b.target == "/x/photos ").click()
    assert opened == ["/x/photos "]
    bar.set_path("/x/photos ")
    bar.start_edit()
    bar._commit()                                    # Enter without a change
    assert opened == ["/x/photos "] * 2 and not typed
    bar.start_edit()
    bar._edit.setText(" /x/other ")
    bar._commit()
    assert typed == ["/x/other"] and len(opened) == 2
    bar.deleteLater()


def test_sync_compares_the_open_folder_not_its_neighbour(qapp, tmp_path, monkeypatch):
    """On the server "photos" and "photos " exist; the second one is open."""
    from src.filebrowser.ui.dialogs import SyncDialog
    walked = []

    class Remote:
        def walk(self, top, links=None):
            walked.append(top)
            yield top, [], []
    dlg = SyncDialog(None, "dark", LocalFS(), Remote(), str(tmp_path), "/x/photos ", lambda p: p)
    for text in (None, " /x/other "):
        if text:
            dlg._remote.setText(text)
        dlg._compare()
        _wait(qapp, lambda: dlg._compare_btn.isEnabled())
    assert walked == ["/x/photos ", "/x/other"] and dlg.roots[1] == "/x/other"
    dlg.deleteLater()


# ── quoting ──────────────────────────────────────────────────────────────────

NAMES = ["plain.txt", "with space", "it's", "a\\b", "a\\'; touch PWNED #'", "\\", "'\\''", "\\\\'",
         "$(touch PWNED)", "`touch PWNED`", "a\nb", "*?[x]", "", "-rf", "~", "ümläut\\'"]


def _fish_words(text: str) -> list[str]:
    """
    The words fish makes of a command line, for the quoting sh_quote() uses
    (https://fishshell.com/docs/current/language.html#quotes): in '...' only
    \\' and \\\\ are escapes, in "..." \\", \\$, \\\\ and a line break.
    """
    words, word, i, quote = [], None, 0, ""
    while i < len(text):
        c = text[i]
        if quote:
            escapes = "'\\" if quote == "'" else "\"$\\\n"
            if c == "\\" and i + 1 < len(text) and text[i + 1] in escapes:
                word += text[i + 1]
                i += 1
            elif c == quote:
                quote = ""
            else:
                assert not (quote == '"' and c == "$"), "a variable in double quotes"
                word += c
        elif c in "'\"":
            quote, word = c, word or ""
        elif c in " \n;":
            if word is not None:
                words.append(word)
                word = None
            if c != " ":
                words.append(c)                      # ends the command
        else:
            assert re.match(r"[\w@%+=:,./-]", c), f"special character outside quotes: {c!r}"
            word = (word or "") + c
        i += 1
    assert not quote, "string not closed"
    return words + ([word] if word is not None else [])


@pytest.mark.parametrize("name", NAMES)
def test_quoted_names_are_one_word_in_fish(name):
    assert _fish_words("printf %s " + commands.sh_quote(name)) == ["printf", "%s", name]


@pytest.mark.parametrize("shell", ["bash", "dash", "sh"])
def test_quoted_names_reach_posix_shells_unchanged(shell, tmp_path):
    sh = _shell(shell)
    script = tmp_path / "args.sh"                    # a file: no Windows command line in between
    script.write_bytes(("printf '%s\\0' " + " ".join(map(commands.sh_quote, NAMES)) + "\n").encode())
    r = subprocess.run([sh, script.name], capture_output=True, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.decode().split("\0")[:-1] == NAMES
    assert not (tmp_path / "PWNED").exists()


# ── Mark of the Web ──────────────────────────────────────────────────────────

@windows_only
@pytest.mark.parametrize("name", ["macro.docm", "macro.docm.", "macro.docm ", "macro.docm. ."])
def test_mark_of_the_web_is_on_the_file_itself(tmp_path, name):
    path = os.path.join(str(tmp_path), name)
    with open(path, "wb") as f:                      # Windows makes it "macro.docm"
        f.write(b"x")
    mark_from_internet(path)
    assert os.listdir(tmp_path) == ["macro.docm"]
    with open(str(tmp_path / "macro.docm") + ":Zone.Identifier", encoding="ascii") as f:
        assert "ZoneId=3" in f.read()


# ── upload as archive ────────────────────────────────────────────────────────

def test_uploaded_archive_holds_no_world_writable_files(shell_fs, remote_root, tmp_path, qapp,
                                                        monkeypatch):
    folder = tmp_path / "site"
    (folder / "css").mkdir(parents=True)
    (folder / "css" / "a.css").write_text("css")
    modes = {}
    remove = shell_fs.remove

    def inspect(path):                               # the archive, before it is deleted
        with tarfile.open(os.path.join(remote_root, path.lstrip("/"))) as tar:
            modes.update({m.name: m.mode for m in tar.getmembers()})
        remove(path)
    monkeypatch.setattr(shell_fs, "remove", inspect)
    q = _queue(shell_fs)
    q.upload_folder_as_archive(str(folder), "/srv")
    _wait(qapp, _idle(q))
    assert [j.state for j in q.jobs.values()] == [DONE], [j.error for j in q.jobs.values()]
    assert (remote_root / "srv" / "site" / "css" / "a.css").read_text() == "css"
    assert set(modes) == {"site", "site/css", "site/css/a.css"}
    assert not any(mode & 0o002 for mode in modes.values()), modes
    # root's tar must not restore the stored modes, but use the umask
    assert "--no-same-permissions" in shell_fs.commands[0]
    assert os.listdir(remote_root / "srv") == ["site"] and not q.has_archives()


def test_tar_without_the_umask_option_still_unpacks(shell_fs, remote_root, tmp_path, qapp, monkeypatch):
    real = shell_fs.run
    seen = []

    def run(command, **kw):
        seen.append(command)
        if "--no-same-permissions" in command:
            return 1, "", "tar: unknown option -- -\nusage: tar ..."
        return real(command, **kw)
    monkeypatch.setattr(shell_fs, "run", run)
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "a.txt").write_text("a")
    q = _queue(shell_fs)
    q.upload_folder_as_archive(str(tmp_path / "site"), "/srv")
    _wait(qapp, _idle(q))
    assert len(seen) == 2
    assert (remote_root / "srv" / "site" / "a.txt").read_text() == "a"


# ── sync ─────────────────────────────────────────────────────────────────────

def _side(*names, links=()):
    return SyncSide(files={n: FileEntry(name=n.rsplit("/")[-1], path="/" + n, is_dir=False, size=1)
                           for n in names}, links=set(links))


@pytest.mark.parametrize("direction, mirror", [
    (SYNC_UPLOAD, True), (SYNC_DOWNLOAD, True), (SYNC_UPLOAD, False), (SYNC_DOWNLOAD, False),
    (SYNC_BOTH, False)])
@pytest.mark.parametrize("linked", ["local", "remote"])
def test_sync_leaves_files_below_a_link_alone(direction, mirror, linked):
    with_link = _side("a.txt", links=["Shared/data"])
    with_files = _side("a.txt", "shared/data/x.txt", "shared/data/sub/y.txt", "shared/datafile")
    local, remote = (with_link, with_files) if linked == "local" else (with_files, with_link)
    items = compare_trees(local, remote, direction, mirror)
    below = [i for i in items if i.rel.casefold().startswith("shared/data")
             and i.rel != "shared/datafile"]
    assert [(i.rel, i.action, i.reason, i.selected) for i in below] \
        == [("Shared/data", ACT_NONE, "link", False)]


def test_sync_without_links_still_mirrors():
    items = compare_trees(_side("a.txt"), _side("a.txt", "old/x.txt"), SYNC_UPLOAD, True)
    assert [(i.rel, i.action) for i in items] == [("old/x.txt", ACT_DELETE_REMOTE)]


@windows_only
@pytest.mark.parametrize("direction", [SYNC_UPLOAD, SYNC_DOWNLOAD])
def test_mirror_with_a_junction_changes_nothing_behind_it(fs, remote_root, tmp_path, qapp, direction):
    """The whole way through the dialog and the queue."""
    from src.filebrowser.ui.dialogs import SyncDialog
    local, outside = tmp_path / "project", tmp_path / "elsewhere"
    local.mkdir()
    outside.mkdir()
    (outside / "x.txt").write_text("outside")
    _junction(local / "data", outside)
    (remote_root / "srv" / "data").mkdir()
    (remote_root / "srv" / "data" / "x.txt").write_text("on the server")
    dlg = SyncDialog(None, "dark", LocalFS(), fs, str(local), "/srv", lambda p: p)
    dlg._direction.setCurrentIndex(dlg._direction.findData(direction))
    dlg._mirror.setChecked(True)
    dlg._compare()
    _wait(qapp, lambda: dlg._compare_btn.isEnabled())
    assert [(i.rel, i.action) for i in dlg.items] == [("data", ACT_NONE)]
    assert dlg._list.topLevelItemCount() == 1 and not dlg._run.isEnabled()
    q = _queue(fs)
    q.sync(dlg.items, *dlg.roots)
    _wait(qapp, _idle(q))
    dlg.deleteLater()
    assert not q.jobs
    assert (remote_root / "srv" / "data" / "x.txt").read_text() == "on the server"
    assert (outside / "x.txt").read_text() == "outside"


def test_sync_asks_before_overwriting_a_file_it_did_not_list(fs, remote_root, tmp_path, qapp):
    (tmp_path / "l").mkdir()
    (tmp_path / "l" / "new.txt").write_text("local")
    (remote_root / "srv" / "new.txt").write_text("appeared meanwhile")
    asked = []
    q = _queue(fs, lambda info: asked.append(info) or (transfers.SKIP, False))
    item = SyncItem("new.txt", ACT_UPLOAD, "only_local",
                    local=LocalFS().stat(str(tmp_path / "l" / "new.txt")))
    q.sync([item], str(tmp_path / "l"), "/srv")
    _wait(qapp, _idle(q))
    assert asked and (remote_root / "srv" / "new.txt").read_text() == "appeared meanwhile"


# ── packing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("names, fmt, expected", [
    (["site"], "zip", "site.zip"), (["site.zip"], "zip", "site_1.zip"),
    (["site.tar.gz"], "tar.gz", "site_1.tar.gz"), (["Site.ZIP"], "zip", "Site_1.zip"),
    (["a.txt", "archive.zip"], "zip", "archive_1.zip"), (["a", "b"], "tar.gz", "archive.tar.gz")])
def test_suggested_archive_name_is_not_a_selected_entry(names, fmt, expected):
    assert commands.default_archive_name(names, fmt) == expected


def test_packing_over_a_selected_entry_is_refused(qapp, monkeypatch):
    from src.filebrowser.ui.dialogs import PackDialog
    from src.ui.dialogs.styled_message_box import StyledMessageBox
    warnings = []
    monkeypatch.setattr(StyledMessageBox, "warning", lambda *a, **kw: warnings.append(a))
    dlg = PackDialog(None, "dark", ["site.zip", "b.txt"], "zip")
    dlg._name.setText("Site.zip")
    dlg.accept()
    assert warnings and dlg.result() == 0
    dlg._name.setText("other.zip")
    dlg.accept()
    assert dlg.result() == 1 and len(warnings) == 1
    dlg.deleteLater()


@pytest.mark.parametrize("answer", [False, True])
def test_packing_asks_before_replacing_a_file(answer, monkeypatch):
    from src.filebrowser.ui import view as view_mod
    ran, asked = [], []

    class Dialog:
        def __init__(self, *a):
            pass

        def exec(self):
            return view_mod.QDialog.DialogCode.Accepted

        def values(self):
            return "backup.zip", "zip"
    monkeypatch.setattr(view_mod, "PackDialog", Dialog)
    monkeypatch.setattr(view_mod.StyledMessageBox, "question",
                        lambda *a, **kw: asked.append(a[2]) or answer)
    pane = SimpleNamespace(current_dir="/srv", fs=SimpleNamespace(
        is_windows=False, stat=lambda p: FileEntry(name="backup.zip", path=p, is_dir=False)))
    view = SimpleNamespace(
        theme="dark",
        manager=SimpleNamespace(settings=SimpleNamespace(archive_format="zip")),
        _run=lambda fn, done, title: done(fn()),
        _exec=lambda cmd, *a, **kw: ran.append(cmd))
    view_mod.FileBrowserView.pack(view, pane, [FileEntry(name="b.txt", path="/srv/b.txt", is_dir=False)])
    assert len(asked) == 1 and "backup.zip" in asked[0]
    assert bool(ran) is answer


def test_zip_replaces_an_archive_instead_of_adding_to_it():
    cmd = commands.pack_command(False, "/srv", ["a"], "x.zip", "zip")
    assert cmd == "cd /srv && rm -f ./x.zip && zip -r -q ./x.zip ./a"


# ── the same file on both sides ──────────────────────────────────────────────

@pytest.mark.parametrize("decision", [OVERWRITE, transfers.RESUME])
def test_transfer_onto_itself_is_skipped(fs, remote_root, qapp, monkeypatch, decision):
    # The test server's folder stands for a drive mounted from that server.
    monkeypatch.setattr(transfers, "on_server_volume", lambda path: "remote" in path)
    path = remote_root / "srv" / "report.txt"
    path.write_text("content")
    q = _queue(fs, lambda info: (decision, False))
    q.upload([str(path)], "/srv")
    _wait(qapp, _idle(q))
    q.download([fs.stat("/srv/report.txt")], str(path.parent))
    _wait(qapp, _idle(q))
    assert [j.state for j in q.jobs.values()] == [SKIPPED, SKIPPED]
    assert all(j.note for j in q.jobs.values())
    assert path.read_text() == "content"


def test_other_files_on_a_server_volume_are_transferred(fs, remote_root, tmp_path, qapp, monkeypatch):
    monkeypatch.setattr(transfers, "on_server_volume", lambda path: True)
    local = tmp_path / "report.txt"
    local.write_text("newer")
    (remote_root / "srv" / "report.txt").write_text("older")
    os.utime(remote_root / "srv" / "report.txt", (1_000_000, 1_000_000))
    q = _queue(fs, lambda info: (OVERWRITE, False))
    q.upload([str(local)], "/srv")
    _wait(qapp, _idle(q))
    assert (remote_root / "srv" / "report.txt").read_text() == "newer"


def test_source_that_shrinks_during_the_transfer_is_an_error(fs, remote_root, tmp_path, qapp):
    """The same file, not recognized as such: never "done" with nothing sent."""
    path = remote_root / "srv" / "report.txt"
    path.write_text("content")
    q = _queue(fs, lambda info: (OVERWRITE, False))
    q.upload([str(path)], "/srv")
    _wait(qapp, _idle(q))
    job = next(iter(q.jobs.values()))
    assert job.state == FAILED and "0 of 7 bytes" in job.error


def test_files_that_deliver_less_than_their_size_are_complete():
    job = SimpleNamespace(done=3, size=4096)         # like /sys/class/net/eth0/mtu
    TransferQueue._check_complete(job, FileEntry(name="mtu", path="/mtu", is_dir=False, size=4096))
    with pytest.raises(FsError):
        TransferQueue._check_complete(job, None)


@windows_only
def test_the_system_drive_is_no_server_volume():
    from src.filebrowser.fs import on_server_volume
    assert on_server_volume(os.environ["SystemDrive"] + "\\Windows") is False
    assert on_server_volume(r"\\server\share\file.txt") is True


# ── terminal ─────────────────────────────────────────────────────────────────

class _Shell(threading.Thread):
    """An SSH server whose program reads its input only once `go` is set."""

    def __init__(self):
        super().__init__(daemon=True)
        import paramiko
        self.received = bytearray()
        self.go = threading.Event()
        self._key = paramiko.RSAKey.generate(2048)
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self.start()

    def run(self):
        import paramiko

        class Server(paramiko.ServerInterface):
            def check_auth_password(self, user, password):
                return paramiko.AUTH_SUCCESSFUL

            def check_channel_request(self, kind, chanid):
                return paramiko.OPEN_SUCCEEDED

            def check_channel_pty_request(self, *a):
                return True

            def check_channel_shell_request(self, channel):
                return True
        conn, _ = self._sock.accept()
        self.transport = paramiko.Transport(conn)
        self.transport.add_server_key(self._key)
        self.transport.start_server(server=Server())
        channel = self.transport.accept(10)
        self.go.wait(20)
        while True:
            data = channel.recv(65536)
            if not data:
                return
            self.received += data

    def close(self):
        self.go.set()
        self.transport.close()
        self._sock.close()


def test_large_paste_waits_for_the_program_to_read(monkeypatch):
    import paramiko
    import websockets.asyncio.server as ws_server
    from websockets.sync.client import connect
    from src.terminal.bridge_server import TerminalBridgeServer, TerminalSession, _PendingToken
    shell = _Shell()
    client = paramiko.SSHClient()
    # The test server's key is known beforehand; any other key is refused.
    client.get_host_keys().add(f"[127.0.0.1]:{shell.port}", shell._key.get_name(), shell._key)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect("127.0.0.1", port=shell.port, username="u", password="p",
                   look_for_keys=False, allow_agent=False)
    channel = client.invoke_shell()
    channel.setblocking(False)                       # as the bridge does
    serve = ws_server.serve

    def impatient(*args, **kw):
        scale = kw["ping_interval"] / 0.5            # 0.5 s instead of 30 s
        return serve(*args, **{**kw, "ping_interval": 0.5,
                               "ping_timeout": kw["ping_timeout"] and kw["ping_timeout"] / scale})
    monkeypatch.setattr(ws_server, "serve", impatient)
    bridge = TerminalBridgeServer()
    bridge.start()
    try:
        bridge._sessions["c"] = TerminalSession(conn_id="c", client=client, channel=channel)
        bridge._pending_tokens["t"] = _PendingToken(conn_id="c")
        # More than the SSH window (2 MB) holds while nobody reads.
        paste = bytes(range(256)) * (5 * 1024 * 1024 // 256)
        with connect(f"ws://127.0.0.1:{bridge.port}/ws/t", max_size=None) as ws:
            def send():
                for pos in range(0, len(paste), 64 * 1024):        # as index.html does
                    ws.send(paste[pos:pos + 64 * 1024])
            sender = threading.Thread(target=send, daemon=True)
            sender.start()
            time.sleep(3.0)                          # several ping intervals
            assert not channel.closed and not shell.received
            shell.go.set()
            end = time.time() + 30
            while len(shell.received) < len(paste) and time.time() < end:
                time.sleep(0.05)
            assert len(shell.received) == len(paste) and bytes(shell.received) == paste
    finally:
        bridge.stop()
        shell.close()


def test_input_for_a_closed_tab_is_dropped():
    from websockets.protocol import State
    from src.terminal.bridge_server import TerminalBridgeServer

    class Full:
        closed = False

        def send(self, data):
            raise socket.timeout()
    ws = SimpleNamespace(state=State.OPEN)

    async def scenario():
        asyncio.get_running_loop().call_later(0.2, setattr, ws, "state", State.CLOSED)
        return await asyncio.wait_for(TerminalBridgeServer._send_to_shell(Full(), ws, b"x"), 5)
    assert asyncio.run(scenario()) is False


# ── download as archive ──────────────────────────────────────────────────────

def _leftovers(remote_root):
    return [n for n in os.listdir(remote_root / "srv") if n.startswith(".neossh")]


@pytest.fixture
def packed(shell_fs, remote_root):
    (remote_root / "srv" / "logs").mkdir()
    (remote_root / "srv" / "logs" / "a.log").write_text("log")
    shell_fs.entry = shell_fs.stat("/srv/logs")
    return shell_fs


def test_archive_download_is_private_and_removed(packed, remote_root, tmp_path, qapp):
    dest = tmp_path / "dest"
    dest.mkdir()
    q = _queue(packed)
    q.download_as_archive([packed.entry], str(dest))
    _wait(qapp, _idle(q))
    assert not q.errors
    assert packed.commands[0].startswith("umask 077 && cd /srv && tar -czf ./.neossh-")
    assert (dest / "logs" / "a.log").read_text() == "log"
    assert _leftovers(remote_root) == [] and not q.has_archives()


def test_failed_packing_leaves_no_archive(packed, remote_root, tmp_path, qapp):
    q = _queue(packed)
    gone = FileEntry(name="gone", path="/srv/gone", is_dir=True)
    q.download_as_archive([packed.entry, gone], str(tmp_path))     # tar fails, but writes a file
    _wait(qapp, _idle(q))
    assert q.errors and not q.jobs
    assert _leftovers(remote_root) == [] and not q.has_archives()


def test_cancelled_archive_download_removes_it_and_can_be_tried_again(
        packed, remote_root, tmp_path, qapp, monkeypatch):
    dest = tmp_path / "dest"
    dest.mkdir()
    q = _queue(packed)
    with monkeypatch.context() as m:
        m.setattr(q, "_start", lambda job: None)                   # it stays queued
        q.download_as_archive([packed.entry], str(dest))
        _wait(qapp, lambda: q.jobs)
        assert len(_leftovers(remote_root)) == 1
        q.cancel(list(q.jobs))
        _wait(qapp, lambda: not _leftovers(remote_root) and not q.has_archives())
    job = next(iter(q.jobs.values()))
    assert job.state == CANCELLED
    q.retry([job.id])
    _wait(qapp, _idle(q))
    assert job.state == DONE, job.error
    assert (dest / "logs" / "a.log").read_text() == "log"
    assert _leftovers(remote_root) == [] and not q.has_archives()


def test_archive_of_a_failed_job_goes_when_the_job_is_removed(packed, remote_root, tmp_path, qapp,
                                                              monkeypatch):
    q = _queue(packed)

    def broken(*a, **kw):
        raise FsError("disk full")
    monkeypatch.setattr(packed, "download", broken)
    q.download_as_archive([packed.entry], str(tmp_path))
    _wait(qapp, lambda: q.jobs and _idle(q)())
    job = next(iter(q.jobs.values()))
    assert job.state == FAILED and len(_leftovers(remote_root)) == 1     # kept for "retry"
    q.remove([job.id])
    _wait(qapp, lambda: not _leftovers(remote_root) and not q.has_archives())


def test_closing_the_session_removes_archives_first(packed, remote_root, tmp_path, qapp, monkeypatch):
    from src.filebrowser.ui.session import HostSession
    q = _queue(packed)
    monkeypatch.setattr(q, "_start", lambda job: None)
    q.download_as_archive([packed.entry], str(tmp_path))
    _wait(qapp, lambda: q.jobs)
    q.pause(list(q.jobs))
    assert next(iter(q.jobs.values())).state == PAUSED and len(_leftovers(remote_root)) == 1
    closed = []
    with monkeypatch.context() as m:
        m.setattr(packed, "close", lambda: closed.append(_leftovers(remote_root)))
        session = SimpleNamespace(closed=False, queue=q, fs=packed,
                                  _tasks=SimpleNamespace(shutdown=lambda: None))
        HostSession.close(session)
        _wait(qapp, lambda: closed)
    assert closed == [[]]


# ── permission repair ────────────────────────────────────────────────────────

def _in_a_profile(path) -> bool:
    profile = os.path.normcase(os.path.expanduser("~")) + os.sep
    return os.path.normcase(str(path)).startswith(profile)


def _sddl(path):
    import win32security as s
    sd = s.GetFileSecurity(str(path), s.DACL_SECURITY_INFORMATION)
    return s.ConvertSecurityDescriptorToStringSecurityDescriptor(
        sd, s.SDDL_REVISION_1, s.DACL_SECURITY_INFORMATION)


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "SSHWinManager"
    (folder / "sub").mkdir(parents=True)
    (folder / "data.db").write_text("db")
    (folder / "sub" / "s.txt").write_text("s")
    return folder


@windows_only
def test_repair_covers_the_folder_and_everything_in_it(data):
    from src.permission_repair import repair_owner
    assert repair_owner([data]) is True
    for path in (data, data / "data.db", data / "sub", data / "sub" / "s.txt"):
        aces = re.findall(r"\((.*?)\)", _sddl(path))
        assert len(aces) == 2 and any(a.endswith(";SY") for a in aces), (path, aces)
    assert (data / "sub" / "s.txt").read_text() == "s"


@windows_only
def test_repair_unlocks_a_folder_with_the_broken_permissions_of_1_4(data):
    """GitHub issue #22: one entry without traverse, delete and change of permissions."""
    import ntsecuritycon as con
    import win32security as s
    from src.permission_repair import _current_user_sid, repair_owner
    acl = s.ACL()
    acl.AddAccessAllowedAce(s.ACL_REVISION, con.FILE_GENERIC_READ, _current_user_sid())
    sd = s.SECURITY_DESCRIPTOR()
    sd.SetSecurityDescriptorDacl(1, acl, 0)
    for path in (data / "data.db", data):
        s.SetFileSecurity(str(path), s.DACL_SECURITY_INFORMATION, sd)
    with pytest.raises(PermissionError):
        open(data / "data.db", "r+b").close()
    assert repair_owner([data]) is True
    (data / "data.db").write_text("new")
    (data / "data.db").unlink()


@windows_only
@pytest.mark.parametrize("moment", [1, 2])
def test_repair_does_not_follow_a_folder_swapped_for_a_junction(data, tmp_path, monkeypatch, moment):
    """The junction appears after the folder was listed (1) or also repaired (2)."""
    from src import permission_repair
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "s.txt").write_text("not yours")
    before = _sddl(outside), _sddl(outside / "s.txt")
    real = permission_repair._children
    listed = []

    def swap_after_listing(folder):
        found = real(folder)
        listed.append(folder)
        if folder == data / "sub" and listed.count(folder) == moment:
            shutil.rmtree(folder)
            _junction(folder, outside)
        return found
    monkeypatch.setattr(permission_repair, "_children", swap_after_listing)
    permission_repair.repair_owner([data])
    assert (data / "sub" / "s.txt").read_text() == "not yours"     # the swap took place
    assert (_sddl(outside), _sddl(outside / "s.txt")) == before


@windows_only
def test_repair_leaves_hard_links_alone(data, tmp_path):
    from src.permission_repair import repair_owner
    other = tmp_path / "other.txt"
    other.write_text("x")
    before = _sddl(other)
    os.link(other, data / "link.txt")
    repair_owner([data])
    assert _sddl(other) == before


@windows_only
def test_repair_gives_no_profile_folder_to_another_account(data):
    import win32security
    from src import permission_repair
    if not _in_a_profile(data):
        pytest.skip("the temporary folder is not in a profile")
    before = _sddl(data)
    assert permission_repair.repair_owner([data], "S-1-5-21-1-2-3-1001") is False
    assert _sddl(data) == before
    me, other = permission_repair._current_user_sid(), \
        win32security.ConvertStringSidToSid("S-1-5-21-1-2-3-1001")
    assert not permission_repair._is_in_foreign_profile(data, me)
    # A redirected data folder belongs to no profile.
    assert not permission_repair._is_in_foreign_profile(r"D:\Roaming\SSHWinManager", other)


# ── drive letters ────────────────────────────────────────────────────────────

def test_controller_mounts_a_letter_only_once_at_a_time(monkeypatch):
    from src.config import Connection
    from src.sshfs_controller import MountResult, SSHFSController
    controller = SSHFSController()
    started, go = threading.Event(), threading.Event()

    def slow_mount(conn, **kw):
        started.set()
        go.wait(10)
        return MountResult(False, "stop")
    monkeypatch.setattr(controller, "_mount_direct", slow_mount)
    first = threading.Thread(target=controller.mount,
                             args=(Connection(name="a", host="a.test", user="u", drive_letter="X:"),))
    first.start()
    assert started.wait(5)
    second = Connection(name="b", host="b.test", user="u", drive_letter="x:")
    assert controller.mount(second).code == "drive_in_use"
    go.set()
    first.join(5)
    assert controller.mount(second).message == "stop"          # free again after a failure


def test_letter_of_a_starting_mount_is_taken(monkeypatch):
    from src.config import AppSettings, Connection
    from src.ui import main_window
    a = Connection(name="Alpha", host="a.test", user="u", drive_letter="X:")
    b = Connection(name="Beta", host="b.test", user="u", drive_letter="X:")
    questions = []
    monkeypatch.setattr(main_window.StyledMessageBox, "question",
                        lambda *a, **kw: questions.append(a[2]) or False)
    window = SimpleNamespace(
        _mgr=SimpleNamespace(get_settings=AppSettings, get_connections=lambda: [a, b],
                             get_by_id=lambda _id: copy.copy(b)),
        _mount_targets={a.id: "X:"}, _drives_in_use=lambda: {"C:"}, _compute_mounted=lambda: {},
        _set_status=lambda text: None)
    resolve = main_window.MainWindow._resolve_mount_letter
    assert resolve(window, b, interactive=False) is None
    assert resolve(window, b) is None
    assert len(questions) == 1 and "Alpha" in questions[0]
    window._mount_targets.clear()
    assert resolve(window, b) == "X:"
