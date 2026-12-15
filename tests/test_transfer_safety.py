"""
File browser: operations that used to lose or corrupt data, or wrote where
the user did not ask for it, against the local paramiko SFTP test server.

- deleting a link to a folder deleted the folder's contents
- a retry after a failed start resumed onto the old file ("done", corrupted)
- a write the server refused was reported as done
- a refused FTP download emptied the local file first
- "move to the recycle bin" deleted for good when the bin refused
- sync took "Readme.md" and "README.md" for two files
- an unreadable local folder counted as empty (mirror deleted on the server)
- uploads and sync followed junctions out of the chosen folder
- a URL upload cut short by the web server was reported as done
- "download as archive" unpacked whatever the server put into the archive
- skipped unsafe names raised a NameError after the message
"""

import http.server
import io
import os
import subprocess
import tarfile
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import paramiko  # noqa: E402
import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.filebrowser import fs as fsmod  # noqa: E402
from src.filebrowser.fs import FsError, FtpFS, LocalFS, RecycleFailed, SftpFS  # noqa: E402
from src.filebrowser.model import (  # noqa: E402
    ACT_DELETE_LOCAL, ACT_DOWNLOAD, KEEP_BOTH, OVERWRITE, SKIP, SYNC_BOTH, SYNC_DOWNLOAD,
    FileEntry, SyncSide, compare_trees,
)
from src.filebrowser.settings import MemoryStore, SettingsManager  # noqa: E402
from src.filebrowser.transfers import AFTER_EXTRACT_LOCAL, DONE, FAILED, TransferQueue  # noqa: E402
from tests import sftp_test_server  # noqa: E402
from tests.sftp_test_server import SftpTestServer  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def remote_root(tmp_path):
    root = tmp_path / "remote"
    root.mkdir()
    return root


@pytest.fixture
def server(remote_root):
    with SftpTestServer(str(remote_root)) as srv:
        yield srv


@pytest.fixture
def fs(server):
    sftp_fs = SftpFS(server.connect(), reconnect=server.connect)
    yield sftp_fs
    sftp_fs.close()


def _queue(fs, resolver=None, **settings):
    return TransferQueue(fs, SettingsManager(MemoryStore(settings)),
                         resolver or (lambda info: (KEEP_BOTH, False)))


def _wait(queue, qapp, timeout=30.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if queue.active_count() == 0:
            qapp.processEvents()
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for the transfer queue")


def _symlink(target, link, directory=True):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except OSError as e:
        pytest.skip(f"cannot create symlinks here: {e}")


# ── deleting ─────────────────────────────────────────────────────────────────

def test_deleting_a_link_to_a_folder_keeps_the_folder(fs, remote_root):
    (remote_root / "releases" / "42").mkdir(parents=True)
    (remote_root / "releases" / "42" / "app.py").write_text("x")
    _symlink(remote_root / "releases" / "42", remote_root / "current")
    fs.remove_many(["/current"])
    assert not os.path.lexists(remote_root / "current")
    assert (remote_root / "releases" / "42" / "app.py").exists()


def test_recycle_bin_failure_deletes_nothing(tmp_path, monkeypatch):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("a")
    monkeypatch.setattr(fsmod, "_recycle", lambda paths: False)
    with pytest.raises(RecycleFailed):
        LocalFS().remove_many([str(folder)])
    assert (folder / "a.txt").exists()
    LocalFS().delete_permanently([str(folder)])         # only when the user agrees
    assert not folder.exists()


# ── transfers ────────────────────────────────────────────────────────────────

def test_retry_after_a_failed_start_does_not_resume_onto_the_old_file(
        fs, qapp, tmp_path, remote_root, monkeypatch):
    new = os.urandom(5000)
    (remote_root / "f.bin").write_bytes(new)
    target = tmp_path / "f.bin"
    target.write_bytes(os.urandom(3000))                 # the old local copy
    real, calls = fs._acquire, []

    def busy_once(*a, **k):
        calls.append(1)
        if len(calls) == 1:                              # e.g. MaxSessions reached
            raise FsError("busy") from paramiko.ChannelException(4, "resource shortage")
        return real(*a, **k)
    monkeypatch.setattr(fs, "_acquire", busy_once)
    q = _queue(fs)
    job = q.download_to(fs.stat("/f.bin"), str(target))
    _wait(q, qapp)
    assert job.state == DONE
    assert target.read_bytes() == new


def test_refused_write_is_not_reported_as_done(fs, qapp, tmp_path, remote_root, monkeypatch):
    monkeypatch.setattr(sftp_test_server._Handle, "write",
                        lambda self, offset, data: paramiko.SFTP_FAILURE, raising=False)
    source = tmp_path / "f.bin"
    source.write_bytes(os.urandom(5000))
    q = _queue(fs)
    job = q.upload_to(str(source), "/f.bin")
    _wait(q, qapp)
    assert job.state == FAILED
    assert "5000" in job.error


def test_refused_ftp_download_keeps_the_local_file(tmp_path, monkeypatch):
    class Session:
        def retrieve(self, *a, **k):
            raise RuntimeError("550 Permission denied")

        def disconnect(self):
            pass
    ftp = FtpFS.__new__(FtpFS)
    monkeypatch.setattr(FtpFS, "_acquire", lambda self: Session())
    monkeypatch.setattr(FtpFS, "_release", lambda self, s, broken: None)
    local = tmp_path / "local.txt"
    local.write_text("important")
    with pytest.raises(FsError):
        ftp.download("/x", str(local), 0, lambda n: None)
    assert local.read_text() == "important"


def test_url_upload_cut_short_fails(fs, qapp, remote_root):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b"x" * 1000)
            self.wfile.flush()
            self.connection.close()

        def log_message(self, *a):
            pass
    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        q = _queue(fs)
        job = q.upload_url(f"http://127.0.0.1:{httpd.server_port}/f.bin", "/f.bin", via_server=False)
        _wait(q, qapp)
    finally:
        httpd.shutdown()
    assert job.state == FAILED
    assert "1000" in job.error and "100000" in job.error


