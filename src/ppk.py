"""
ppk.py – PuTTY private keys (.ppk) for the connections made with paramiko.

The embedded terminal and the file browser log in with paramiko, which reads
OpenSSH keys only: a connection whose only key is a .ppk (PuTTY, FileZilla)
could not log in there. Keys without a passphrase are read here (PPK formats
2 and 3, RSA, ECDSA and Ed25519) and handed to paramiko as a key object.

A key with a passphrase is refused with PpkEncrypted: the app does not ask for
key passphrases. It can be converted in PuTTYgen (Conversions → Export
OpenSSH key).
"""

from __future__ import annotations

import base64
import io
import struct


class PpkError(ValueError):
    """The file is not a PuTTY key this module can read."""


class PpkEncrypted(PpkError):
    """The key is protected by a passphrase."""


def is_ppk(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(22).startswith(b"PuTTY-User-Key-File-")
    except OSError:
        return False


def _fields(text: str) -> tuple[str, dict, bytes, bytes]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header, _, algorithm = lines[0].partition(": ")
    if header not in ("PuTTY-User-Key-File-2", "PuTTY-User-Key-File-3"):
        raise PpkError("not a PuTTY key file (format 2 or 3)")
    fields: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    i = 1
    while i < len(lines):
        key, sep, value = lines[i].partition(": ")
        i += 1
        if not sep:
            continue
        if key in ("Public-Lines", "Private-Lines"):
            count = int(value)
            blobs[key] = base64.b64decode("".join(lines[i:i + count]))
            i += count
        else:
            fields[key] = value.strip()
    if "Public-Lines" not in blobs or "Private-Lines" not in blobs:
        raise PpkError("incomplete PuTTY key file")
    return algorithm.strip(), fields, blobs["Public-Lines"], blobs["Private-Lines"]


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data, self.pos = data, 0

    def string(self) -> bytes:
        if self.pos + 4 > len(self.data):
            raise PpkError("truncated key data")
        (n,) = struct.unpack(">I", self.data[self.pos:self.pos + 4])
        self.pos += 4
        if self.pos + n > len(self.data):
            raise PpkError("truncated key data")
        value = self.data[self.pos:self.pos + n]
        self.pos += n
        return value

    def mpint(self) -> int:
        return int.from_bytes(self.string(), "big", signed=True)


def _private_key(algorithm: str, public: bytes, private: bytes):
    """The key as a cryptography private key object."""
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

    pub, priv = _Reader(public), _Reader(private)
    if pub.string().decode("ascii", "replace") != algorithm:
        raise PpkError("key type does not match the public key")
    if algorithm == "ssh-rsa":
        e, n = pub.mpint(), pub.mpint()
        d, p, q, iqmp = priv.mpint(), priv.mpint(), priv.mpint(), priv.mpint()
        return rsa.RSAPrivateNumbers(
            p=p, q=q, d=d, dmp1=d % (p - 1), dmq1=d % (q - 1), iqmp=iqmp,
            public_numbers=rsa.RSAPublicNumbers(e, n)).private_key()
    if algorithm == "ssh-ed25519":
        # PuTTY stores the 32-byte secret as a little-endian number without
        # its high zero bytes.
        secret = priv.string()
        return ed25519.Ed25519PrivateKey.from_private_bytes(secret.ljust(32, b"\0"))
    curves = {"ecdsa-sha2-nistp256": ec.SECP256R1(), "ecdsa-sha2-nistp384": ec.SECP384R1(),
              "ecdsa-sha2-nistp521": ec.SECP521R1()}
    if algorithm in curves:
        return ec.derive_private_key(priv.mpint(), curves[algorithm])
    raise PpkError(f"key type {algorithm} is not supported")


def load_ppk(path: str):
    """
    The paramiko key in a .ppk file without passphrase.

    Raises PpkEncrypted for a key with a passphrase and PpkError for anything
    else that cannot be read (OSError for a missing file).
    """
    import paramiko
    from cryptography.hazmat.primitives import serialization

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        algorithm, fields, public, private = _fields(f.read())
    if fields.get("Encryption", "none") != "none":
        raise PpkEncrypted(path)
    key = _private_key(algorithm, public, private)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                            serialization.NoEncryption()).decode("ascii")
    cls = {"ssh-rsa": paramiko.RSAKey, "ssh-ed25519": paramiko.Ed25519Key}.get(
        algorithm, paramiko.ECDSAKey)
    loaded = cls.from_private_key(io.StringIO(pem))
    if loaded.asbytes() != public:
        raise PpkError("the private key does not belong to the public key in the file")
    return loaded
