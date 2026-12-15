"""
ssh_args.py – Checks for host and user names before they become command-line
arguments of ssh.exe, plink.exe or sshfs.exe.

These clients read any argument that starts with "-" as an option: a user
name such as "-oProxyCommand=calc.exe" would run a local program. The
arguments are passed as a list (no shell). That is enough for ssh.exe and
plink.exe, but not for every program:

- sshfs.exe is a Cygwin program. Started from a Windows process, Cygwin
  parses its command line itself: a word starting with "@" is replaced by the
  contents of that file, quotes are removed, * ? [ { are glob patterns and a
  leading ~ is a home folder (is_safe_sshfs_value).
- explorer.exe splits its arguments at commas, and a "\\" path makes
  Windows log in to that host (is_valid_host).

The native-ssh launcher, which goes through cmd.exe, checks more strictly
(ssh_launcher._is_safe_ssh_identifier).
"""

from __future__ import annotations

import ipaddress

_HOST_CHARS = "._-"
_SCOPE_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_CYGWIN_SPECIAL = set("'\"*?[]{}")


def is_safe_cli_value(value: str) -> bool:
    """True for a non-empty value that cannot be taken for an option."""
    if not value or not isinstance(value, str):
        return False
    if value.startswith("-"):
        return False
    return not any(ord(c) < 32 or ord(c) == 127 for c in value)


def check_host_and_user(host: str, user: str) -> None:
    """Raise ValueError if host or user could be read as an option."""
    if not is_safe_cli_value(host):
        raise ValueError(f"Ungültiger Hostname: {host!r}")
    if not is_safe_cli_value(user):
        raise ValueError(f"Ungültiger Benutzername: {user!r}")


def is_ipv6_address(value: str) -> bool:
    """An IPv6 address, optionally with a scope ("fe80::1%eth0") of plain characters."""
    if not value or ":" not in value:
        return False
    address, sep, scope = value.partition("%")
    if sep and not (scope and all(c in _SCOPE_CHARS for c in scope)):
        return False
    try:
        ipaddress.IPv6Address(address)
    except ValueError:
        return False
    return True


def is_valid_host(host: str) -> bool:
    """
    A host name, an IPv4 address or an IPv6 address (with or without [ ]).

    Letters (international ones too), digits, ".", "-" and "_", not starting
    with "-" or ".". Everything else is refused: the host goes into command
    lines and URLs (ssh.exe, PuTTY, sshfs.exe, explorer.exe "ftp://…"), where
    a comma, "\\", "@", quote or space changes what the program does.
    """
    if not host or not isinstance(host, str) or len(host) > 253:
        return False
    if host.startswith("[") and host.endswith("]"):
        return is_ipv6_address(host[1:-1])
    if ":" in host:
        return is_ipv6_address(host)
    if host[0] in "-.":
        return False
    return all(c.isalnum() or c in _HOST_CHARS for c in host)


def is_safe_sshfs_value(value: str) -> bool:
    """
    A user or host name sshfs.exe receives as it is: no option, no "@file"
    or "~" at the start, no quote or glob character Cygwin would interpret.
    "DOMAIN\\user", "user@corp.local" and names with spaces stay allowed.
    """
    return (is_safe_cli_value(value)
            and value[0] not in "@~"
            and not any(c in _CYGWIN_SPECIAL for c in value))
