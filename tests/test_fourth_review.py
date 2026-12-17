"""
Defects found in the fourth review of 1.8.0, one section per area:

- Properties showed 000 (open folder), 777 (link) or lost setgid, and "Apply" set that
- recursive permissions followed links out of the folder
- a paused transfer went on after the source had changed: a file of two versions
- "Cancel all" did not stop a running folder scan
- a cancelled URL upload left its partial file; "Cancel" did not reach the list
- "Extract here" replaced files without asking
- deleting a connected host froze the window and dropped the host on failure
- a process that could not be ended counted as disconnected
- known_hosts wildcards and exclusions were not read
- the mount refused ordinary folder names such as "R&D" or "Clients (old)"
- an outdated WinFsp went unnoticed
- the last output of a terminal session was lost, an old token closed a new one
- "Reconnect" removed the tab before the login question was answered
- a crash at startup wrote its report into the current folder
"""

import ast
import http.server
import json
import os
import pathlib
import socket
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import paramiko  # noqa: E402
import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src import config, sshfs_controller  # noqa: E402
from src.filebrowser.fs import SftpFS, _RemoteBase  # noqa: E402
from src.filebrowser.model import CANCEL, KEEP_BOTH, OVERWRITE, FileEntry  # noqa: E402
from src.filebrowser.settings import MemoryStore, SettingsManager  # noqa: E402
from src.filebrowser.transfers import (  # noqa: E402
    CANCELLED, DONE, PAUSED, RUNNING, TransferQueue,
)
from src.filebrowser.ui import dialogs  # noqa: E402
from src.sshfs_controller import MountResult, SSHFSController  # noqa: E402
from src.terminal import bridge_server  # noqa: E402
from tests.sftp_test_server import SftpTestServer  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def remote_root(tmp_path):
    root = tmp_path / "remote"
    root.mkdir()
    return root


@pytest.fixture
def fs(remote_root):
    with SftpTestServer(str(remote_root)) as server:
        sftp_fs = SftpFS(server.connect(), reconnect=server.connect)
        yield sftp_fs
        sftp_fs.close()


def _queue(fs, resolver=None, **settings):
    return TransferQueue(fs, SettingsManager(MemoryStore(settings)),
                         resolver or (lambda info: (KEEP_BOTH, False)))


