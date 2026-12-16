"""
transfers.py – The transfer queue of a browser window.

Jobs are files (folders are expanded into file jobs by a background scan).
The queue runs up to N uploads and M downloads at once (separate limits from
the settings), paces them with one shared rate limiter per direction, asks the
UI about conflicts, resumes paused/failed transfers from their offset, keeps
source timestamps, optionally verifies SHA-256 checksums and records every
finished job in a log.

Threading: the queue object and its job list live in the Qt main thread; every
running job has its own Python worker thread that only touches its own job
object and reports back through queued Qt signals.
"""

from __future__ import annotations

import hashlib
import itertools
import os
import shutil
import tarfile
import tempfile
import threading
import time
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from PyQt6.QtCore import QObject, Qt, pyqtSignal

from src.app_logger import logger
from src.filebrowser import commands
from src.filebrowser.fs import (
    FsError, LocalFS, RateLimiter, TransferAborted, _is_link, on_server_volume,
)
from src.filebrowser.model import (
    CANCEL, KEEP_BOTH, OVERWRITE, RESUME, SKIP,
    ConflictInfo, FileEntry, UnsafeNameError, auto_decision, is_safe_local_name, keep_both_name,
    local_child, local_relative, rjoin, rname, rparent,
)

# Job kinds
UPLOAD = "upload"
DOWNLOAD = "download"
URL_CLIENT = "url"             # web → this PC → server (streamed, no temp file)
URL_SERVER = "url_server"      # the server downloads by itself (curl/wget/PowerShell)
DELETE_REMOTE = "delete_remote"
DELETE_LOCAL = "delete_local"

# Job states
QUEUED = "queued"
RUNNING = "running"
PAUSED = "paused"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
SKIPPED = "skipped"
FINISHED_STATES = (DONE, FAILED, CANCELLED, SKIPPED)

# What to do after a job finished successfully.
AFTER_EXTRACT_REMOTE = "extract_remote"    # unpack an uploaded archive on the server
AFTER_EXTRACT_LOCAL = "extract_local"      # unpack a downloaded archive locally

ConflictResolver = Callable[[ConflictInfo], tuple[str, bool]]   # -> (decision, apply_to_all)

_JOB_IDS = itertools.count(1)          # shared by all queues (thread-safe in CPython)


@dataclass
class TransferJob:
    id: int
    kind: str
    source: str
    target: str
    size: int = 0
    mtime: float = 0.0
    batch: int = 0
    state: str = QUEUED
    done: int = 0
    speed: float = 0.0
    error: str = ""
    note: str = ""
    started: float = 0.0
    ended: float = 0.0
    decision: Optional[str] = None       # pre-decided conflict answer
    ensure_parent: bool = False          # create the target folder first (sync)
    after: Optional[str] = None
    extra: dict = field(default_factory=dict)
    # control flags, set from the main thread, read by the worker
    pause_requested: bool = False
    cancel_requested: bool = False

    @property
    def direction(self) -> str:
        return "down" if self.kind in (DOWNLOAD, DELETE_LOCAL) else "up"

    @property
    def name(self) -> str:
        return rname(self.target.replace("\\", "/"))

    @property
    def progress(self) -> float:
        return min(1.0, self.done / self.size) if self.size else 0.0

    @property
    def eta(self) -> float:
        if self.speed <= 0 or not self.size:
            return float("inf")
        return max(0.0, (self.size - self.done) / self.speed)


@dataclass
class LogEntry:
    time: float
    kind: str
    source: str
    target: str
    size: int
    duration: float
    result: str
    message: str = ""


class _SpeedMeter:
    """Average speed over the last few seconds."""

    def __init__(self, window: float = 3.0) -> None:
        self._samples: deque = deque()
        self._window = window

    def add(self, total_done: int) -> float:
        now = time.monotonic()
        self._samples.append((now, total_done))
        while len(self._samples) > 2 and now - self._samples[0][0] > self._window:
            self._samples.popleft()
        t0, d0 = self._samples[0]
        return (total_done - d0) / (now - t0) if now > t0 else 0.0