def test_skipped_unsafe_names_are_reported_once(fs, qapp, tmp_path):
    q = _queue(fs)
    messages = []
    q.message.connect(messages.append)
    q._report_unsafe(["a:b"])                            # raised NameError before
    qapp.processEvents()
    assert len(messages) == 1


# ── download as archive ──────────────────────────────────────────────────────

def _archive_job(q, tmp_path, members, names):
    archive = tmp_path / "server.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    job = q._job("download", "/x.tar.gz", str(archive), q.new_batch(), decision=OVERWRITE,
                 after=AFTER_EXTRACT_LOCAL, extra={"dest": str(tmp_path / "dest"), "names": names})
    (tmp_path / "dest").mkdir(exist_ok=True)
    return job


def test_archive_unpacks_only_the_selected_entries(fs, tmp_path):
    q = _queue(fs)
    messages = []
    q.message.connect(messages.append)
    job = _archive_job(q, tmp_path, {"logs/a.log": b"log",
                                     ".git/hooks/pre-commit": b"evil",
                                     "Startup/x.bat": b"evil"}, ["logs"])
    q._after(job)
    dest = tmp_path / "dest"
    assert (dest / "logs" / "a.log").read_bytes() == b"log"
    assert not (dest / ".git").exists() and not (dest / "Startup").exists()
    assert sorted(os.listdir(dest)) == ["logs"]          # the staging folder is gone
    assert messages


def test_archive_asks_before_replacing_a_file(fs, tmp_path):
    asked = []
    q = _queue(fs, resolver=lambda info: (asked.append(info) or SKIP, False))
    job = _archive_job(q, tmp_path, {"notes.txt": b"from server"}, ["notes.txt"])
    (tmp_path / "dest" / "notes.txt").write_bytes(b"mine")
    q._after(job)
    assert asked
    assert (tmp_path / "dest" / "notes.txt").read_bytes() == b"mine"


def test_archive_with_links_out_of_the_folder_still_unpacks(fs, tmp_path):
    # "tar" keeps absolute links as they are (Laravel: public/storage ->
    # /var/www/app/storage/app/public). filter="data" refused them and the
    # whole download failed.
    q = _queue(fs)
    messages = []
    q.message.connect(messages.append)
    archive = tmp_path / "server.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in {"proj/index.php": b"<?php", "proj/public/app.css": b"css"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in {"proj/public/storage": "/var/www/app/storage/app/public",
                             "proj/up": "../../../etc"}.items():
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, target
            tar.addfile(link)
    job = q._job("download", "/x.tar.gz", str(archive), q.new_batch(), decision=OVERWRITE,
                 after=AFTER_EXTRACT_LOCAL, extra={"dest": str(tmp_path / "dest"), "names": ["proj"]})
    (tmp_path / "dest").mkdir()
    q._after(job)
    dest = tmp_path / "dest" / "proj"
    assert (dest / "index.php").read_bytes() == b"<?php"
    assert (dest / "public" / "app.css").read_bytes() == b"css"
    assert not os.path.lexists(dest / "public" / "storage")
    assert not os.path.lexists(dest / "up")
    assert messages and "storage" in messages[0]


