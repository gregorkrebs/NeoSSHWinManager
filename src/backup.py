"""
backup.py – Export and import of a user's connections, always encrypted.

The file (.neossh) is JSON: a header with the key derivation (Argon2id, its
parameters and salt) and the cipher (AES-256-GCM, nonce), and the encrypted
data. The header is authenticated as additional data, so changing a single
byte of the file makes it unreadable instead of weakening it. There is no
way to write the data unencrypted.

The data hold every connection and template of the user, with passwords,
groups and notes, and the command snippets. Key files are not copied, only
their paths; CLI access keys are left out (a new one is made where needed).
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

FORMAT = "neossh-backup"
VERSION = 1
FILE_SUFFIX = ".neossh"
MIN_PASSWORD = 10
# The app's own Argon2id parameters (src/crypto.py); written into each file.
_KDF = {"name": "argon2id", "iterations": 3, "memory_kib": 65536, "lanes": 4}
# A file asking for more is refused: it could tie up the PC for minutes.
_KDF_LIMITS = {"iterations": 16, "memory_kib": 1024 * 1024, "lanes": 16}
_LEFT_OUT = ("cli_access_enabled", "cli_access_key")


class BackupError(Exception):
    """The file cannot be used."""


class BackupFormatError(BackupError):
    """Not a backup of this app, or one of a newer version."""


class BackupPasswordError(BackupError):
    """Wrong password, or the file was changed or damaged."""


def _app_version() -> str:
    try:
        with open(os.path.join(os.path.dirname(__file__), "version.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text) -> bytes:
    if not isinstance(text, str):
        raise BackupFormatError("not base64")
    try:
        return base64.b64decode(text, validate=True)
    except ValueError as e:
        raise BackupFormatError("not base64") from e


def _derive(password: str, kdf: dict) -> bytes:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    return Argon2id(salt=_unb64(kdf["salt"]), length=32, iterations=kdf["iterations"],
                    lanes=kdf["lanes"], memory_cost=kdf["memory_kib"]).derive(
        password.encode("utf-8"))


def _aad(header: dict) -> bytes:
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


# ── contents ─────────────────────────────────────────────────────────────────

def payload_for(mgr) -> dict:
    """Everything of the signed-in user that goes into a backup."""
    connections = []
    for conn in mgr.get_all(include_templates=True):
        data = dataclasses.asdict(conn)
        for field in _LEFT_OUT:
            data.pop(field, None)
        connections.append(data)
    return {
        "format": FORMAT,
        "version": VERSION,
        "app_version": _app_version(),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "connections": connections,
        "snippets": mgr.get_snippets(),
    }


# ── the file ─────────────────────────────────────────────────────────────────

def encrypt_backup(payload: dict, password: str) -> bytes:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"the password needs at least {MIN_PASSWORD} characters")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header = {
        "format": FORMAT,
        "version": VERSION,
        "kdf": dict(_KDF, salt=_b64(os.urandom(16))),
        "cipher": {"name": "aes-256-gcm", "nonce": _b64(os.urandom(12))},
    }
    key = _derive(password, header["kdf"])
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    data = AESGCM(key).encrypt(_unb64(header["cipher"]["nonce"]), plain, _aad(header))
    return (json.dumps(dict(header, data=_b64(data)), indent=1) + "\n").encode("ascii")


def decrypt_backup(blob: bytes, password: str) -> dict:
    """The payload of a backup file. BackupFormatError or BackupPasswordError."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        doc = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise BackupFormatError("not a backup file") from e
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise BackupFormatError("not a backup file")
    if doc.get("version") != VERSION:
        raise BackupFormatError("made by a newer version")
    kdf, cipher = doc.get("kdf"), doc.get("cipher")
    if not (isinstance(kdf, dict) and kdf.get("name") == "argon2id"
            and isinstance(cipher, dict) and cipher.get("name") == "aes-256-gcm"):
        raise BackupFormatError("unknown encryption")
    for name, limit in _KDF_LIMITS.items():
        value = kdf.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= limit:
            raise BackupFormatError("unusable key derivation")
    if kdf["memory_kib"] < 8 * kdf["lanes"]:
        raise BackupFormatError("unusable key derivation")
    header = {k: doc[k] for k in ("format", "version", "kdf", "cipher")}
    nonce, data = _unb64(cipher.get("nonce")), _unb64(doc.get("data"))
    if len(nonce) != 12 or len(_unb64(kdf.get("salt"))) < 8:
        raise BackupFormatError("unusable header")
    try:
        plain = AESGCM(_derive(password, kdf)).decrypt(nonce, data, _aad(header))
    except InvalidTag as e:
        raise BackupPasswordError("wrong password or damaged file") from e
    try:
        payload = json.loads(plain.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise BackupFormatError("damaged contents") from e
    if not isinstance(payload, dict) or not isinstance(payload.get("connections"), list):
        raise BackupFormatError("damaged contents")
    return payload


# ── import ───────────────────────────────────────────────────────────────────

def _connection(data: dict):
    """A Connection from backup data; unknown fields are ignored."""
    from src.config import Connection
    names = {f.name for f in dataclasses.fields(Connection)} - set(_LEFT_OUT)
    values = {k: v for k, v in data.items() if k in names}
    return Connection(**values)


def connections_in(payload: dict) -> list:
    """The connections of a payload as Connection objects (their old ids kept)."""
    result = []
    for data in payload.get("connections", []):
        if not isinstance(data, dict):
            continue
        try:
            result.append(_connection(data))
        except (TypeError, ValueError):
            continue
    return result


def import_backup(mgr, payload: dict, chosen_ids: set, in_use: set) -> tuple[int, int]:
    """
    Add the connections whose old id is in *chosen_ids* (templates first, so
    connections made from them keep the link) and the snippets that belong to
    every connection or to an imported one. Names stay unique; a drive letter
    taken by another host or on this PC is replaced by a free one.
    (connections added, snippets added).
    """
    from src.drive_utils import norm_letter, suggest_free_letter
    from src.filezilla_import import unique_name
    from src.snippets import cleaned
    existing = mgr.get_all(include_templates=True)
    names = {c.name for c in existing}
    taken = {norm_letter(c.drive_letter) for c in existing if not c.is_ftp and not c.is_template}
    chosen = [c for c in connections_in(payload) if c.id in chosen_ids]
    chosen.sort(key=lambda c: not c.is_template)
    new_ids: dict[str, str] = {}
    for conn in chosen:
        old = conn.id
        conn.id = str(uuid.uuid4())
        conn.name = unique_name(conn.name, names)
        names.add(conn.name)
        conn.template_id = new_ids.get(conn.template_id) if conn.template_id else None
        if not conn.is_ftp and not conn.is_template:
            letter = norm_letter(conn.drive_letter)
            if not letter or letter in taken or letter in in_use:
                letter = (suggest_free_letter(in_use, taken) or suggest_free_letter(in_use)
                          or conn.drive_letter)
            conn.drive_letter = letter
            taken.add(norm_letter(letter))
        mgr.add(conn)
        new_ids[old] = conn.id
    snippets = mgr.get_snippets()
    known = {(s.get("name"), s.get("command"), s.get("conn_id")) for s in snippets}
    added = 0
    for s in cleaned(payload.get("snippets")):
        if s["conn_id"] is not None:
            if s["conn_id"] not in new_ids:
                continue
            s["conn_id"] = new_ids[s["conn_id"]]
        if (s["name"], s["command"], s["conn_id"]) in known:
            continue
        s["id"] = uuid.uuid4().hex
        snippets.append(s)
        known.add((s["name"], s["command"], s["conn_id"]))
        added += 1
    if added:
        mgr.save_snippets(snippets)
    return len(chosen), added


def default_file_name() -> str:
    return f"NeoSSHWinManager-{datetime.now().strftime('%Y-%m-%d')}{FILE_SUFFIX}"


def write_backup(path: str, blob: bytes) -> None:
    """Write the file; only this account may read it where Windows allows that."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(blob)
    os.replace(tmp, path)
    if os.name == "nt":
        try:
            from pathlib import Path
            from src.database import _set_secure_permissions
            _set_secure_permissions(Path(path))
        except Exception:
            pass        # FAT drives and network shares: the content is encrypted anyway


def read_backup(path: str) -> bytes:
    if os.path.getsize(path) > 64 * 1024 * 1024:
        raise BackupFormatError("too large")
    with open(path, "rb") as f:
        return f.read()


def backup_sites(connections: list) -> list:
    """FzSite rows for the import list; each carries its connection as .conn."""
    from src.filezilla_import import FzSite
    sites = []
    for conn in connections:
        site = FzSite(name=conn.name, group=conn.groups, host=conn.host, port=conn.port,
                      protocol=conn.protocol, user=conn.user, auth_method=conn.auth_method,
                      key_path=conn.key_path, putty_key_path=conn.putty_key_path,
                      remote_path=conn.remote_path)
        site.label = conn.protocol_label
        if conn.is_template:
            site.notes.append(("backup.note.template", {}))
        site.conn = conn
        sites.append(site)
    return sites


def snippet_count(payload: dict) -> int:
    from src.snippets import cleaned
    return len(cleaned(payload.get("snippets")))


def created_at(payload: dict) -> Optional[str]:
    value = payload.get("created")
    return value if isinstance(value, str) else None