class TransferQueue(QObject):
    job_added = pyqtSignal(object)          # TransferJob
    job_changed = pyqtSignal(object)        # TransferJob (throttled while running)
    jobs_removed = pyqtSignal(list)         # [job ids]
    log_added = pyqtSignal(object)          # LogEntry
    target_changed = pyqtSignal(str, str)   # ("remote"|"local", directory) – refresh hint
    message = pyqtSignal(str)               # user-facing error from a background step
    activity_changed = pyqtSignal()         # totals / idle state changed

    _jobs_found = pyqtSignal(list)
    _scan_finished = pyqtSignal(int)        # batch
    _batch_cancelled = pyqtSignal(int)      # from a worker: "Cancel" in the conflict dialog
    _job_done = pyqtSignal(object)

    def __init__(self, remote, settings_manager, resolver: ConflictResolver,
                 local: Optional[LocalFS] = None, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.remote = remote
        self.local = local or LocalFS()
        self._settings = settings_manager
        self._resolver = resolver
        self.jobs: dict[int, TransferJob] = {}
        self.log: list[LogEntry] = []
        # Job ids are unique across all queues: one transfer list shows the
        # jobs of every host in the browser window.
        self._ids = _JOB_IDS
        self._batches = itertools.count(1)
        self._batch_decisions: dict[int, str] = {}
        self._ask_lock = threading.Lock()
        self._running: set[int] = set()
        # Temporary archives that exist on the server (full paths). Whoever
        # drops a job deletes its archive; see _take_archive().
        self._archives: set[str] = set()
        self._scans = 0
        # Folder scans that are running, by batch: set the event to stop one.
        # Jobs a stopped scan had already sent arrive as cancelled.
        self._scan_stop: dict[int, threading.Event] = {}
        self._stopped_batches: set[int] = set()
        self._closed = False
        self._limit_up = RateLimiter()
        self._limit_down = RateLimiter()
        self.apply_settings()
        self._jobs_found.connect(self._add_jobs, Qt.ConnectionType.QueuedConnection)
        self._scan_finished.connect(self._on_scan_finished, Qt.ConnectionType.QueuedConnection)
        self._batch_cancelled.connect(self._cancel_batch, Qt.ConnectionType.QueuedConnection)
        self._job_done.connect(self._on_job_done, Qt.ConnectionType.QueuedConnection)

    # ── settings ─────────────────────────────────────────────────────────────

    @property
    def settings(self):
        return self._settings.settings

    def apply_settings(self) -> None:
        s = self.settings
        self._limit_up.set_rate(s.limit_up_kib * 1024)
        self._limit_down.set_rate(s.limit_down_kib * 1024)
        self._pump()

    # ── state queries ────────────────────────────────────────────────────────

    def active_count(self) -> int:
        return sum(1 for j in self.jobs.values() if j.state in (QUEUED, RUNNING)) + self._scans

    def scanning(self) -> bool:
        """Folders are being read for an upload or a download."""
        return self._scans > 0

    def running_jobs(self) -> list[TransferJob]:
        return [self.jobs[i] for i in self._running if i in self.jobs]

    def total_speed(self, direction: str) -> float:
        return sum(j.speed for j in self.running_jobs() if j.direction == direction)

    # ── adding work (main thread) ────────────────────────────────────────────

    def new_batch(self) -> int:
        return next(self._batches)

    def _job(self, kind: str, source: str, target: str, batch: int, **kw) -> TransferJob:
        return TransferJob(id=next(self._ids), kind=kind, source=source, target=target,
                           batch=batch, **kw)

    def upload(self, local_paths: list[str], remote_dir: str) -> int:
        """Queue files and whole folder trees for upload into remote_dir."""
        batch = self.new_batch()

        def scan(check: Callable[[], None]) -> None:
            jobs = []
            for path in local_paths:
                check()
                name = os.path.basename(path.rstrip("\\/"))
                if os.path.isdir(path):
                    base = rjoin(remote_dir, name)
                    self.remote.makedirs(base)
                    for dirpath, dirs, files in self.local.walk(path):
                        rel = os.path.relpath(dirpath, path).replace("\\", "/")
                        rdir = base if rel == "." else rjoin(base, rel)
                        check()
                        for d in dirs:
                            check()
                            self.remote.makedirs(rjoin(rdir, d.name))
                        for f in files:
                            jobs.append(self._job(UPLOAD, f.path, rjoin(rdir, f.name), batch,
                                                  size=f.size, mtime=f.mtime))
                        if len(jobs) >= 200:
                            self._jobs_found.emit(jobs)
                            jobs = []
                else:
                    entry = self.local.stat(path)
                    if entry:
                        jobs.append(self._job(UPLOAD, path, rjoin(remote_dir, name), batch,
                                              size=entry.size, mtime=entry.mtime))
            self._jobs_found.emit(jobs)
        self._scan(batch, scan)
        return batch

    def download(self, entries: list[FileEntry], local_dir: str) -> int:
        """Queue remote files and folder trees for download into local_dir."""
        batch = self.new_batch()

        def scan(check: Callable[[], None]) -> None:
            # Every local path is built from names the server sent: a name
            # that is not one plain component ("..\\x", "C:\\x") is skipped,
            # never joined (see model.is_safe_local_name).
            jobs = []
            skipped: list[str] = []
            for entry in entries:
                check()
                try:
                    target = local_child(local_dir, entry.name)
                except UnsafeNameError:
                    skipped.append(entry.name)
                    continue
                if not entry.is_dir:
                    jobs.append(self._job(DOWNLOAD, entry.path, target,
                                          batch, size=entry.size, mtime=entry.mtime))
                    continue
                os.makedirs(target, exist_ok=True)
                for dirpath, dirs, files in self.remote.walk(entry.path):
                    check()
                    rel = dirpath[len(entry.path):].strip("/")
                    try:
                        ldir = local_relative(target, rel) if rel else target
                    except UnsafeNameError as e:
                        skipped.append(e.name)
                        continue
                    for d in dirs:
                        try:
                            os.makedirs(local_child(ldir, d.name), exist_ok=True)
                        except UnsafeNameError:
                            pass                # reported when the walk enters it
                    for f in files:
                        try:
                            lpath = local_child(ldir, f.name)
                        except UnsafeNameError:
                            skipped.append(f.name)
                            continue
                        jobs.append(self._job(DOWNLOAD, f.path, lpath,
                                              batch, size=f.size, mtime=f.mtime))
                    if len(jobs) >= 200:
                        self._jobs_found.emit(jobs)
                        jobs = []
            self._jobs_found.emit(jobs)
            self._report_unsafe(skipped)
        self._scan(batch, scan)
        return batch

    def _report_unsafe(self, names: list[str]) -> None:
        if not names:
            return
        logger.warning("filebrowser: skipped %d remote name(s) unsafe as local names: %r",
                       len(names), names[:20])
        from src.i18n import tr
        shown = ", ".join(repr(n) for n in names[:5]) + (" …" if len(names) > 5 else "")
        self.message.emit(tr("fb.error.unsafe_names", count=len(names), names=shown))

    def download_to(self, entry: FileEntry, local_path: str, decision: Optional[str] = OVERWRITE,
                    on_done: Optional[Callable[[TransferJob], None]] = None) -> TransferJob:
        """One file to an exact local path (open/edit/compare use this)."""
        job = self._job(DOWNLOAD, entry.path, local_path, self.new_batch(),
                        size=entry.size, mtime=entry.mtime, decision=decision)
        if on_done:
            job.extra["on_done"] = on_done
        self._add_jobs([job])
        return job

    def upload_to(self, local_path: str, remote_path: str, decision: Optional[str] = OVERWRITE,
                  on_done: Optional[Callable[[TransferJob], None]] = None) -> TransferJob:
        entry = self.local.stat(local_path)
        job = self._job(UPLOAD, local_path, remote_path, self.new_batch(),
                        size=entry.size if entry else 0, mtime=entry.mtime if entry else 0,
                        decision=decision)
        if on_done:
            job.extra["on_done"] = on_done
        self._add_jobs([job])
        return job

    def upload_url(self, url: str, remote_path: str, via_server: bool) -> TransferJob:
        url = commands.validate_url(url)
        kind = URL_SERVER if via_server and self.remote.can_exec else URL_CLIENT
        job = self._job(kind, url, remote_path, self.new_batch())
        self._add_jobs([job])
        return job

    def sync(self, items, local_root: str, remote_root: str) -> int:
        """Queue the actions of a compare_trees() result (already decided)."""
        from src.filebrowser.model import (
            ACT_DELETE_LOCAL, ACT_DELETE_REMOTE, ACT_DOWNLOAD, ACT_UPLOAD,
        )
        batch = self.new_batch()
        jobs = []
        skipped: list[str] = []
        for item in items:
            if not item.selected:
                continue
            try:
                lpath = local_relative(local_root, item.rel)
            except UnsafeNameError:
                skipped.append(item.rel)
                continue
            rpath = rjoin(remote_root, item.rel) if item.rel else remote_root
            # Overwriting was agreed to only for a file the comparison showed.
            # If one turns up where none was listed, ask like any transfer.
            decision = OVERWRITE if item.local and item.remote else None
            if item.action == ACT_UPLOAD:
                jobs.append(self._job(UPLOAD, lpath, rpath, batch, size=item.local.size,
                                      mtime=item.local.mtime, decision=decision,
                                      ensure_parent=True))
            elif item.action == ACT_DOWNLOAD:
                jobs.append(self._job(DOWNLOAD, rpath, lpath, batch, size=item.remote.size,
                                      mtime=item.remote.mtime, decision=decision,
                                      ensure_parent=True))
            elif item.action == ACT_DELETE_REMOTE:
                jobs.append(self._job(DELETE_REMOTE, rpath, rpath, batch))
            elif item.action == ACT_DELETE_LOCAL:
                jobs.append(self._job(DELETE_LOCAL, lpath, lpath, batch))
        self._add_jobs(jobs)
        self._report_unsafe(skipped)
        return batch

    def upload_folder_as_archive(self, local_dir: str, remote_dir: str) -> None:
        """Pack a folder locally, upload one archive, unpack it on the server."""
        batch = self.new_batch()

        def scan(check: Callable[[], None]) -> None:
            tmp = tempfile.NamedTemporaryFile(prefix="neossh-", suffix=".tar.gz", delete=False)
            tmp.close()
            top = local_dir.rstrip("\\/")
            base = os.path.dirname(top)

            def archived(info: tarfile.TarInfo) -> Optional[tarfile.TarInfo]:
                # tar.add() enters junctions (they are not links to lstat):
                # content from outside the folder went into the archive, and
                # legacy junctions like "My Music" made the job fail.
                # Links and junctions are left out, as LocalFS.walk() does.
                check()
                path = os.path.join(base, *info.name.split("/"))
                if path != top and _is_link(path):
                    return None
                # Windows reports 0666/0777 for everything, and tar restores
                # stored modes for root: every account of the server could
                # change the files. Never store "others may write".
                info.mode &= ~0o002
                return info

            try:
                with tarfile.open(tmp.name, "w:gz") as tar:
                    tar.add(local_dir, arcname=os.path.basename(top), filter=archived)
            except BaseException:                # cancelled, or a file cannot be read
                _remove_quietly(tmp.name)
                raise
            archive = rjoin(remote_dir, _archive_name())
            job = self._job(UPLOAD, tmp.name, archive, batch,
                            size=os.path.getsize(tmp.name), decision=OVERWRITE,
                            after=AFTER_EXTRACT_REMOTE,
                            extra={"dest": remote_dir, "cleanup_local": tmp.name,
                                   "label": os.path.basename(local_dir.rstrip("\\/")) + " (tar.gz)"})
            self._jobs_found.emit([job])
        self._scan(batch, scan)

    def download_as_archive(self, entries: list[FileEntry], local_dir: str) -> None:
        """Pack on the server, download one archive, unpack it locally."""
        batch = self.new_batch()
        directory = rparent(entries[0].path)

        def scan(check: Callable[[], None]) -> None:
            names = [e.name for e in entries]
            archive = self._pack_remote(directory, names, lambda: self._scan_stopped(batch))
            entry = self.remote.stat(archive)
            tmp = os.path.join(tempfile.gettempdir(), rname(archive).lstrip("."))
            job = self._job(DOWNLOAD, archive, tmp, batch, size=entry.size if entry else 0,
                            decision=OVERWRITE, after=AFTER_EXTRACT_LOCAL,
                            extra={"dest": local_dir, "cleanup_remote": archive,
                                   "directory": directory, "names": names,
                                   "label": ", ".join(names) + " (tar.gz)"})
            self._jobs_found.emit([job])
        self._scan(batch, scan)

    # ── temporary archives on the server ─────────────────────────────────────

    def _pack_remote(self, directory: str, names: list[str],
                     should_stop: Callable[[], bool]) -> str:
        """Pack entries of a server folder into a temporary archive there; its path."""
        archive = rjoin(directory, _archive_name())
        cmd = commands.pack_command(self.remote.is_windows, directory, names, rname(archive),
                                    commands.ARCHIVE_TGZ, private=True)
        self._archives.add(archive)
        try:
            code, out, err = self.remote.run(cmd, timeout=3600, should_stop=should_stop)
            if code != 0:
                raise FsError((err or out).strip() or f"exit code {code}")
            if should_stop():
                raise TransferAborted("cancel")
        except BaseException:
            self._remove_archive(archive)
            raise
        return archive

    def _take_archive(self, job: TransferJob) -> Optional[str]:
        """
        The server archive of a job that is being dropped, for the caller to
        delete. The job forgets it at once: tried again, it uses a new one and
        cannot meet the deletion of the old one.
        """
        if job.after == AFTER_EXTRACT_LOCAL:
            path = job.extra.pop("cleanup_remote", None)
        elif job.after == AFTER_EXTRACT_REMOTE:
            path = job.target
            job.target = rjoin(rparent(path), _archive_name())
        else:
            return None
        return path if path in self._archives else None

    def _remove_archive(self, path: str) -> None:
        """Delete a temporary archive on the server. Not for the UI thread."""
        for delay in (0.2, 0.5, 1.0, 0.0):       # Windows: it may still be open for a moment
            try:
                if self.remote.stat(path) is not None:
                    self.remote.remove(path)
                self._archives.discard(path)
                return
            except Exception as e:
                error = e
                time.sleep(delay)
        logger.warning("filebrowser: temporary archive left on the server: %s (%s)", path, error)

    def _drop_archive(self, job: TransferJob) -> None:
        """Main thread: delete the server archive of a job that will not run on."""
        path = self._take_archive(job)
        if path and not self._closed:            # closing: remove_archives() does it
            threading.Thread(target=self._remove_archive, args=(path,), daemon=True,
                             name="fb-archive").start()

    def has_archives(self) -> bool:
        return bool(self._archives)

    def remove_archives(self, timeout: float = 4.0) -> None:
        """
        After shutdown(), before the connection is closed and not in the UI
        thread: delete the temporary archives. Transfers that are still
        stopping get a moment to delete theirs.
        """
        running = {job.target if job.after == AFTER_EXTRACT_REMOTE
                   else job.extra.get("cleanup_remote")
                   for job in self.running_jobs()}
        for path in sorted(self._archives - running):
            if self.remote.connected():
                self._remove_archive(path)
        deadline = time.monotonic() + timeout
        while self._archives and time.monotonic() < deadline and self.remote.connected():
            time.sleep(0.05)
        for path in sorted(self._archives):
            if self.remote.connected():
                self._remove_archive(path)

    def _scan(self, batch: int, fn: Callable[[Callable[[], None]], None]) -> None:
        """Run fn(check) in a thread; check() raises once the batch is cancelled."""
        self._scans += 1
        self._scan_stop[batch] = threading.Event()
        self.activity_changed.emit()

        def check() -> None:
            if self._scan_stopped(batch):
                raise TransferAborted("cancel")

        def run() -> None:
            try:
                fn(check)
            except TransferAborted:
                pass                             # cancelled, or the window was closed
            except Exception as e:
                logger.warning("filebrowser: scan failed: %s", e)
                self.message.emit(str(e))
            finally:
                self._scan_finished.emit(batch)
        threading.Thread(target=run, daemon=True, name="fb-scan").start()

    def _scan_stopped(self, batch: int) -> bool:
        stop = self._scan_stop.get(batch)
        return self._closed or (stop is not None and stop.is_set())

    def _on_scan_finished(self, batch: int) -> None:
        # The jobs of the scan were sent before this signal, so they are here.
        self._scans = max(0, self._scans - 1)
        self._scan_stop.pop(batch, None)
        self._stopped_batches.discard(batch)
        self.activity_changed.emit()

    def _stop_scan(self, batch: int) -> None:
        """Main thread: end a running folder scan; it adds no more work."""
        stop = self._scan_stop.get(batch)
        if stop is not None:
            self._stopped_batches.add(batch)
            stop.set()

    def _cancel_batch(self, batch: int) -> None:
        self._stop_scan(batch)
        self.cancel([j.id for j in self.jobs.values()
                     if j.batch == batch and j.state in (QUEUED, PAUSED)])

    def _add_jobs(self, jobs: list) -> None:
        if not jobs:
            return
        for job in jobs:
            stopped = job.batch in self._stopped_batches
            if stopped:
                job.state = CANCELLED
            self.jobs[job.id] = job
            self.job_added.emit(job)
            if stopped:
                self._drop_archive(job)
        self.activity_changed.emit()
        self._pump()

    # ── control (main thread) ────────────────────────────────────────────────

    def pause(self, job_ids: list[int]) -> None:
        for jid in job_ids:
            job = self.jobs.get(jid)
            if not job:
                continue
            if job.state == RUNNING:
                job.pause_requested = True
            elif job.state == QUEUED:
                job.state = PAUSED
                self.job_changed.emit(job)
        self.activity_changed.emit()

    def resume(self, job_ids: list[int]) -> None:
        for jid in job_ids:
            job = self.jobs.get(jid)
            if job and job.state in (PAUSED, FAILED):
                # Continue where it stopped: the partial target is ours.
                if job.kind in (UPLOAD, DOWNLOAD) and job.done:
                    job.decision = RESUME
                job.state = QUEUED
                job.error = ""
                job.pause_requested = job.cancel_requested = False
                self.job_changed.emit(job)
        self._pump()
        self.activity_changed.emit()

    def cancel(self, job_ids: list[int]) -> None:
        for jid in job_ids:
            job = self.jobs.get(jid)
            if not job:
                continue
            if job.state == RUNNING:
                job.cancel_requested = True
            elif job.state in (QUEUED, PAUSED):
                job.state = CANCELLED
                self._drop_archive(job)
                self.job_changed.emit(job)
        self.activity_changed.emit()

    def retry(self, job_ids: list[int]) -> None:
        """Queue failed or cancelled jobs again. A failed one continues where
        it stopped; a cancelled one starts over, as its partial target was
        removed on cancel."""
        for jid in job_ids:
            job = self.jobs.get(jid)
            if job and job.state == CANCELLED:
                job.done = 0
                job.note = ""
                if job.decision == RESUME:
                    job.decision = None
                # "Cancel" in the conflict dialog was the answer for the whole
                # batch; trying again asks anew.
                if self._batch_decisions.get(job.batch) == CANCEL:
                    del self._batch_decisions[job.batch]
                job.state = PAUSED
        self.resume(job_ids)

    def cancel_all(self) -> None:
        for batch in list(self._scan_stop):
            self._stop_scan(batch)
        self.cancel([j.id for j in self.jobs.values() if j.state not in FINISHED_STATES])

    def remove(self, job_ids: list[int]) -> None:
        """Drop finished jobs from the list; unfinished ones stay."""
        ids = [jid for jid in job_ids
               if jid in self.jobs and self.jobs[jid].state in FINISHED_STATES]
        for jid in ids:
            job = self.jobs.pop(jid)
            if job.after:
                self._drop_archive(job)
                # The local half: packed here for an upload, or fetched in part.
                _remove_quietly(job.extra.get("cleanup_local")
                                if job.kind == UPLOAD else job.target)
        if ids:
            self.jobs_removed.emit(ids)

    def clear_finished(self) -> None:
        self.remove(list(self.jobs))

    def shutdown(self) -> None:
        self._closed = True
        self.cancel_all()

    # ── scheduling ───────────────────────────────────────────────────────────

    def _limits(self) -> dict[str, int]:
        cap = max(1, int(getattr(self.remote, "max_parallel", 4)))
        return {"up": min(self.settings.max_uploads, cap),
                "down": min(self.settings.max_downloads, cap)}

    def _pump(self) -> None:
        if self._closed:
            return
        limits = self._limits()
        busy = {"up": 0, "down": 0}
        for jid in self._running:
            job = self.jobs.get(jid)
            if job:
                busy[job.direction] += 1
        for job in sorted(self.jobs.values(), key=lambda j: j.id):
            if job.state != QUEUED:
                continue
            if busy[job.direction] >= limits[job.direction]:
                continue
            busy[job.direction] += 1
            self._start(job)

    def _start(self, job: TransferJob) -> None:
        job.state = RUNNING
        job.started = time.time()
        job.pause_requested = job.cancel_requested = False
        self._running.add(job.id)
        self.job_changed.emit(job)
        threading.Thread(target=self._worker, args=(job,), daemon=True,
                         name=f"fb-job-{job.id}").start()

    def _on_job_done(self, job: TransferJob) -> None:
        self._running.discard(job.id)
        job.ended = time.time()
        job.speed = 0.0
        self.job_changed.emit(job)
        if job.state in FINISHED_STATES:
            entry = LogEntry(time=job.ended, kind=job.kind, source=job.source,
                             target=job.target, size=job.done or job.size,
                             duration=max(0.0, job.ended - job.started), result=job.state,
                             message=job.error or job.note)
            self.log.append(entry)
            self.log_added.emit(entry)
        if job.state == DONE:
            if job.kind in (UPLOAD, URL_CLIENT, URL_SERVER, DELETE_REMOTE):
                self.target_changed.emit("remote", rparent(job.target))
                if job.after == AFTER_EXTRACT_REMOTE:
                    self.target_changed.emit("remote", job.extra.get("dest", ""))
            else:
                self.target_changed.emit("local", os.path.dirname(job.target))
                if job.after == AFTER_EXTRACT_LOCAL:
                    self.target_changed.emit("local", job.extra.get("dest", ""))
        callback = job.extra.pop("on_done", None)
        if callback:
            try:
                callback(job)
            except Exception as e:
                logger.debug("filebrowser: job callback failed: %s", e)
        self._pump()
        self.activity_changed.emit()

    # ── worker thread ────────────────────────────────────────────────────────

    def _worker(self, job: TransferJob) -> None:
        try:
            self._execute(job)
            if job.state == RUNNING:
                job.state = DONE
        except TransferAborted as a:
            if a.reason == "pause":
                job.state = PAUSED
            else:
                # Clean up first: until the state changes the job still counts
                # as active, so nobody takes the partial file for gone too early.
                self._cleanup_cancelled(job)
                job.state = CANCELLED
        except Exception as e:
            # Tearing down an aborted transfer can raise on its own (e.g. the
            # SFTP close after cut-off pipelined writes). What the user asked
            # for wins over that follow-up error.
            if job.cancel_requested or self._closed:
                self._cleanup_cancelled(job)
                job.state = CANCELLED
            elif job.pause_requested:
                job.state = PAUSED
            else:
                job.state = FAILED
                job.error = str(e) or e.__class__.__name__
                logger.info("filebrowser: %s %s failed: %s", job.kind, job.source, job.error)
        finally:
            self._job_done.emit(job)

    def _check(self, job: TransferJob) -> None:
        if job.cancel_requested or self._closed:
            raise TransferAborted("cancel")
        if job.pause_requested:
            raise TransferAborted("pause")

    def _data_callback(self, job: TransferJob) -> Callable[[int], None]:
        limiter = self._limit_down if job.direction == "down" else self._limit_up
        meter = _SpeedMeter()
        last_emit = [0.0]

        def on_data(n: int) -> None:
            self._check(job)
            limiter.consume(n, lambda: self._check(job))
            job.done += n
            now = time.monotonic()
            if now - last_emit[0] >= 0.2:
                last_emit[0] = now
                job.speed = meter.add(job.done)
                self.job_changed.emit(job)
        return on_data

    def _limited(self, job: TransferJob) -> bool:
        limiter = self._limit_down if job.direction == "down" else self._limit_up
        return limiter.rate > 0

    def _execute(self, job: TransferJob) -> None:
        self._check(job)
        if job.kind == UPLOAD:
            self._run_upload(job)
        elif job.kind == DOWNLOAD:
            self._run_download(job)
        elif job.kind == URL_CLIENT:
            self._run_url_client(job)
        elif job.kind == URL_SERVER:
            self._run_url_server(job)
        elif job.kind == DELETE_REMOTE:
            self.remote.rmtree(job.target)
        elif job.kind == DELETE_LOCAL:
            self.local.remove_many([job.target])

    # conflicts
    def _resolve_conflict(self, job: TransferJob, source: FileEntry, target: FileEntry) -> str:
        info = ConflictInfo(source=source, target=target,
                            direction="down" if job.kind == DOWNLOAD else "up", batch=job.batch)
        if job.batch in self._batch_decisions:
            decision = self._batch_decisions[job.batch]
        else:
            decision = auto_decision(self.settings.conflict_policy, info)
        if decision is None:
            with self._ask_lock:          # one dialog at a time
                decision = self._batch_decisions.get(job.batch)
                if decision is None:
                    self._check(job)
                    decision, apply_all = self._resolver(info)
                    if apply_all:
                        self._batch_decisions[job.batch] = decision
        if decision == RESUME and not info.can_resume:
            decision = OVERWRITE
        return decision

    def _apply_decision(self, job: TransferJob, decision: str, exists: Callable[[str], bool],
                        target_size: int) -> int:
        """Returns the resume offset (0 = from the start). Raises to stop."""
        if decision == SKIP:
            job.state = SKIPPED
            raise _Skip()
        if decision == CANCEL:
            # The main thread cancels the rest of the batch: it owns the job
            # list, tells the view and deletes the jobs' temporary archives.
            self._batch_cancelled.emit(job.batch)
            raise TransferAborted("cancel")
        if decision == KEEP_BOTH:
            if job.kind == DOWNLOAD:
                directory = os.path.dirname(job.target)
                new = keep_both_name(os.path.basename(job.target),
                                     lambda n: exists(os.path.join(directory, n)))
                job.target = os.path.join(directory, new)
            else:
                directory = rparent(job.target)
                new = keep_both_name(rname(job.target), lambda n: exists(rjoin(directory, n)))
                job.target = rjoin(directory, new)
            job.note = new
            return 0
        if decision == RESUME:
            return target_size
        return 0

    # upload / download with retries
    def _transfer_with_retries(self, job: TransferJob, run: Callable[[int], None],
                               offset: int, current_size: Callable[[], int],
                               current_source: Callable[[], Optional[FileEntry]]) -> None:
        attempts = max(0, self.settings.retry_attempts) if self.settings.auto_reconnect else 0
        for attempt in itertools.count():
            job.done = offset
            try:
                run(offset)
                return
            except FsError as e:
                if attempt >= attempts or not self._retryable(e):
                    raise
                self._check(job)
                time.sleep(min(10, 1 + attempt * 2))
                self._check(job)
                self.remote.reconnect()
                # Continue after what already arrived instead of starting over,
                # but only if the target holds nothing but what this job wrote:
                # an attempt that failed before it opened (and emptied) the
                # target leaves the old file there, which is no partial copy.
                size = current_size() if getattr(self.remote, "can_resume", False) else 0
                offset = size if size <= job.done else 0
                try:
                    source = current_source()
                except FsError:
                    source = None
                if source is None:
                    offset = 0                   # cannot tell: start over
                else:
                    if self._source_changed(job, source):
                        offset = 0
                    job.size, job.mtime = source.size, source.mtime or job.mtime
                job.note = f"retry {attempt + 1}"

    def _retryable(self, exc: BaseException) -> bool:
        """
        Only connection problems are worth another attempt; a full disk, a
        missing file or "permission denied" would just fail again.
        """
        import ftplib
        import socket
        import paramiko
        if getattr(self.remote, "protocol", "") == "sftp" and not self.remote.connected():
            return True
        e, depth = exc, 0
        while e is not None and depth < 6:
            if isinstance(e, (EOFError, ConnectionError, TimeoutError, socket.timeout,
                              paramiko.SSHException, ftplib.error_temp)):
                return True
            e, depth = e.__cause__ or e.__context__, depth + 1
        return False

    def _is_same_file(self, job: TransferJob, local_path: str, local: FileEntry,
                      remote: FileEntry) -> bool:
        """
        True if a transfer would write a file onto itself: the local path is
        on a mounted drive of the server. Opening the target for writing
        empties it before anything is read, and the content is gone.

        The drive cannot say which server file a path is, so equal size and
        time (2 s, as FTP and SFTP know whole seconds) decide. If it is only
        a copy of the file, nothing is lost by leaving it alone.
        """
        if not on_server_volume(local_path) or local.size != remote.size:
            return False
        if remote.mtime and abs(local.mtime - remote.mtime) > max(2.0, remote.mtime_precision):
            return False
        from src.i18n import tr
        job.state = SKIPPED
        job.note = tr("fb.note.same_file")
        logger.info("filebrowser: %s %s skipped: source and target are the same file",
                    job.kind, job.source)
        return True

    @staticmethod
    def _check_complete(job: TransferJob, source: Optional[FileEntry]) -> None:
        """
        Fewer bytes than the source had: an error if it shrank meanwhile. Some
        files always deliver less than their size (/sys) and are complete.
        """
        if source is None or source.size != job.size:
            raise FsError(f"The source changed during the transfer: {job.done} of "
                          f"{job.size} bytes were read")

    @staticmethod
    def _source_changed(job: TransferJob, source: FileEntry) -> bool:
        """
        True if the source is no longer the file this job started to copy.
        What has arrived is then the beginning of another version: continuing
        after it would make a file of two halves, shown as done.
        """
        seen = job.extra.get("source_seen")
        job.extra["source_seen"] = (source.size, source.mtime)
        if seen is None:
            return False
        size, mtime = seen
        return size != source.size or bool(
            mtime and source.mtime and abs(mtime - source.mtime) > source.mtime_precision)

    def _run_upload(self, job: TransferJob) -> None:
        if job.after == AFTER_EXTRACT_REMOTE:
            self._archives.add(job.target)
        if job.ensure_parent:
            self.remote.makedirs(rparent(job.target))
        source = self.local.stat(job.source)
        if source is None:
            raise FsError(f"Local file missing: {job.source}")
        job.size, job.mtime = source.size, source.mtime
        changed = self._source_changed(job, source)
        # A partial file of this job is at the target (a cancel deletes it).
        created = job.extra.pop("created", False)
        offset = 0
        try:
            target = self.remote.stat(job.target)
            if target is not None:
                decision = job.decision or self._resolve_conflict(job, source, target)
                if decision in (OVERWRITE, RESUME) \
                        and self._is_same_file(job, job.source, source, target):
                    return
                offset = self._apply_decision(job, decision, self.remote.exists, target.size)
                created = created or decision == KEEP_BOTH
            else:
                created = True
        except _Skip:
            return
        if changed or offset >= job.size:
            offset = 0
        job.extra["created"] = created

        def current_size() -> int:
            t = self.remote.stat(job.target)
            return t.size if t and t.size <= job.size else 0

        on_data = self._data_callback(job)
        self._transfer_with_retries(
            job, lambda off: self.remote.upload(job.source, job.target, off, on_data,
                                                limited=self._limited(job)),
            offset, current_size, lambda: self.local.stat(job.source))
        if job.done < job.size:
            self._check_complete(job, self.local.stat(job.source))
        if self.settings.preserve_mtime and job.mtime:
            try:
                self.remote.set_mtime(job.target, job.mtime)
            except FsError as e:
                logger.debug("filebrowser: could not keep mtime: %s", e)
        self._verify(job, local_path=job.source, remote_path=job.target)
        self._after(job)

    def _run_download(self, job: TransferJob) -> None:
        if job.after == AFTER_EXTRACT_LOCAL and not job.extra.get("cleanup_remote"):
            # Tried again after its archive was deleted: pack once more.
            job.source = job.extra["cleanup_remote"] = self._pack_remote(
                job.extra["directory"], job.extra["names"],
                lambda: job.cancel_requested or self._closed)
            job.decision = OVERWRITE             # a new archive: nothing to resume
        directory = os.path.dirname(job.target)
        if directory:
            os.makedirs(directory, exist_ok=True)
        source = self.remote.stat(job.source)
        if source is None:
            raise FsError(f"Remote file missing: {job.source}")
        job.size, job.mtime = source.size, source.mtime or job.mtime
        changed = self._source_changed(job, source)
        # A partial file of this job is at the target (a cancel deletes it).
        created = job.extra.pop("created", False)
        offset = 0
        try:
            target = self.local.stat(job.target)
            if target is not None:
                decision = job.decision or self._resolve_conflict(job, source, target)
                if decision in (OVERWRITE, RESUME) \
                        and self._is_same_file(job, job.target, target, source):
                    return
                offset = self._apply_decision(job, decision, os.path.lexists, target.size)
                created = created or decision == KEEP_BOTH
            else:
                created = True
        except _Skip:
            return
        if changed or offset >= job.size:
            offset = 0
        job.extra["created"] = created

        def current_size() -> int:
            try:
                size = os.path.getsize(job.target)
            except OSError:
                return 0
            return size if size <= job.size else 0

        on_data = self._data_callback(job)
        self._transfer_with_retries(
            job, lambda off: self.remote.download(job.source, job.target, off, on_data,
                                                  limited=self._limited(job)),
            offset, current_size, lambda: self.remote.stat(job.source))
        if job.done < job.size:
            self._check_complete(job, self.remote.stat(job.source))
        if self.settings.preserve_mtime and job.mtime:
            try:
                os.utime(job.target, (job.mtime, job.mtime))
            except OSError:
                pass
        self._verify(job, local_path=job.target, remote_path=job.source)
        self._after(job)

    def _run_url_client(self, job: TransferJob) -> None:
        request = urllib.request.Request(job.source, headers={"User-Agent": "NeoSSHWinManager"})
        try:
            response = urllib.request.urlopen(request, timeout=30)
        except Exception as e:
            raise FsError(f"Download failed: {e}") from e
        with response:
            try:
                job.size = int(response.headers.get("Content-Length") or 0)
            except ValueError:
                job.size = 0
            if self._url_target_conflict(job):
                return
            on_data = self._data_callback(job)
            self.remote.upload_stream(response, job.target, on_data, limited=self._limited(job))
        # http.client does not raise when the web server ends the transfer early.
        if job.size and job.done != job.size:
            raise FsError(f"Download incomplete: {job.done} of {job.size} bytes received")
        job.note = "via PC"

    def _run_url_server(self, job: TransferJob) -> None:
        if self._url_target_conflict(job):
            return
        try:                                    # size for the progress bar, if the server says
            head = urllib.request.Request(job.source, method="HEAD",
                                          headers={"User-Agent": "NeoSSHWinManager"})
            with urllib.request.urlopen(head, timeout=10) as resp:
                job.size = int(resp.headers.get("Content-Length") or 0)
        except Exception:
            job.size = 0
        stop = threading.Event()

        def poll() -> None:                     # the file grows on the server
            while not stop.wait(1.0):
                try:
                    entry = self.remote.stat(job.target)
                except FsError:
                    continue
                if entry:
                    job.done = entry.size
                    self.job_changed.emit(job)
        threading.Thread(target=poll, daemon=True).start()
        try:
            code, out, err = self.remote.run(
                commands.fetch_url_command(self.remote.is_windows, job.source, job.target),
                timeout=6 * 3600,
                should_stop=lambda: job.cancel_requested or self._closed,
            )
        finally:
            stop.set()
        if code == 127 and not self.remote.is_windows:
            # Neither curl nor wget on the server: stream it through this PC.
            logger.info("filebrowser: no fetch tool on server, streaming via PC")
            job.kind = URL_CLIENT
            self._run_url_client(job)
            return
        if code != 0:
            raise FsError((err or out).strip() or f"exit code {code}")
        entry = self.remote.stat(job.target)
        job.done = entry.size if entry else job.done
        job.size = job.size or job.done
        job.note = "via server"

    def _url_target_conflict(self, job: TransferJob) -> bool:
        """Conflict handling for URL uploads; True when the job was skipped."""
        target = self.remote.stat(job.target)
        if target is None:
            job.extra["created"] = True          # a cancel deletes the partial file
            return False
        created = job.extra.pop("created", False)
        source = FileEntry(name=rname(job.target), path=job.source, is_dir=False,
                           size=job.size, mtime=time.time())
        try:
            decision = job.decision or self._resolve_conflict(job, source, target)
            if decision == RESUME:
                decision = OVERWRITE
            self._apply_decision(job, decision, self.remote.exists, target.size)
        except _Skip:
            return True
        job.extra["created"] = created or decision == KEEP_BOTH
        return False

    # post-processing
    def _verify(self, job: TransferJob, local_path: str, remote_path: str) -> None:
        if not self.settings.verify_checksum or not self.remote.can_exec:
            return
        self._check(job)
        digest = hashlib.sha256()
        with open(local_path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        code, out, _err = self.remote.run(
            commands.checksum_command(self.remote.is_windows, remote_path), timeout=1800)
        remote_hash = commands.parse_checksum(out) if code == 0 else None
        if remote_hash is None:
            job.note = "SHA-256 n/a"
        elif remote_hash != digest.hexdigest():
            raise FsError("SHA-256 mismatch after transfer")
        else:
            job.note = "SHA-256 ✓"

    def _after(self, job: TransferJob) -> None:
        if job.after == AFTER_EXTRACT_REMOTE:
            try:
                windows, dest = self.remote.is_windows, job.extra["dest"]
                code, out, err = self.remote.run(
                    commands.extract_command(windows, job.target, dest, own_umask=True),
                    timeout=3600)
                if code != 0 and "option" in err.lower():      # a tar without it (OpenBSD)
                    code, out, err = self.remote.run(
                        commands.extract_command(windows, job.target, dest), timeout=3600)
                if code != 0:
                    raise FsError((err or out).strip() or f"exit code {code}")
            finally:
                self._remove_archive(job.target)
                cleanup = job.extra.get("cleanup_local")
                if cleanup:
                    try:
                        os.remove(cleanup)
                    except OSError:
                        pass
        elif job.after == AFTER_EXTRACT_LOCAL:
            try:
                self._extract_selected(job)
            finally:
                try:
                    os.remove(job.target)
                except OSError:
                    pass
                cleanup = self._take_archive(job)
                if cleanup:
                    self._remove_archive(cleanup)

    def _extract_selected(self, job: TransferJob) -> None:
        """
        Unpack a downloaded archive into job.extra["dest"]: only the entries
        the user selected, each through the normal conflict handling.

        The archive is made by the server and may hold anything. It is
        unpacked into an empty folder first; what was not selected, links and
        unsafe names stay there and are removed with it.
        """
        dest = job.extra["dest"]
        names = job.extra.get("names") or []
        stage = tempfile.mkdtemp(prefix=".neossh-", dir=dest)
        skipped: list[str] = []
        def refuse_quietly(member, path):
            # filter="data" raises for a link to an absolute path or out of
            # the folder (e.g. Laravel's public/storage) and the whole job
            # failed. Links are never placed anyway: skip what it refuses.
            try:
                return tarfile.data_filter(member, path)
            except tarfile.FilterError:
                skipped.append(member.name.lstrip("./") or member.name)
                return None

        try:
            with tarfile.open(job.target) as tar:
                tar.extractall(stage, filter=refuse_quietly)
            selected = {n for n in names if is_safe_local_name(n)}
            skipped += [n for n in os.listdir(stage) if n not in selected]
            for name in sorted(selected):
                source = os.path.join(stage, name)
                if not os.path.lexists(source):
                    continue
                if _is_link(source):
                    skipped.append(name)
                elif os.path.isdir(source):
                    for dirpath, dirnames, filenames in os.walk(source):
                        rel = os.path.relpath(dirpath, stage)
                        for d in [d for d in dirnames if _is_link(os.path.join(dirpath, d))]:
                            dirnames.remove(d)
                            skipped.append(os.path.join(rel, d))
                        os.makedirs(os.path.join(dest, rel), exist_ok=True)
                        for f in filenames:
                            path = os.path.join(dirpath, f)
                            if _is_link(path):
                                skipped.append(os.path.join(rel, f))
                            else:
                                self._place(job, path, os.path.join(dest, rel, f))
                else:
                    self._place(job, source, os.path.join(dest, name))
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        if skipped:
            logger.warning("filebrowser: archive entries not unpacked: %r", skipped[:20])
            from src.i18n import tr
            shown = ", ".join(skipped[:5]) + (" …" if len(skipped) > 5 else "")
            self.message.emit(tr("fb.archive.not_selected", count=len(skipped), names=shown))

    def _place(self, job: TransferJob, source: str, target: str) -> None:
        """Move one unpacked file to target, asking (or applying the policy) if it exists."""
        self._check(job)
        existing = self.local.stat(target)
        if existing is not None:
            src = self.local.stat(source)
            decision = self._resolve_conflict(job, src, existing)
            if decision == SKIP:
                return
            if decision == CANCEL:
                self._apply_decision(job, CANCEL, os.path.lexists, existing.size)
            if decision == KEEP_BOTH:
                directory = os.path.dirname(target)
                target = os.path.join(directory, keep_both_name(
                    os.path.basename(target), lambda n: os.path.lexists(os.path.join(directory, n))))
            elif existing.is_dir or _is_link(target):
                raise FsError(f"'{target}' is a folder or a link and is not replaced")
        os.replace(source, target)

    def _cleanup_cancelled(self, job: TransferJob) -> None:
        """Remove a half-written target, but only one this job created."""
        archive = self._take_archive(job)
        if archive:
            self._remove_archive(archive)
        if not job.extra.pop("created", False):
            return
        # The server may still hold the aborted file open for a moment (it
        # closes it when the torn-down channel is reaped), and Windows refuses
        # to delete open files: retry for a few seconds (this runs in the
        # transfer thread) instead of leaving it behind.
        for delay in (0.1, 0.2, 0.3, 0.4, 0.5, 0.5, 1.0, 1.0, 1.0, 1.0, 0.0):
            try:
                if job.kind == DOWNLOAD:
                    if os.path.exists(job.target):
                        os.remove(job.target)
                elif job.kind in (UPLOAD, URL_CLIENT):
                    if self.remote.stat(job.target) is not None:
                        self.remote.remove(job.target)
                return
            except Exception:
                time.sleep(delay)


def _remove_quietly(path: Optional[str]) -> None:
    """Delete a temporary file of this PC; it is normally gone already."""
    try:
        os.remove(path)
    except (OSError, TypeError):
        pass


def _archive_name() -> str:
    """Name of a temporary archive on the server."""
    return f".neossh-{uuid.uuid4().hex[:8]}.tar.gz"


class _Skip(Exception):
    """Internal: the conflict decision was 'skip'."""


def export_log_csv(entries: list[LogEntry], path: str,
                   hosts: Optional[list[str]] = None) -> None:
    """hosts: one host name per entry (adds a "host" column)."""
    import csv
    from datetime import datetime
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh, delimiter=";")
        head = ["time", "kind", "source", "target", "bytes", "seconds", "result", "message"]
        writer.writerow((["host"] if hosts is not None else []) + head)
        for i, e in enumerate(entries):
            row = [
                datetime.fromtimestamp(e.time).isoformat(sep=" ", timespec="seconds"),
                e.kind, e.source, e.target, e.size, f"{e.duration:.1f}", e.result, e.message,
            ]
            writer.writerow(([hosts[i]] if hosts is not None else []) + row)