# ── sync ─────────────────────────────────────────────────────────────────────

def _side(**files):
    side = SyncSide()
    for rel, mtime in files.items():
        side.files[rel.replace("__", "/")] = FileEntry(name=rel, path=rel, is_dir=False,
                                                       size=1, mtime=mtime)
    return side


def test_sync_matches_names_regardless_of_case():
    local, remote = SyncSide(), SyncSide()
    local.files["Readme.md"] = FileEntry("Readme.md", "Readme.md", False, 1, 2000)
    remote.files["README.md"] = FileEntry("README.md", "README.md", False, 1, 1000)
    # local is newer: two-way sync uploads, nothing comes down over it
    both = compare_trees(local, remote, SYNC_BOTH)
    assert [(i.rel, i.action) for i in both] == [("README.md", "upload")]
    # a mirror download must not delete the file it just downloaded
    mirror = compare_trees(local, remote, SYNC_DOWNLOAD, delete_extra=True)
    assert all(i.action != ACT_DELETE_LOCAL for i in mirror)


def test_sync_shows_names_that_clash_on_this_pc_unticked():
    local, remote = SyncSide(), SyncSide()
    remote.files["a.txt"] = FileEntry("a.txt", "a.txt", False, 1, 1)
    remote.files["A.txt"] = FileEntry("A.txt", "A.txt", False, 2, 1)
    items = compare_trees(local, remote, SYNC_DOWNLOAD, delete_extra=True)
    assert {(i.rel, i.action, i.reason, i.selected) for i in items} == {
        ("a.txt", ACT_DOWNLOAD, "case_clash", False), ("A.txt", ACT_DOWNLOAD, "case_clash", False)}


def test_unreadable_local_folder_stops_the_scan(tmp_path, monkeypatch):
    (tmp_path / "root" / "secret").mkdir(parents=True)
    real = os.scandir

    def scandir(path="."):
        if str(path).endswith("secret"):
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(FsError):
        list(LocalFS().walk(str(tmp_path / "root")))


def test_walk_does_not_follow_junctions(tmp_path):
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "x.txt").write_text("x")
    (tmp_path / "root").mkdir()
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "root" / "j"),
                           str(tmp_path / "outside")], capture_output=True)
    if done.returncode:
        pytest.skip("cannot create a junction here")
    seen = [f.name for _d, _dirs, files in LocalFS().walk(str(tmp_path / "root")) for f in files]
    assert seen == []


def test_folder_archive_upload_leaves_junctions_out(fs, tmp_path, qapp):
    folder = tmp_path / "site"
    (folder / "css").mkdir(parents=True)
    (folder / "css" / "a.css").write_text("css")
    outside = tmp_path / "private"
    outside.mkdir()
    (outside / "secret.txt").write_text("not for the server")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "docs"), str(outside)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("cannot create a junction here")
    from types import SimpleNamespace
    q = _queue(fs)
    jobs = []
    q._scan = lambda fn: fn()                           # pack here, do not upload
    q._jobs_found = SimpleNamespace(emit=jobs.extend)
    q.upload_folder_as_archive(str(folder), "/srv")
    assert jobs
    with tarfile.open(jobs[0].source) as tar:
        names = tar.getnames()
    os.remove(jobs[0].source)
    assert "site/css/a.css" in names
    assert not any(n.startswith("site/docs") for n in names)


@pytest.mark.parametrize("name, ok", [
    ("nul", False), ("CON.txt", False), ("com1", False), ("LPT9.log", False), ("aux ", False),
    ("com\u00b9", False), ("conin$", False), ("console.log", True), ("nullable.py", True),
    ("com10", True), ("report.pdf", True),
])
def test_device_names_are_not_local_file_names(name, ok):
    from src.filebrowser.model import is_safe_local_name
    assert is_safe_local_name(name) is ok


def test_files_opened_from_a_server_get_the_mark_of_the_web(tmp_path):
    from src.filebrowser.model import mark_from_internet, runs_on_open
    f = tmp_path / "invoice.docm"
    f.write_bytes(b"x")
    mark_from_internet(str(f))
    try:
        with open(str(f) + ":Zone.Identifier", encoding="ascii") as zone:
            assert "ZoneId=3" in zone.read()
    except OSError:
        pytest.skip("no alternate data streams on this disk")
    assert f.read_bytes() == b"x"
    for name in ("x.appref-ms", "x.website", "x.rdp", "x.themepack", "x.xll", "x.msixbundle"):
        assert runs_on_open(name, lambda ext: "")
