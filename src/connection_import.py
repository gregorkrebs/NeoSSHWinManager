"""
connection_import.py – Hosts from the OpenSSH configuration and PuTTY's saved
sessions, as FzSite entries for the import dialog (like the FileZilla import,
see src/filezilla_import.py).

OpenSSH (~/.ssh/config): every Host pattern without wildcards becomes one
connection. Its settings are those OpenSSH would use for that name: the first
value of each keyword from all Host blocks that match it, in file order, so
"Host *" defaults apply too. Include is followed; Match blocks are skipped.

PuTTY: the sessions under HKCU\\Software\\SimonTatham\\PuTTY\\Sessions.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
from typing import Callable, Iterable, Optional
from urllib.parse import unquote

from src.config import PROTOCOL_SFTP
from src.filezilla_import import FzSite, _ppk_encrypted, is_local_key_path
from src.ssh_args import is_valid_host

_MAX_INCLUDE_DEPTH = 16
_KEYWORDS = ("hostname", "user", "port", "identityfile", "proxyjump", "proxycommand")


def default_ssh_config_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".ssh", "config")


# ── OpenSSH ──────────────────────────────────────────────────────────────────

def _split(line: str) -> tuple[str, list[str]]:
    """Keyword (lower case) and arguments of a config line; "" for none."""
    line = line.strip()
    if not line or line.startswith("#"):
        return "", []
    m = re.match(r"([A-Za-z]+)\s*(?:=\s*|\s+)(.*)$", line)
    if not m:
        return line.lower(), []
    try:
        args = shlex.split(m.group(2), posix=True)
    except ValueError:
        args = m.group(2).split()
    return m.group(1).lower(), args


def _lines(path: str, depth: int = 0) -> Iterable[tuple[str, list[str]]]:
    """The config lines of *path*, with Include files put in their place."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return
    base = os.path.dirname(path)
    for raw in text.splitlines():
        keyword, args = _split(raw)
        if keyword == "include" and depth < _MAX_INCLUDE_DEPTH:
            for pattern in args:
                pattern = os.path.expanduser(pattern)
                if not os.path.isabs(pattern):
                    pattern = os.path.join(base, pattern)   # relative to ~/.ssh
                for included in sorted(glob.glob(pattern)):
                    yield from _lines(included, depth + 1)
        elif keyword:
            yield keyword, args


def _blocks(path: str) -> list[tuple[list[str], dict[str, str]]]:
    """[(host patterns, {keyword: first value})] in file order; Match blocks left out."""
    blocks: list[tuple[list[str], dict[str, str]]] = [(["*"], {})]   # lines before any Host
    skipping = False
    for keyword, args in _lines(path):
        if keyword == "host":
            blocks.append((args, {}))
            skipping = False
        elif keyword == "match":
            skipping = True
        elif not skipping and keyword in _KEYWORDS and args:
            values = blocks[-1][1]
            values.setdefault(keyword, " ".join(args) if keyword == "proxycommand" else args[0])
    return blocks


def _matches(patterns: list[str], name: str) -> bool:
    from src.sftp_client import _host_matches
    return _host_matches(patterns, name)


def _expand(value: str, alias: str, host: str, user: str) -> str:
    """%h, %n, %r, %u, %d and ~ in a path, as OpenSSH reads them."""
    local_user = os.environ.get("USERNAME", "")
    value = os.path.expanduser(value)
    return (value.replace("%d", os.path.expanduser("~")).replace("%u", local_user)
            .replace("%h", host).replace("%n", alias).replace("%r", user).replace("%%", "%"))


def parse_ssh_config(path: str) -> list[FzSite]:
    blocks = _blocks(path)
    sites: list[FzSite] = []
    seen: set[str] = set()
    for patterns, _values in blocks[1:]:
        alias = next((p for p in patterns if not p.startswith("!")
                      and not any(c in p for c in "*?")), None)
        if alias is None or alias.lower() in seen:
            continue
        seen.add(alias.lower())
        settings: dict[str, str] = {}
        for block_patterns, values in blocks:
            if _matches(block_patterns, alias):
                for keyword, value in values.items():
                    settings.setdefault(keyword, value)
        sites.append(_ssh_site(alias, settings))
    return sites