def _wait(qapp, until, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if until():
            qapp.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _idle(queue):
    return lambda: queue.active_count() == 0


# ── permissions ──────────────────────────────────────────────────────────────

class _ModeServer(_RemoteBase):
    """Knows modes by path; `modes` has what stat() (which follows links) reports."""

    can_chmod, can_exec, is_windows = True, False, False

    def __init__(self, modes=None, tree=None, parent=None):
        self.modes, self.tree, self.parent = modes or {}, tree or {}, parent or {}
        self.calls = []

    def listdir(self, path):
        return self.tree.get(path, [])

    def stat(self, path):
        if path not in self.modes:
            return None
        mode = self.modes[path]
        return FileEntry(name=path.rsplit("/", 1)[-1], path=path,
                         is_dir=stat.S_ISDIR(mode), mode=mode)

    def lstat(self, path):
        return self.parent.get(path) or self.stat(path)

    def chmod(self, path, mode):
        self.calls.append((path, oct(mode)))


def _properties(qapp, fs, entries):
    dlg = dialogs.PropertiesDialog(None, "dark", fs, entries)
    _wait(qapp, lambda: dlg._octal.isEnabled(), 5)
    return dlg


def _apply(qapp, dlg):
    dlg._apply()
    _wait(qapp, lambda: dlg.result() == dlg.DialogCode.Accepted.value, 5)


def test_open_folder_shows_its_real_permissions(qapp):
    # view.properties() builds exactly this entry when nothing is selected.
    fs = _ModeServer({"/var/www": stat.S_IFDIR | 0o750})
    dlg = _properties(qapp, fs, [FileEntry(name="www", path="/var/www", is_dir=True)])
    assert dlg._octal.text() == "750"
    _apply(qapp, dlg)
    assert fs.calls == []                        # nothing was changed


def test_link_shows_the_permissions_of_its_target(qapp):
    link = FileEntry("current", "/srv/current", True, mode=stat.S_IFLNK | 0o777, is_link=True)
    fs = _ModeServer({"/srv/current": stat.S_IFDIR | 0o755})
    dlg = _properties(qapp, fs, [link])
    assert dlg._octal.text() == "755"
    _apply(qapp, dlg)
    assert fs.calls == []


def test_unknown_permissions_stay_blank_and_are_not_applied(qapp):
    # An FTP server that shows links as they are, or reports no permissions.
    link = FileEntry("x", "/x", False, mode=stat.S_IFLNK | 0o777, is_link=True)
    fs = _ModeServer(parent={"/x": link})
    dlg = _properties(qapp, fs, [link])
    assert dlg._octal.text() == "" and dlg._status.text()
    _apply(qapp, dlg)
    assert fs.calls == []

    dlg = _properties(qapp, fs, [FileEntry("y", "/y", True)])
    dlg._recursive.setChecked(True)
    dlg._apply()                                 # recursive, but no value to set
    assert fs.calls == [] and dlg.result() != dlg.DialogCode.Accepted.value
    dlg._octal.setText("750")
    dlg._octal.textEdited.emit("750")
    _apply(qapp, dlg)
    assert fs.calls == [("/y", "0o750")]


def test_permissions_from_an_ftp_listing(qapp):
    # stat() of FTP (MLST) knows no permissions, the parent's listing does.
    listed = FileEntry("www", "/www", True, mode=stat.S_IFDIR | 0o711)
    fs = _ModeServer(parent={"/www": listed})
    dlg = _properties(qapp, fs, [FileEntry(name="www", path="/www", is_dir=True)])
    assert dlg._octal.text() == "711"


def test_different_permissions_of_a_selection_stay_blank(qapp):
    fs = _ModeServer()
    dlg = _properties(qapp, fs, [FileEntry("a", "/a", False, mode=0o100644),
                                 FileEntry("b", "/b", False, mode=0o100755)])
    assert dlg._octal.text() == ""
    same = _properties(qapp, fs, [FileEntry("a", "/a", False, mode=0o100644),
                                  FileEntry("b", "/b", False, mode=0o100644)])
    assert same._octal.text() == "644"


def test_setgid_survives_a_change(qapp):
    fs = _ModeServer()
    entry = FileEntry("team", "/srv/team", True, mode=stat.S_IFDIR | 0o2775)
    dlg = _properties(qapp, fs, [entry])
    assert dlg._octal.text() == "2775"
    dlg._perm_boxes[8].setChecked(False)         # others: execute
    dlg._perm_boxes[6].setChecked(False)         # others: read
    assert dlg._octal.text() == "2770"
    _apply(qapp, dlg)
    assert fs.calls == [("/srv/team", "0o2770")]


def test_recursive_permissions_skip_links(qapp):
    tree = {
        "/srv/site": [
            FileEntry("sub", "/srv/site/sub", True, mode=stat.S_IFDIR | 0o2755),
            FileEntry("a.txt", "/srv/site/a.txt", False, mode=0o100644),
            FileEntry("x", "/srv/site/x", False, mode=stat.S_IFLNK | 0o777, is_link=True),
        ],
        "/srv/site/sub": [FileEntry("b", "/srv/site/sub/b", False, mode=0o104755)],
    }
    fs = _ModeServer(tree=tree)
    dlg = _properties(qapp, fs, [FileEntry("site", "/srv/site", True,
                                           mode=stat.S_IFDIR | 0o2750)])
    dlg._recursive.setChecked(True)
    _apply(qapp, dlg)
    assert fs.calls == [
        ("/srv/site", "0o2750"),
        ("/srv/site/sub", "0o2750"),
        ("/srv/site/a.txt", "0o750"),            # setgid of the folder is not for files
        ("/srv/site/sub/b", "0o750"),
    ]


# ── transfers ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("direction", ["down", "up"])
def test_resume_starts_over_when_the_source_changed(fs, qapp, tmp_path, remote_root, direction):
    size = 2 * 1024 * 1024
    local = tmp_path / "local"
    local.mkdir()
    if direction == "down":
        source, target = remote_root / "big.bin", local / "big.bin"
    else:
        source, target = local / "big.bin", remote_root / "big.bin"
    source.write_bytes(b"A" * size)
    q = _queue(fs, limit_down_kib=512, limit_up_kib=512)
    if direction == "down":
        q.download([fs.stat("/big.bin")], str(local))
    else:
        q.upload([str(source)], "/")
    _wait(qapp, lambda: any(j.done > 200_000 for j in q.jobs.values()))
    job = next(iter(q.jobs.values()))
    q.pause([job.id])
    _wait(qapp, lambda: job.state == PAUSED)
    source.write_bytes(b"B" * size)              # same size, another version
    os.utime(source, (time.time() + 60,) * 2)
    q.settings.limit_down_kib = q.settings.limit_up_kib = 0
    q.apply_settings()
    q.resume([job.id])
    _wait(qapp, _idle(q))
    assert job.state == DONE
    assert target.read_bytes() == b"B" * size


def test_resume_goes_on_when_the_source_is_the_same(fs, qapp, tmp_path, remote_root, monkeypatch):
    size = 2 * 1024 * 1024
    (remote_root / "big.bin").write_bytes(b"A" * size)
    offsets = []
    real = fs.download

    def download(source, target, offset, *args, **kw):
        offsets.append(offset)
        return real(source, target, offset, *args, **kw)
    monkeypatch.setattr(fs, "download", download)
    q = _queue(fs, limit_down_kib=512)
    q.download([fs.stat("/big.bin")], str(tmp_path))
    _wait(qapp, lambda: any(j.done > 200_000 for j in q.jobs.values()))
    job = next(iter(q.jobs.values()))
    q.pause([job.id])
    _wait(qapp, lambda: job.state == PAUSED)
    q.settings.limit_down_kib = 0
    q.apply_settings()
    q.resume([job.id])
    _wait(qapp, _idle(q))
    assert job.state == DONE and (tmp_path / "big.bin").read_bytes() == b"A" * size
    assert offsets[0] == 0 and offsets[1] > 0


def test_cancel_after_resume_removes_the_partial_file(fs, qapp, tmp_path, remote_root):
    (remote_root / "big.bin").write_bytes(b"A" * (2 * 1024 * 1024))
    q = _queue(fs, limit_down_kib=512)
    q.download([fs.stat("/big.bin")], str(tmp_path))
    _wait(qapp, lambda: any(j.done > 200_000 for j in q.jobs.values()))
    job = next(iter(q.jobs.values()))
    q.pause([job.id])
    _wait(qapp, lambda: job.state == PAUSED)
    before = job.done
    q.resume([job.id])
    _wait(qapp, lambda: job.state == RUNNING and job.done > before)
    q.cancel([job.id])
    _wait(qapp, _idle(q))
    assert job.state == CANCELLED and not (tmp_path / "big.bin").exists()


def test_cancel_all_stops_a_running_scan(fs, qapp, tmp_path, remote_root, monkeypatch):
    src = tmp_path / "tree"
    for d in range(6):
        (src / f"d{d}").mkdir(parents=True)
        for i in range(110):
            (src / f"d{d}" / f"f{i}.txt").write_text("x")
    real = fs.makedirs

    def slow(path):
        time.sleep(0.2)
        return real(path)
    monkeypatch.setattr(fs, "makedirs", slow)
    q = _queue(fs, max_uploads=1)
    q.upload([str(src)], "/")
    assert q.active_count() > 0
    q.cancel_all()
    _wait(qapp, _idle(q))
    assert all(j.state == CANCELLED for j in q.jobs.values())
    assert sum(len(files) for _d, _s, files in os.walk(remote_root)) == 0
    # A new upload of the same queue is not affected.
    q.upload([str(src / "d0" / "f0.txt")], "/")
    _wait(qapp, _idle(q))
    assert (remote_root / "f0.txt").read_text() == "x"


def test_files_a_stopped_scan_had_found_arrive_as_cancelled(fs, qapp, tmp_path, remote_root):
    src = tmp_path / "tree"
    src.mkdir()
    for i in range(20):
        (src / f"f{i}.txt").write_text("x")
    q = _queue(fs)
    q.upload([str(src)], "/")
    time.sleep(1.0)                              # the scan is done, its signals still wait
    q.cancel_all()
    _wait(qapp, _idle(q))
    assert len(q.jobs) == 20 and {j.state for j in q.jobs.values()} == {CANCELLED}
    assert list((remote_root / "tree").iterdir()) == []


def test_cancel_all_while_packing_leaves_no_temporary_file(fs, qapp, tmp_path, monkeypatch):
    from src.filebrowser import transfers
    src = tmp_path / "folder"
    src.mkdir()
    for i in range(50):
        (src / f"{i}.txt").write_text("x")
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(transfers.tempfile, "tempdir", str(temp))
    q = _queue(fs)
    started = threading.Event()
    real = transfers._is_link

    def slow(path):
        started.set()
        time.sleep(0.02)
        return real(path)
    monkeypatch.setattr(transfers, "_is_link", slow)
    q.upload_folder_as_archive(str(src), "/")
    assert started.wait(5)
    q.cancel_all()
    _wait(qapp, _idle(q))
    assert q.jobs == {} and list(temp.iterdir()) == []


def test_cancel_in_the_conflict_dialog_reaches_the_list(fs, qapp, tmp_path, remote_root):
    files = []
    for i in range(6):
        path = tmp_path / f"f{i}.txt"
        path.write_text("new")
        (remote_root / path.name).write_text("old!")
        files.append(str(path))
    answers = []
    q = _queue(fs, resolver=lambda info: answers.append(1) or (CANCEL, True), max_uploads=1)
    shown = {}
    q.job_added.connect(lambda j: shown.__setitem__(j.id, j.state))
    q.job_changed.connect(lambda j: shown.__setitem__(j.id, j.state))
    q.upload(files, "/")
    _wait(qapp, _idle(q))
    assert len(shown) == 6 and set(shown.values()) == {CANCELLED}
    assert {p.read_text() for p in remote_root.iterdir()} == {"old!"}
    # Trying again asks again instead of cancelling at once.
    q._resolver = lambda info: answers.append(2) or (OVERWRITE, True)
    q.retry(list(q.jobs))
    _wait(qapp, _idle(q))
    assert answers == [1, 2]
    assert {p.read_text() for p in remote_root.iterdir()} == {"new"}


class _SlowWeb(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "50000000")
        self.end_headers()
        try:
            for _ in range(500):
                self.wfile.write(b"z" * 100_000)
                time.sleep(0.02)
        except OSError:
            pass

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("existed", [False, True])
def test_cancelled_url_upload(fs, qapp, remote_root, existed):
    if existed:
        (remote_root / "big.iso").write_bytes(b"old")
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowWeb)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    try:
        q = _queue(fs, resolver=lambda info: (OVERWRITE, False))
        job = q.upload_url(f"http://127.0.0.1:{web.server_port}/big.iso", "/big.iso",
                           via_server=False)
        _wait(qapp, lambda: job.done > 500_000)
        q.cancel([job.id])
        _wait(qapp, _idle(q))
    finally:
        web.shutdown()
        web.server_close()
    assert job.state == CANCELLED
    # Only a file this job created is deleted.
    assert (remote_root / "big.iso").exists() is existed


