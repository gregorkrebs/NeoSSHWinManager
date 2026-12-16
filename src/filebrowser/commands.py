"""
commands.py – Shell command builders for SSH exec on Linux and Windows servers.

Linux commands are POSIX sh with every argument quoted by sh_quote, which also
holds in fish: sshd runs them through the account's login shell.
Windows commands are PowerShell scripts shipped as -EncodedCommand (UTF-16LE
Base64): that works whatever the server's default shell is (cmd.exe or
PowerShell) and needs no quoting across the SSH/cmd layers at all. Inside the
script, strings are single-quoted with '' escaping.

Also home of the URL validation for "upload from URL".
"""

from __future__ import annotations

import base64
import ntpath
import posixpath
import re
import shlex
import unicodedata
import urllib.parse
from typing import Iterable, Optional

from src.filebrowser.model import keep_both_name, rjoin, split_name, windows_remote_to_native


# ── Quoting ──────────────────────────────────────────────────────────────────

def sh_quote(value: str) -> str:
    """
    Quote one argument for the login shell of a Linux account.

    Like shlex.quote(), but a backslash goes into double quotes too. Inside
    '...' a POSIX shell takes it literally while fish reads \\' and \\\\ as
    escapes: a name with a backslash before a quote ended the string there and
    the rest of the name ran as a command. "\\\\" is one backslash in both.
    """
    if "\\" not in value:
        return shlex.quote(value)
    parts = re.split(r"(['\\]+)", value)
    quoted = []
    for i, part in enumerate(parts):
        if i % 2:
            quoted.append('"' + part.replace("\\", "\\\\") + '"')
        elif part:
            quoted.append("'" + part + "'")
    return "".join(quoted)


# PowerShell ends a single-quoted string at the ASCII apostrophe and at the
# typographic single quotes U+2018 to U+201B. Each one is doubled, as
# [CodeGeneration]::EscapeSingleQuotedStringContent does: a name like
# "x’$(...)’" from a server listing must stay one string.
_PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"


def ps_quote(value: str) -> str:
    return "'" + "".join(c + c if c in _PS_SINGLE_QUOTES else c for c in value) + "'"


def ps_encoded(script: str) -> str:
    """Wrap a PowerShell script so it runs from any Windows default shell."""
    body = "$ErrorActionPreference='Stop'\n$ProgressPreference='SilentlyContinue'\n" + script
    encoded = base64.b64encode(body.encode("utf-16-le")).decode("ascii")
    return f"powershell -NoProfile -NonInteractive -EncodedCommand {encoded}"


def native(path: str, is_windows: bool) -> str:
    return windows_remote_to_native(path) if is_windows else path


# ── Archives ─────────────────────────────────────────────────────────────────

ARCHIVE_ZIP = "zip"
ARCHIVE_TGZ = "tar.gz"

# Windows' own bsdtar by full path: a GNU tar from Git for Windows earlier in
# PATH would read "C:\..." as a remote host ("Cannot connect to C:").
_WIN_TAR = '& "$env:SystemRoot\\System32\\tar.exe"'


def archive_kind(name: str) -> Optional[str]:
    """'zip' or 'tar' for archives the browser can extract, else None."""
    low = name.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        return "tar"
    return None


def pack_command(
    is_windows: bool, directory: str, names: Iterable[str], archive_name: str, fmt: str,
    private: bool = False,
) -> str:
    """
    Pack `names` (entries of `directory`) into directory/archive_name.

    An existing archive is replaced; the caller asks first. `private` makes an
    archive only the account itself can read: the temporary one of "Download
    as archive" holds files other accounts of the server may not read.
    """
    names = list(names)
    archive = rjoin(directory, archive_name)
    if is_windows:
        if fmt == ARCHIVE_ZIP:
            items = ",".join(ps_quote(native(rjoin(directory, n), True)) for n in names)
            return ps_encoded(
                f"Compress-Archive -LiteralPath {items} "
                f"-DestinationPath {ps_quote(native(archive, True))} -Force"
            )
        args = " ".join(ps_quote("./" + n) for n in names)
        return ps_encoded(
            f"{_WIN_TAR} -czf {ps_quote(native(archive, True))} "
            f"-C {ps_quote(native(directory, True))} {args}\n"
            "if ($LASTEXITCODE) { exit $LASTEXITCODE }"
        )
    # "./name" keeps names that start with "-" from being read as options.
    args = " ".join(sh_quote("./" + n) for n in names)
    target = sh_quote("./" + archive_name)
    prefix = ("umask 077 && " if private else "") + f"cd {sh_quote(directory)} && "
    if fmt == ARCHIVE_ZIP:
        # zip adds to an existing archive (tar and Windows replace it), which
        # would bring old files back to life in it.
        return f"{prefix}rm -f {target} && zip -r -q {target} {args}"
    return f"{prefix}tar -czf {target} {args}"


