"""
neo_hostkeys.py – Changed host keys that NEO SSHFS-Win refused.

NEO SSHFS-Win checks the server's host key when a drive is connected through
a \\\\sshfs path (Explorer, net use). If the key has changed, it does not
connect the drive and keeps a request until the user decides. This module
lists the requests of the current user and passes the decision on:

    sshfs-win.exe hostkey list --json
    sshfs-win.exe hostkey accept NAME --fingerprint SHA256:...
    sshfs-win.exe hostkey reject NAME

The fingerprint passed to "accept" is the one the user was shown; if the
request holds another key by then, NEO SSHFS-Win changes nothing.

Drives connected in this app start sshfs.exe directly and check host keys
themselves, so they never create such requests. With SSHFS-Win (not NEO),
the request folder does not exist and nothing here starts a program.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass

_CREATE_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class HostKeyRequest:
    name: str                   # as in known_hosts: host, or [host]:port
    mount: str                  # the \sshfs path that was not connected
    drive: str
    since: str
    known: tuple[str, ...]      # fingerprints of the keys known so far
    fingerprint: str            # SHA256:... of the new key
    key_type: str

    @property
    def token(self) -> tuple[str, str, str]:
        """Changes with every refused mount, so a new attempt asks again."""
        return (self.name, self.fingerprint, self.since)


def sshfs_win_exe() -> str | None:
    """sshfs-win.exe next to the sshfs.exe that this app uses."""
    from src.sshfs_controller import _find_sshfs_exe
    sshfs = _find_sshfs_exe()
    if not sshfs:
        return None
    exe = os.path.join(os.path.dirname(sshfs), "sshfs-win.exe")
    return exe if os.path.isfile(exe) else None


def _user_sid() -> str | None:
    try:
        import win32api
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                                               win32security.TOKEN_QUERY)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    except Exception:
        return None


def request_folder() -> str | None:
    """The folder in which NEO SSHFS-Win keeps the requests of this user."""
    sid = _user_sid()
    if not sid:
        return None
    base = os.environ.get("ProgramData") or r"C:\ProgramData"
    return os.path.join(base, "SSHFS-Win", "hostkeys", sid)


def folder_stamp(folder: str | None) -> int | None:
    """Changes whenever a request is added or removed; None without the folder.
    Cheap enough for every poll: it starts no program."""
    if not folder:
        return None
    try:
        return os.stat(folder).st_mtime_ns
    except OSError:
        return None


def parse_requests(raw: bytes | str) -> list[HostKeyRequest]:
    """The output of "hostkey list --json"; anything unexpected gives []."""
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, dict) or data.get("version") != 1:
        return []
    items = data.get("requests")
    if not isinstance(items, list):
        return []
    requests = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        fingerprint = str(item.get("fingerprint") or "")
        if not name or name.startswith("-") or not fingerprint.startswith("SHA256:"):
            continue
        known = item.get("known")
        requests.append(HostKeyRequest(
            name=name,
            mount=str(item.get("mount") or ""),
            drive=str(item.get("drive") or ""),
            since=str(item.get("since") or ""),
            known=tuple(str(k) for k in known if k) if isinstance(known, list) else (),
            fingerprint=fingerprint,
            key_type=str(item.get("type") or ""),
        ))
    return requests


def _run(args: list[str], timeout: float) -> tuple[int, bytes, str]:
    """(exit code, stdout, stderr text); exit code -1 if sshfs-win.exe did not run."""
    exe = sshfs_win_exe()
    if not exe:
        return -1, b"", "sshfs-win.exe"
    try:
        result = subprocess.run([exe, *args], capture_output=True, timeout=timeout,
                                stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, b"", str(e)
    return result.returncode, result.stdout, result.stderr.decode("utf-8", "replace").strip()


def _decide(args: list[str], timeout: float) -> tuple[bool, str]:
    code, out, err = _run(args, timeout)
    text = err or out.decode("utf-8", "replace").strip()
    return code == 0, text


def list_requests(timeout: float = 15) -> list[HostKeyRequest]:
    """The requests of the current user, or [] if there are none or this is
    not NEO SSHFS-Win (its sshfs-win.exe has no "hostkey" command)."""
    if folder_stamp(request_folder()) is None:
        return []
    code, out, _err = _run(["hostkey", "list", "--json"], timeout)
    return parse_requests(out) if code == 0 else []


def accept(request: HostKeyRequest, timeout: float = 30) -> tuple[bool, str]:
    """Trust the new key, but only the one the user was shown."""
    return _decide(["hostkey", "accept", request.name, "--fingerprint", request.fingerprint], timeout)


def reject(request: HostKeyRequest, timeout: float = 30) -> tuple[bool, str]:
    return _decide(["hostkey", "reject", request.name], timeout)