@pytest.mark.parametrize("answer", [True, False])
def test_extract_asks_first(monkeypatch, answer):
    from src.filebrowser.ui import view as view_mod
    ran, asked = [], []
    monkeypatch.setattr(view_mod.StyledMessageBox, "question",
                        lambda *a, **kw: asked.append(a[2]) or answer)
    view = SimpleNamespace(_exec=lambda cmd, *a, **kw: ran.append(cmd))
    pane = SimpleNamespace(current_dir="/srv", fs=SimpleNamespace(is_windows=False))
    view_mod.FileBrowserView.extract(
        view, pane, FileEntry(name="site.tar.gz", path="/srv/site.tar.gz", is_dir=False))
    assert len(asked) == 1 and "site.tar.gz" in asked[0]
    assert bool(ran) is answer


# ── hosts and drives ─────────────────────────────────────────────────────────

def _main_window():
    from src.ui.main_window import MainWindow
    return MainWindow


class _Window:
    """The parts of MainWindow that delete a connected host."""

    def __init__(self):
        self.log = []
        self.conn = SimpleNamespace(id="c", name="Host")
        self._mgr = SimpleNamespace(
            get_by_id=lambda i: self.conn,
            delete=lambda i: self.log.append(f"deleted {i}"))
        self._controller = SimpleNamespace(
            unmount=lambda letter: self.log.append("unmount in the UI thread"))
        self._cards = {"c": SimpleNamespace(
            is_mounted=True, hide_loading=lambda: None, update_mount_state=lambda m: None,
            set_mounted_letter=lambda letter: None)}
        self._workers, self._mounted_letters = {}, {"c": "X:"}
        self._delete_after_unmount = set()
        self._panel_conn_id = self._panel_mode = None

    def _on_unmount(self, conn_id):
        self.log.append(f"worker for {conn_id}")

    def _err_popup(self, title, text):
        self.log.append(f"error: {text}")

    def __getattr__(self, name):
        real = getattr(_main_window(), name, None)
        if name in ("_delete_connection", "_delete_now", "_on_unmount_finished"):
            return real.__get__(self)
        if callable(real):                       # status line, list refresh, ...
            return lambda *a, **kw: None
        raise AttributeError(name)