def extract_command(is_windows: bool, archive_path: str, dest_dir: str,
                    own_umask: bool = False) -> str:
    """
    Unpack an archive into dest_dir. For root, tar restores the modes stored
    in the archive; `own_umask` gives the files the modes new files get
    (for archives this app packed on Windows, which knows no Unix modes).
    """
    kind = archive_kind(archive_path)
    if is_windows:
        a, d = native(archive_path, True), native(dest_dir, True)
        if kind == "zip":
            return ps_encoded(
                f"Expand-Archive -LiteralPath {ps_quote(a)} -DestinationPath {ps_quote(d)} -Force"
            )
        return ps_encoded(
            f"{_WIN_TAR} -xf {ps_quote(a)} -C {ps_quote(d)}\n"
            "if ($LASTEXITCODE) { exit $LASTEXITCODE }"
        )
    if kind == "zip":
        return f"unzip -o -q {sh_quote(archive_path)} -d {sh_quote(dest_dir)}"
    option = "--no-same-permissions " if own_umask else ""
    return f"tar {option}-xf {sh_quote(archive_path)} -C {sh_quote(dest_dir)}"


def default_archive_name(names: list[str], fmt: str) -> str:
    """Suggested name; never one of `names`, which packing would overwrite."""
    base = split_name(names[0])[0] if len(names) == 1 else "archive"
    return free_archive_name(f"{base or 'archive'}.{fmt}", names)


def free_archive_name(name: str, names: Iterable[str]) -> str:
    """`name`, or a numbered variant if it is one of the entries to pack."""
    taken = {n.casefold() for n in names}
    if name.casefold() not in taken:
        return name
    return keep_both_name(name, lambda n: n.casefold() in taken)


# ── Checksums ────────────────────────────────────────────────────────────────

def checksum_command(is_windows: bool, path: str) -> str:
    if is_windows:
        return ps_encoded(
            f"(Get-FileHash -Algorithm SHA256 -LiteralPath {ps_quote(native(path, True))}).Hash"
        )
    q = sh_quote(path)
    return f"sha256sum {q} 2>/dev/null || shasum -a 256 {q}"


def parse_checksum(output: str) -> Optional[str]:
    m = re.search(r"\b([0-9a-fA-F]{64})\b", output or "")
    return m.group(1).lower() if m else None


# ── Server-side copy ─────────────────────────────────────────────────────────

def duplicate_command(is_windows: bool, src: str, dst: str) -> str:
    if is_windows:
        return ps_encoded(
            f"Copy-Item -LiteralPath {ps_quote(native(src, True))} "
            f"-Destination {ps_quote(native(dst, True))} -Recurse"
        )
    return f"cp -a {sh_quote(src)} {sh_quote(dst)}"


# ── Terminal ─────────────────────────────────────────────────────────────────

# Characters PowerShell interprets inside "…": $ and the backtick, plus the
# typographic double quotes it treats like ".
_PS_DOUBLE_QUOTE_SPECIAL = "$`\u201c\u201d\u201e"


def _is_control(c: str) -> bool:
    """C0/C1 control characters and DEL (Unicode category Cc)."""
    return unicodedata.category(c) == "Cc"