def _ssh_site(alias: str, settings: dict[str, str]) -> FzSite:
    host = settings.get("hostname", alias).replace("%h", alias)
    user = settings.get("user", "")
    try:
        port = int(settings.get("port", "22"))
    except ValueError:
        port = 22
    site = FzSite(name=alias, group="", host=host, port=port if 0 < port < 65536 else 22,
                  protocol=PROTOCOL_SFTP, user=user)
    if not is_valid_host(host):
        site.supported = False
        site.notes.append(("import.fz.note.invalid_host", {"host": host}))
        return site
    proxy = settings.get("proxyjump") or settings.get("proxycommand")
    if proxy and proxy.lower() != "none":
        site.notes.append(("import.note.proxy", {"how": proxy}))
    keyfile = settings.get("identityfile", "")
    if keyfile and keyfile.lower() != "none":
        path = os.path.normpath(_expand(keyfile, alias, host, user))
        if not is_local_key_path(path):
            site.auth_method = "ask"
            site.notes.append(("import.fz.note.key_not_local", {"path": path}))
        elif not os.path.isfile(path):
            site.auth_method = "ask"
            site.notes.append(("import.note.key_missing", {"path": path}))
        elif path.lower().endswith(".ppk"):
            site.auth_method, site.putty_key_path = "key", path
            site.notes.append(("import.fz.note.ppk", {}))
        else:
            site.auth_method, site.key_path = "key", path
    else:
        site.auth_method = "ask"
        site.notes.append(("import.fz.note.ask", {}))
    return site


def read_ssh_config(path: Optional[str] = None) -> list[FzSite]:
    path = path or default_ssh_config_path()
    if os.path.getsize(path) > 4 * 1024 * 1024:
        raise ValueError("too large")
    return parse_ssh_config(path)


# ── PuTTY ────────────────────────────────────────────────────────────────────

PUTTY_SESSIONS_KEY = r"Software\SimonTatham\PuTTY\Sessions"


def _registry_sessions() -> list[tuple[str, dict]]:
    """[(key name, values)] of PuTTY's saved sessions; [] without PuTTY."""
    import winreg
    sessions = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, PUTTY_SESSIONS_KEY)
    except OSError:
        return sessions
    with root:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            values = {}
            try:
                with winreg.OpenKey(root, name) as key:
                    for value_name in ("HostName", "PortNumber", "UserName", "Protocol",
                                       "PublicKeyFile"):
                        try:
                            values[value_name] = winreg.QueryValueEx(key, value_name)[0]
                        except OSError:
                            pass
            except OSError:
                continue
            sessions.append((name, values))
    return sessions


def parse_putty_sessions(sessions: list[tuple[str, dict]]) -> list[FzSite]:
    sites = []
    for key_name, values in sessions:
        name = unquote(key_name)
        if name == "Default Settings":
            continue
        host = str(values.get("HostName") or "").strip()
        user = str(values.get("UserName") or "").strip()
        if "@" in host:                                  # "user@host" in the host field
            at_user, host = host.rsplit("@", 1)
            user = user or at_user
        try:
            port = int(values.get("PortNumber") or 22)
        except (TypeError, ValueError):
            port = 22
        protocol = str(values.get("Protocol") or "ssh").lower()
        site = FzSite(name=name, group="", host=host, port=port if 0 < port < 65536 else 22,
                      protocol=PROTOCOL_SFTP, user=user)
        if protocol != "ssh":
            site.supported = False
            site.label = protocol.capitalize()
            site.notes.append(("import.fz.note.unsupported", {"proto": protocol.capitalize()}))
            sites.append(site)
            continue
        if not host or not is_valid_host(host):
            site.supported = False
            site.notes.append(("import.fz.note.invalid_host", {"host": host}))
            sites.append(site)
            continue
        keyfile = str(values.get("PublicKeyFile") or "").strip()
        if keyfile:
            if not is_local_key_path(keyfile):
                site.auth_method = "ask"
                site.notes.append(("import.fz.note.key_not_local", {"path": keyfile}))
            else:
                site.auth_method, site.putty_key_path = "key", keyfile
                site.notes.append(("import.fz.note.ppk_passphrase" if _ppk_encrypted(keyfile)
                                   else "import.fz.note.ppk", {}))
        else:
            site.auth_method = "ask"
            site.notes.append(("import.fz.note.ask", {}))
        sites.append(site)
    return sites


def read_putty_sessions(reader: Optional[Callable[[], list[tuple[str, dict]]]] = None
                        ) -> list[FzSite]:
    return parse_putty_sessions((reader or _registry_sessions)())