@pytest.mark.parametrize("ok", [True, False])
def test_connected_host_is_deleted_only_after_disconnecting(qapp, monkeypatch, ok):
    from src.ui import main_window
    monkeypatch.setattr(main_window.StyledMessageBox, "question", lambda *a, **kw: True)
    window = _Window()
    window._delete_connection("c")
    assert window.log == ["worker for c"]        # not yet, and not in this thread
    window._on_unmount_finished("c", MountResult(ok, "drive in use"))
    assert window.log[1:] == (["deleted c"] if ok else ["error: drive in use"])
    # Disconnecting it later is no delete.
    del window.log[:]
    window._on_unmount_finished("c", MountResult(True, ""))
    assert window.log == []


def test_host_that_is_connecting_is_not_deleted(qapp, monkeypatch):
    from src.ui import main_window
    monkeypatch.setattr(main_window.StyledMessageBox, "question", lambda *a, **kw: True)
    window = _Window()
    window._workers["c"] = object()
    window._delete_connection("c")
    assert window.log == []


@pytest.mark.parametrize("code, alive, remaining", [
    (0, True, []), (1, True, ["X:"]), (128, False, [])])
def test_process_that_cannot_be_ended_needs_an_unmount(monkeypatch, code, alive, remaining):
    monkeypatch.setattr(sshfs_controller, "_find_sshfs_pid_for_drive", lambda letter: 4242)
    monkeypatch.setattr(sshfs_controller.psutil, "pid_exists", lambda pid: alive)
    monkeypatch.setattr(sshfs_controller.subprocess, "run",
                        lambda *a, **kw: subprocess.CompletedProcess(a, code, b"", b""))
    assert SSHFSController().kill_mount_processes(["X:"]) == remaining