def terminal_cd_input(is_windows: bool, path: str) -> str:
    """
    Keystrokes that put a fresh interactive shell into `path`.

    On Windows the lines work in cmd.exe and PowerShell alike: "E:" switches
    the drive in both, cd changes the folder, cls clears the screen.

    The line is typed into a terminal, not run as a command: the terminal's
    line editing acts on control characters before the shell sees the line
    (Ctrl-U erases it, CR runs it). Quoting cannot protect against that, so a
    folder whose path holds a control character is replaced by its nearest
    ancestor without one.
    """
    if is_windows:
        target = native(path, True)
        # The line has to work in cmd.exe and PowerShell alike, so the path
        # goes in double quotes. PowerShell evaluates $(…), $var and
        # `-escapes there and also ends the string at typographic double
        # quotes — a folder named "$(…)" would run code. No quoting is safe
        # in both shells, so such a folder is replaced by its nearest
        # ancestor that needs none.
        while any(c in _PS_DOUBLE_QUOTE_SPECIAL or _is_control(c) for c in target):
            parent = ntpath.dirname(target.rstrip("\\"))
            if not parent or parent == target:
                target = ""
                break
            target = parent
        drive = target[:2] if re.match(r"^[A-Za-z]:", target) else ""
        lines = ([drive] if drive else []) + ([f'cd "{target}"'] if target else []) + ["cls"]
        return "".join(line + "\r" for line in lines)
    target = path
    while any(_is_control(c) for c in target):
        parent = posixpath.dirname(target.rstrip("/")) or "/"
        if parent == target:
            target = ""
            break
        target = parent
    return f"cd {sh_quote(target)} && clear\r" if target else "clear\r"


# ── Fetch from URL ───────────────────────────────────────────────────────────

class UrlError(ValueError):
    """The URL is not an http(s) address the browser may fetch."""


def validate_url(url: str) -> str:
    """
    Return the cleaned URL or raise UrlError.

    Only http and https: file:// would let the dialog read arbitrary local
    files, and other schemes are not what "download from the web" means.
    """
    url = (url or "").strip()
    if not url or len(url) > 4096:
        raise UrlError("empty or too long")
    if any(ord(c) < 32 or c.isspace() for c in url):
        raise UrlError("contains whitespace or control characters")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise UrlError("only http and https are supported")
    if not parsed.netloc or not parsed.hostname:
        raise UrlError("no host")
    return url


_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str) -> str:
    name = _INVALID_NAME_CHARS.sub("_", name or "").strip().strip(".")
    return name[:200] or "download"


def filename_from_url(url: str, content_disposition: Optional[str] = None) -> str:
    """File name from a Content-Disposition header, else from the URL path."""
    if content_disposition:
        m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", content_disposition, re.I)
        if m:
            return sanitize_filename(urllib.parse.unquote(m.group(1).strip().strip('"')))
        m = re.search(r'filename\s*=\s*"?([^";]+)"?', content_disposition, re.I)
        if m:
            return sanitize_filename(m.group(1).strip())
    path = urllib.parse.urlsplit(url).path
    last = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1]) if path else ""
    return sanitize_filename(last)


def fetch_url_command(is_windows: bool, url: str, dest: str) -> str:
    """Let the server download `url` to `dest` itself (curl, wget or PowerShell)."""
    url = validate_url(url)
    if is_windows:
        return ps_encoded(
            "[Net.ServicePointManager]::SecurityProtocol = "
            "[Net.SecurityProtocolType]::Tls12 -bor [Net.ServicePointManager]::SecurityProtocol\n"
            f"Invoke-WebRequest -UseBasicParsing -Uri {ps_quote(url)} "
            f"-OutFile {ps_quote(native(dest, True))}"
        )
    # validate_url guarantees the URL starts with http(s)://, so it can never
    # be taken for an option.
    u, d = sh_quote(url), sh_quote(dest)
    return (
        "if command -v curl >/dev/null 2>&1; then "
        f"curl -fsSL --retry 2 -o {d} {u}; "
        "elif command -v wget >/dev/null 2>&1; then "
        f"wget -q -O {d} {u}; "
        "else echo 'neither curl nor wget is installed' >&2; exit 127; fi"
    )
