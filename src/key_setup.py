"""
key_setup.py – An SSH key for a connection, created here and installed on the
server in one step (what ssh-keygen and ssh-copy-id do).

1. Log in as the connection does now (password; the host key is checked as
   everywhere, an unknown one is asked about).
2. Create an Ed25519 key without a passphrase in %USERPROFILE%\\.ssh: the
   drive (sshfs) cannot ask for a passphrase. Only the user may read it.
3. Append the public key to ~/.ssh/authorized_keys on the server, once;
   ~/.ssh (700) and the file (600) are created when missing.
4. Log in again with the key. Only if that works the caller switches the
   connection to it. Otherwise the key line is taken out again and the
   local files are deleted.
"""

from __future__ import annotations

import copy
import errno
import os
import posixpath
import re
from pathlib import Path
from typing import Callable, Optional


class KeyLoginFailed(Exception):
    """The new key was installed, but the server does not accept it."""

    def __init__(self, windows: bool) -> None:
        super().__init__("the server does not accept the new key")
        self.windows = windows


def ssh_dir() -> str:
    return os.path.join(os.path.expanduser("~"), ".ssh")


def key_file_base(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_").lower() or "host"
    return f"neossh_{safe}_ed25519"


def free_key_path(directory: str, name: str) -> str:
    """A path for a new key that neither exists nor has a .pub next to it."""
    base = os.path.join(directory, key_file_base(name))
    path, n = base, 2
    while os.path.exists(path) or os.path.exists(path + ".pub"):
        path = f"{base}_{n}"
        n += 1
    return path


def generate_key(path: str, comment: str) -> str:
    """Write a new Ed25519 key (OpenSSH format) to *path*; its public line."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH,
                                           serialization.PublicFormat.OpenSSH).decode("ascii")
    line = f"{public} {comment}".strip()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(private)
        _owner_only(path)
        with open(path + ".pub", "w", encoding="ascii", newline="\n") as f:
            f.write(line + "\n")
    except BaseException:
        remove_key_files(path)
        raise
    return line


def _owner_only(path: str) -> None:
    """Only this account (and SYSTEM) may read the private key; OpenSSH refuses others."""
    if os.name == "nt":
        from src.database import _set_secure_permissions
        _set_secure_permissions(Path(path))
    else:
        os.chmod(path, 0o600)


def remove_key_files(path: str) -> None:
    for p in (path, path + ".pub"):
        try:
            os.remove(p)
        except OSError:
            pass


def _missing(e: OSError) -> bool:
    return isinstance(e, FileNotFoundError) or getattr(e, "errno", None) == errno.ENOENT


def install_public_key(sftp, line: str, windows: bool) -> tuple[str, bool, Optional[bytes]]:
    """
    Append *line* to ~/.ssh/authorized_keys unless the key is there already.
    (path, added, content before or None when the file did not exist).
    """
    home = sftp.normalize(".")
    directory = posixpath.join(home, ".ssh")
    try:
        sftp.stat(directory)
    except OSError as e:
        if not _missing(e):
            raise
        sftp.mkdir(directory, 0o700)
    path = posixpath.join(directory, "authorized_keys")
    try:
        with sftp.open(path, "rb") as f:
            before: Optional[bytes] = f.read()
    except OSError as e:
        if not _missing(e):
            raise
        before = None
    blob = line.split()[1]
    if before and any(blob in existing.split() for existing in before.decode("utf-8", "replace").splitlines()):
        return path, False, before
    if before is None:
        with sftp.open(path, "wb") as f:
            f.write(line.encode("utf-8") + b"\n")
        if not windows:
            sftp.chmod(path, 0o600)
    else:
        prefix = b"" if not before or before.endswith(b"\n") else b"\n"
        with sftp.open(path, "ab") as f:
            f.write(prefix + line.encode("utf-8") + b"\n")
    return path, True, before


def remove_public_key(sftp, path: str, line: str, before: Optional[bytes]) -> None:
    """Undo install_public_key(), but only if nothing else changed the file meanwhile."""
    try:
        with sftp.open(path, "rb") as f:
            now = f.read()
    except OSError:
        return
    prefix = b"" if not before or before.endswith(b"\n") else b"\n"
    if now != (before or b"") + prefix + line.encode("utf-8") + b"\n":
        return
    if before is None:
        sftp.remove(path)
    else:
        with sftp.open(path, "wb") as f:
            f.write(before)


def setup_key(conn, ask_host_key: Optional[Callable[[str, int, str], bool]] = None,
              directory: Optional[str] = None) -> str:
    """
    Create a key for *conn* and install it (see the module text); the path of
    the private key. *conn* holds what is needed to log in now. Raises the
    errors of SftpClient.connect(), OSError, or KeyLoginFailed.
    """
    from src.sftp_client import SftpClient
    client = SftpClient()
    client.connect(conn, tofu_callback=ask_host_key)
    try:
        windows = client.is_windows
        path = free_key_path(directory or ssh_dir(), conn.name)
        line = generate_key(path, f"neossh-{key_file_base(conn.name)[7:-8]}")
        try:
            ak_path, added, before = install_public_key(client.sftp, line, windows)
        except BaseException:
            remove_key_files(path)
            raise
        test = copy.copy(conn)
        test.auth_method, test.key_path, test.putty_key_path, test.password = "key", path, "", ""
        probe = SftpClient()
        try:
            probe.connect(test)            # the host key is known by now: no question
        except Exception as e:
            if added:
                try:
                    remove_public_key(client.sftp, ak_path, line, before)
                except Exception:
                    pass
            remove_key_files(path)
            raise KeyLoginFailed(windows) from e
        finally:
            probe.disconnect()
        return path
    finally:
        client.disconnect()