@pytest.mark.parametrize("path, ok", [
    ("/R&D", True), ("/Clients (old)", True), ("/foo..bar", True), ("/a;b|c$d!e`f<g>", True),
    ("/Büro, 2. Stock", True), ("", True),
    ("/a/../b", False), ("..", False), ("/a/..", False), ("/a*", False), ("/a?b", False),
    ("/a[1]", False), ("/a{b}", False), ("/a'b", False), ('/a"b', False), ("/a\\b", False),
    ("/a\nb", False), ("/a\x7fb", False),
])
def test_remote_path_for_sshfs(path, ok):
    assert sshfs_controller._is_safe_remote_path(path) is ok


def test_cygwin_command_for_names_with_umlauts_and_spaces():
    # Cygwin kept the quotes around such arguments: ssh logged in as '"user'
    # and a user folder like "C:\Users\Jörg Müller" broke every mount.
    # Checked with real mounts (SSHFS-Win 3.5.2) against tests/sftp_test_server.py.
    plain = ["sshfs.exe", "user@host:/R&D (old)", "T:", '-oUserKnownHostsFile="C:/Users/John Smith/kh"']
    env = {"CYGWIN": "winsymlinks"}
    assert sshfs_controller._cygwin_command(plain, env) == plain and env == {"CYGWIN": "winsymlinks"}

    cmd = ["sshfs.exe", "user@host:/Büro 2", "T:", "-ovolname=Test Server",
           '-oUserKnownHostsFile="C:/Users/Jörg Müller/.ssh/known_hosts"',
           '-oIdentityFile="C:/Users/Jörg Müller/Schlüssel\\, alt/key"',
           "-oPreferredAuthentications=publickey\\,password"]
    env = {"CYGWIN": "winsymlinks"}
    result = sshfs_controller._cygwin_command(cmd, env)
    assert env["CYGWIN"] == "winsymlinks noglob"
    assert result[:4] == cmd[:4] and result[6] == cmd[6]
    names = [arg.split("${", 1)[1].rstrip("}") for arg in result[4:6]]
    assert result[4] == "-oUserKnownHostsFile=${%s}" % names[0]
    assert env[names[0]] == "C:/Users/Jörg Müller/.ssh/known_hosts"
    assert env[names[1]] == "C:/Users/Jörg Müller/Schlüssel, alt/key"   # ssh reads it, not sshfs
    assert len(set(names)) == 2


