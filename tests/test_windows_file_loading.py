"""Local directory loading avoids redundant I/O on Windows mount points."""

import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.filebrowser import fs
from src.filebrowser.fs import FsError, LocalFS


def _metadata(mode=stat.S_IFREG | 0o644, size=42):
    return SimpleNamespace(st_mode=mode, st_size=size, st_mtime=1700000000.0)


def _dir_entry(name, metadata=None, is_link=False):
    return SimpleNamespace(
        name=name,
        path="C:\\data\\" + name,
        stat=Mock(return_value=metadata or _metadata()),
        is_symlink=Mock(return_value=is_link),
    )


def _scandir(monkeypatch, entries):
    scan = Mock()
    scan.__enter__ = Mock(return_value=iter(entries))
    scan.__exit__ = Mock(return_value=False)
    monkeypatch.setattr(fs.os, "scandir", Mock(return_value=scan))


def test_windows_legacy_drive_listing_does_not_probe_roots(monkeypatch):
    monkeypatch.setattr(fs.os, "name", "nt")
    monkeypatch.setattr(fs.os, "listdrives", Mock(side_effect=AttributeError), raising=False)
    get_drives = Mock(return_value=(1 << 2) | (1 << 23))
    monkeypatch.setattr(fs.ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(GetLogicalDrives=get_drives)), raising=False)
    exists = Mock(side_effect=AssertionError("must not touch offline drive roots"))
    monkeypatch.setattr(fs.os.path, "exists", exists)

    assert fs._list_drives() == ["C:\\", "X:\\"]
    get_drives.assert_called_once_with()
    exists.assert_not_called()


def test_windows_modern_drive_listing_needs_no_fallback(monkeypatch):
    monkeypatch.setattr(fs.os, "listdrives", Mock(return_value=["C:\\", "Z:\\"]), raising=False)
    get_drives = Mock(side_effect=AssertionError("unnecessary fallback"))
    monkeypatch.setattr(fs.ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(GetLogicalDrives=get_drives)), raising=False)

    entries = LocalFS().listdir("")

    assert [entry.path for entry in entries] == ["C:\\", "Z:\\"]
    assert all(entry.is_dir for entry in entries)
    get_drives.assert_not_called()


def test_windows_drive_api_failure_is_reported_without_root_probes(monkeypatch):
    monkeypatch.setattr(fs.os, "name", "nt")
    monkeypatch.setattr(fs.os, "listdrives", Mock(side_effect=OSError("unavailable")), raising=False)
    monkeypatch.setattr(fs.ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(GetLogicalDrives=Mock(side_effect=OSError("API failed")))),
        raising=False)
    exists = Mock()
    monkeypatch.setattr(fs.os.path, "exists", exists)

    with pytest.raises(FsError, match="API failed"):
        LocalFS().listdir("")
    exists.assert_not_called()


def test_local_listing_reuses_scandir_metadata_and_sorts(monkeypatch):
    file10 = _dir_entry("file10")
    file2 = _dir_entry("file2")
    folder = _dir_entry("folder", _metadata(stat.S_IFDIR | 0o755, size=4096))
    _scandir(monkeypatch, [file10, file2, folder])
    path_stat = Mock(side_effect=AssertionError("redundant metadata lookup"))
    path_islink = Mock(side_effect=AssertionError("redundant link lookup"))
    monkeypatch.setattr(fs.os, "stat", path_stat)
    monkeypatch.setattr(fs.os.path, "islink", path_islink)

    entries = LocalFS().listdir("C:\\data")

    assert [entry.name for entry in entries] == ["folder", "file2", "file10"]
    assert entries[0].is_dir and entries[0].size == 0
    assert entries[1].size == 42 and entries[1].mtime == 1700000000.0
    for entry in [file10, file2, folder]:
        entry.stat.assert_called_once_with()
        entry.is_symlink.assert_called_once_with()
    path_stat.assert_not_called()
    path_islink.assert_not_called()


def test_local_listing_follows_directory_symlink(monkeypatch):
    link = _dir_entry("linked", _metadata(stat.S_IFDIR | 0o755), is_link=True)
    _scandir(monkeypatch, [link])

    entry = LocalFS().listdir("C:\\data")[0]

    assert entry.is_dir and entry.is_link and entry.size == 0
    link.stat.assert_called_once_with()


def test_local_listing_keeps_broken_symlink(monkeypatch):
    link = _dir_entry("broken", is_link=True)
    link.stat.side_effect = [FileNotFoundError(), _metadata(stat.S_IFLNK | 0o777, size=12)]
    _scandir(monkeypatch, [link])

    entry = LocalFS().listdir("C:\\data")[0]

    assert entry.is_link and not entry.is_dir and entry.size == 12
    assert link.stat.call_args_list[1].kwargs == {"follow_symlinks": False}


def test_local_listing_keeps_disappearing_entry(monkeypatch):
    vanished = _dir_entry("vanished")
    vanished.stat.side_effect = FileNotFoundError()
    _scandir(monkeypatch, [vanished])

    entry = LocalFS().listdir("C:\\data")[0]

    assert entry.name == "vanished" and entry.size == 0 and not entry.is_dir
    vanished.is_symlink.assert_not_called()


def test_local_listing_reports_inaccessible_directory(monkeypatch):
    monkeypatch.setattr(fs.os, "scandir", Mock(side_effect=PermissionError("denied")))

    with pytest.raises(FsError, match="denied"):
        LocalFS().listdir("C:\\private")