# ── WinFsp version ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("version, outdated", [
    ((2, 1, 25156), "2.1.25156"), ((2, 2, 26112), "2.2.26112"), ((1, 12, 22339), "1.12.22339"),
    ((2, 2, 26183), ""), ((2, 2, 26323), ""), ((2, 10, 1), ""), (None, "")])
def test_outdated_winfsp(monkeypatch, version, outdated):
    monkeypatch.setattr(sshfs_controller, "winfsp_version", lambda: version)
    assert sshfs_controller.outdated_winfsp() == outdated
    assert SSHFSController.get_install_status()["winfsp_outdated"] == outdated


def test_winfsp_version_is_read_from_the_dll(monkeypatch, tmp_path):
    import win32api
    system = os.path.join(os.environ["SystemRoot"], "System32", "kernel32.dll")
    info = win32api.GetFileVersionInfo(system, "\\")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "winfsp-x64.dll").write_bytes(pathlib.Path(system).read_bytes())
    monkeypatch.setattr(sshfs_controller, "WINFSP_DLL_PATHS",
                        [str(tmp_path / "no"), str(tmp_path)])
    version = sshfs_controller.winfsp_version()
    assert version[:2] == (info["FileVersionMS"] >> 16, info["FileVersionMS"] & 0xFFFF)
    monkeypatch.setattr(sshfs_controller, "WINFSP_DLL_PATHS", [str(tmp_path / "no")])
    assert sshfs_controller.winfsp_version() is None


def test_winfsp_notice_once_per_version(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    config.save_startup_flags(config.AppSettings(require_admin=True))
    assert config.take_winfsp_notice("2.1.25156") is True
    assert config.take_winfsp_notice("2.1.25156") is False
    assert config.take_winfsp_notice("2.2.26112") is True
    data = json.loads(config.get_config_path().read_text(encoding="utf-8"))
    assert data["settings"]["require_admin"] is True        # the rest of the file is kept
    config.save_startup_flags(config.AppSettings(require_admin=False))
    assert config.take_winfsp_notice("2.2.26112") is False


# ── known_hosts ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("field, host, port, known", [
    ("*.example.com", "web.example.com", 22, True),
    ("*.EXAMPLE.com", "Web.example.com", 22, True),
    ("web?.example.com", "web1.example.com", 22, True),
    ("web?.example.com", "web12.example.com", 22, False),
    ("*.example.com", "example.com", 22, False),
    ("*.example.com", "webXexample.com", 22, False),          # "." is no wildcard
    ("*.example.com,!bad.example.com", "bad.example.com", 22, False),
    ("!bad.example.com,*.example.com", "bad.example.com", 22, False),
    ("*.example.com,!bad.example.com", "web.example.com", 22, True),
    ("!web.example.com", "other.example.com", 22, False),     # an exclusion alone names nobody
    ("[*.example.com]:2222", "web.example.com", 2222, True),
    ("[*.example.com]:2222", "web.example.com", 2223, False),
])
def test_known_hosts_patterns(tmp_path, field, host, port, known):
    from src.sftp_client import HostKeyChanged, HostKeyVerifier
    key, other = paramiko.ECDSAKey.generate(), paramiko.ECDSAKey.generate()
    path = tmp_path / "known_hosts"
    path.write_text(f"{field} {key.get_name()} {key.get_base64()}\n")
    verifier = HostKeyVerifier(host, port, str(path), None)
    assert verifier.is_known(key) is known
    if known:
        with pytest.raises(HostKeyChanged):      # was the question for a new server
            verifier.is_known(other)


# ── terminal ─────────────────────────────────────────────────────────────────

class _Shell(paramiko.ServerInterface):
    notice = b""

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        def talk():
            time.sleep(0.2)
            channel.sendall(self.notice)
            channel.close()
        if self.notice:
            threading.Thread(target=talk, daemon=True).start()
        return True


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    """A running bridge server and the connection to a local SSH server."""
    import src.ui.host_key_utils as host_keys
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("")
    monkeypatch.setattr(host_keys, "default_known_hosts", lambda: str(known_hosts))
    key = paramiko.ECDSAKey.generate()
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            transport = paramiko.Transport(client)
            transport.add_server_key(key)
            transport.start_server(server=_Shell())
    threading.Thread(target=serve, daemon=True).start()
    server = bridge_server.TerminalBridgeServer()
    server.host_key_verify_callback = lambda *a: True
    server.start()
    conn = SimpleNamespace(host="127.0.0.1", port=listener.getsockname()[1], user="u",
                           auth_method="password", password="p", key_path="")
    yield server, conn
    server.stop()
    listener.close()


def test_output_before_the_end_of_the_session_is_shown(bridge, monkeypatch):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    server, conn = bridge
    notice = b"This account is currently not available.\r\n" * 400
    monkeypatch.setattr(_Shell, "notice", notice)
    token = server.create_session_token("c#1", conn)
    deadline = time.time() + 5
    while server.is_session_alive("c#1") and time.time() < deadline:
        time.sleep(0.02)                         # the web view needs a moment to load
    got = b""
    with connect(f"ws://127.0.0.1:{server.port}/ws/{token}") as ws:
        while len(got) < len(notice):
            try:
                got += ws.recv(timeout=3)
            except (TimeoutError, ConnectionClosed):
                break
    assert got == notice


def test_unused_token_does_not_close_a_later_session(bridge):
    server, conn = bridge
    first = server.create_session_token("c#1", conn)
    assert first in server._pending_tokens
    server.close_session("c#1")                  # tab closed before its page had loaded
    deadline = time.time() + 5
    while server._pending_tokens and time.time() < deadline:
        time.sleep(0.02)
    assert server._pending_tokens == {}


def test_expired_token_closes_its_session(bridge, monkeypatch):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    server, conn = bridge
    token = server.create_session_token("c#1", conn)
    monkeypatch.setattr(bridge_server, "_TOKEN_EXPIRY_SEC", -1.0)
    with connect(f"ws://127.0.0.1:{server.port}/ws/{token}") as ws:
        with pytest.raises(ConnectionClosed):
            ws.recv(timeout=5)
    assert not server.is_session_alive("c#1")


class _Tabs:
    """The terminal tabs of MainWindow without the window."""

    def __init__(self, login):
        self._terminal_conn_tabs = {"c": ["c#1", "c#2"]}
        self._terminal_active_tab = {"c": "c#1"}
        self._terminal_session_counter = {"c": 2}
        self._terminal_connecting, self._terminal_replaces = set(), {}
        self._terminal_windows, self._terminal_targets = {}, {}
        self._bridge_server = object()
        self._mgr = SimpleNamespace(get_by_id=lambda i: object())
        self._prepare_auth = lambda conn: login
        self._panel_mode, self._panel_conn_id = None, None
        self.closed, self.started, self.shown = [], [], []

    def _show_terminal_of(self, conn_id):
        self.shown.append(conn_id)

    def _teardown_session_key(self, key):
        self.closed.append(key)

    def _start_terminal_connect(self, key, conn, initial_input=None):
        self.started.append(key)

    def _rebuild_tab_bar(self, conn_id):
        pass

    def _switch_terminal_tab(self, conn_id, key):
        pass

    def _update_card_terminal_indicator(self, conn_id):
        pass

    def _on_terminal_font_size(self, size):
        pass


def test_cancelled_reconnect_keeps_the_tab():
    tabs = _Tabs(login=None)
    _main_window()._on_terminal_reconnect(tabs, "c#1")
    assert tabs.closed == [] and tabs.started == []
    assert tabs._terminal_conn_tabs == {"c": ["c#1", "c#2"]}


def test_new_session_takes_over_the_tab_when_it_is_connected(qapp, monkeypatch):
    class Panel:
        def __init__(self, *args, **kwargs):
            self.reconnect_requested = SimpleNamespace(connect=lambda slot: None)
            self.font_size_changed = SimpleNamespace(connect=lambda slot: None)

        def load_session(self, token):
            pass
    # The real module needs Qt WebEngine, which must be loaded before QApplication.
    monkeypatch.setitem(sys.modules, "src.terminal.terminal_panel",
                        SimpleNamespace(TerminalPanel=Panel))
    window = _main_window()
    tabs = _Tabs(login=object())
    window._on_terminal_reconnect(tabs, "c#1")
    assert tabs.started == ["c#3"] and tabs.closed == []      # the old tab is still there
    errors = []
    tabs._terminal_connect_workers, tabs._terminal_pending_conn = {}, {}
    tabs._terminal_panels = {}
    tabs._terminal_stack = SimpleNamespace(addWidget=lambda panel: None)
    tabs._mgr.get_settings = lambda: SimpleNamespace(theme="dark")
    tabs._err_popup = lambda title, text: errors.append(text)
    tabs._bridge_server = SimpleNamespace(take_connect_error=lambda key: "refused")

    window._on_terminal_connected(tabs, "c#3", None)          # the server does not answer
    assert errors == ["refused"] and tabs.closed == []
    assert tabs._terminal_conn_tabs["c"] == ["c#1", "c#2"]

    window._on_terminal_reconnect(tabs, "c#1")
    window._on_terminal_connected(tabs, "c#4", "token")
    assert tabs._terminal_conn_tabs["c"] == ["c#4", "c#2"]    # in the same place
    assert tabs._terminal_active_tab["c"] == "c#4" and tabs.closed == ["c#1"]


def test_session_keys_are_never_used_twice():
    tabs = _Tabs(login=object())
    _main_window()._teardown_all_terminal_sessions(tabs, "c")
    assert tabs._terminal_session_counter["c"] == 2


# ── crash report ─────────────────────────────────────────────────────────────

def test_crash_report_goes_to_the_data_folder(tmp_path, monkeypatch):
    # main.py cannot be imported (single-instance check): take the function.
    source = (ROOT / "main.py").read_text(encoding="utf-8-sig")
    func = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "_write_crash_report")
    scope = {"os": os, "Path": pathlib.Path}
    exec(compile(ast.Module([func], []), "main.py", "exec"), scope)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    scope["_write_crash_report"]("first")
    scope["_write_crash_report"]("second")
    text = (tmp_path / "appdata" / "SSHWinManager" / "crash_report.txt").read_text("utf-8")
    assert "first" in text and "second" in text
    assert list(cwd.iterdir()) == []
    assert 'open("crash_report.txt"' not in source
