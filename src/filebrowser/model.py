"""
model.py – Pure data and decision logic of the file browser (no Qt, no I/O).

Everything here is deterministic and unit-tested: file entries, path helpers
for remote (POSIX / Windows OpenSSH) and local paths, "keep both" naming,
conflict policies and the directory-sync comparison.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import stat as stat_mod
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional


# ── Entries ──────────────────────────────────────────────────────────────────

@dataclass
class FileEntry:
    """One file or directory, remote or local."""

    name: str
    path: str
    is_dir: bool
    size: int = 0
    mtime: float = 0.0
    mode: int = 0               # full st_mode (type + permission bits), 0 if unknown
    owner: str = ""
    group: str = ""
    is_link: bool = False
    is_up: bool = False         # the "..." row of a listing (path = the parent folder)
    mtime_precision: float = 0.0  # seconds mtime may be off (FTP LIST: minute or day)

    @property
    def permissions(self) -> str:
        """ls-style permission string, "" when the server did not report any."""
        if not self.mode:
            return ""
        return stat_mod.filemode(self.mode)

    @property
    def perm_bits(self) -> int:
        return self.mode & 0o7777

    @property
    def extension(self) -> str:
        return file_extension(self.name)

    @classmethod
    def from_sftp_attr(cls, attr, directory: str) -> "FileEntry":
        """Build from a paramiko SFTPAttributes (as returned by listdir_attr)."""
        mode = attr.st_mode or 0
        owner, group = _owner_group_from_longname(getattr(attr, "longname", None))
        if not owner and attr.st_uid is not None:
            owner = str(attr.st_uid)
        if not group and attr.st_gid is not None:
            group = str(attr.st_gid)
        return cls(
            name=attr.filename,
            path=rjoin(directory, attr.filename),
            is_dir=stat_mod.S_ISDIR(mode),
            size=int(attr.st_size or 0),
            mtime=float(attr.st_mtime or 0),
            mode=mode,
            owner=owner,
            group=group,
            is_link=stat_mod.S_ISLNK(mode),
        )


def _owner_group_from_longname(longname: Optional[str]) -> tuple[str, str]:
    """OpenSSH's longname looks like 'drwxr-xr-x 2 alice staff 4096 Jan 1 x'."""
    if not longname:
        return "", ""
    parts = longname.split()
    if len(parts) >= 4 and re.match(r"^[bcdlps\-][rwxsStT\-]{9}", parts[0]):
        return parts[2], parts[3]
    return "", ""


_DOUBLE_EXTENSIONS = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz")


def split_name(name: str) -> tuple[str, str]:
    """('archive', '.tar.gz'), ('photo', '.jpg'), ('.bashrc', ''), ('README', '')."""
    low = name.lower()
    for ext in _DOUBLE_EXTENSIONS:
        if low.endswith(ext) and len(name) > len(ext):
            return name[: -len(ext)], name[-len(ext):]
    stem, ext = posixpath.splitext(name)
    return stem, ext


def file_extension(name: str) -> str:
    """Lower-case extension without dot ('tar.gz', 'jpg', '' for none)."""
    return split_name(name)[1].lstrip(".").lower()


def _natural_key(text: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text.lower())]


def sort_entries(entries: Iterable[FileEntry]) -> list[FileEntry]:
    """Directories first, then natural, case-insensitive order ('f2' < 'f10')."""
    return sorted(entries, key=lambda e: (not e.is_dir, _natural_key(e.name)))


def is_hidden(entry: FileEntry) -> bool:
    return entry.name.startswith(".")


# ── Remote paths (always forward slashes) ────────────────────────────────────

def rjoin(directory: str, name: str) -> str:
    directory = directory or "/"
    return directory.rstrip("/") + "/" + name if directory != "/" else "/" + name


def rparent(path: str) -> str:
    """'/a/b' -> '/a', '/a' -> '/', '/C:/x' -> '/C:', '/C:' -> '/'."""
    path = (path or "/").rstrip("/") or "/"
    if path == "/":
        return "/"
    return path.rsplit("/", 1)[0] or "/"


def rname(path: str) -> str:
    path = (path or "/").rstrip("/")
    return path.rsplit("/", 1)[-1] if path else "/"


def rparts(path: str) -> list[tuple[str, str]]:
    """Breadcrumb segments [(label, full_path)], starting with ('/', '/')."""
    out = [("/", "/")]
    current = ""
    for part in (path or "/").strip("/").split("/"):
        if not part:
            continue
        current += "/" + part
        out.append((part, current))
    return out


def rrelative(path: str, base: str) -> str:
    """Path of `path` below `base`, with forward slashes ('' if equal)."""
    base = base.rstrip("/") or "/"
    if path == base:
        return ""
    prefix = base if base.endswith("/") else base + "/"
    return path[len(prefix):] if path.startswith(prefix) else path


def windows_remote_to_native(path: str) -> str:
    """'/C:/Users/x' -> 'C:\\Users\\x' (Windows OpenSSH SFTP path to Win32)."""
    p = (path or "").lstrip("/")
    if re.match(r"^[A-Za-z]:", p):
        native = p.replace("/", "\\")
        return native if len(native) > 2 else native + "\\"
    return (path or "").replace("/", "\\")


# ── Local paths ("" is the virtual root listing the drives) ──────────────────

class UnsafeNameError(ValueError):
    """A remote name that cannot be used as one local path component."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def is_safe_local_name(name: str) -> bool:
    """
    True if a name from the server is one plain local path component.

    A hostile or compromised server can list names such as
    "..\\..\\AppData\\…\\Startup\\x.bat" (a valid POSIX file name, a path
    traversal on Windows) or "C:\\x". Rejected: separators of either kind,
    drive or stream colons, control characters, and names made only of dots
    and spaces (Windows strips those to "." or "..").
    """
    if not name or name.strip(". ") == "":
        return False
    if any(c in "/\\:" or ord(c) < 32 for c in name):
        return False
    # Device names: "nul", "con.txt" or "COM1" open the device, not a file
    # (a download reported "done" and nothing was saved, COM1 could hang).
    return name.split(".")[0].rstrip(" ").lower() not in _DEVICE_NAMES


_DEVICE_NAMES = frozenset(
    ["con", "prn", "aux", "nul", "conin$", "conout$"]
    + [f"{dev}{n}" for dev in ("com", "lpt") for n in "123456789\u00b9\u00b2\u00b3"]
)


def local_child(directory: str, name: str) -> str:
    """os.path.join(directory, name) for a remote name; UnsafeNameError if unsafe."""
    if not is_safe_local_name(name):
        raise UnsafeNameError(name)
    return os.path.join(directory, name)


def local_relative(directory: str, rel: str) -> str:
    """directory joined with the "/"-separated remote relative path rel."""
    path = directory
    for part in rel.split("/"):
        path = local_child(path, part)
    return path


# File types Windows runs (or imports, installs, follows) instead of showing.
_RUNS_ON_OPEN = frozenset((
    "exe com scr pif bat cmd js jse vbs vbe wsf wsh wsc sct hta msi msp msix appx "
    "msixbundle appxbundle appinstaller application appref-ms gadget msc cpl reg lnk "
    "url website scf chm jar jnlp py pyw pyz pyzw pyc pyo sh ps1 settingcontent-ms library-ms "
    "searchconnector-ms rdp theme themepack deskthemepack diagcab xll"
).split())


def mark_from_internet(path: str) -> None:
    """
    Give a file from a server the Mark of the Web (Zone.Identifier, Internet
    zone), as a browser does for downloads: Windows then shows SmartScreen
    for programs, Office opens documents in Protected View and blocks their
    macros. Used for files opened from the file browser; files on a disk
    without streams (FAT) stay as they are.

    abspath: Windows drops dots and spaces at the end of a file name, but not
    in front of ":Zone.Identifier". For "x.docm." the mark went to a second,
    empty file and x.docm itself stayed unmarked.
    """
    path = os.path.abspath(path)
    try:
        with open(path + ":Zone.Identifier", "w", encoding="ascii", newline="") as f:
            f.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        pass

# Interpreters: whatever file they are given, they run it. A file of any
# type that Windows opens with one of them is a program, also when the type
# is not in _RUNS_ON_OPEN (.pyc and .pyo go to py.exe, which also runs plain
# source saved under these names; .rb, .pl, .ahk with Ruby, Perl, AutoHotkey).
_INTERPRETERS = frozenset((
    "wscript cscript mshta cmd powershell pwsh python pythonw py pyw java javaw javaws "
    "node deno bun sh bash git-bash wsl perl wperl ruby rubyw php php-win php-cgi lua wlua "
    "tclsh wish autoit3 autoit3_x64 regedit regsvr32 msiexec"
).split())

# Programs that run, install or follow a file of the types in _RUNS_ON_OPEN.
# Any other program assigned to .js, .py, ... is taken for an editor. Explorer
# and rundll32 only count there: they also open archives and pictures.
_SCRIPT_HOSTS = _INTERPRETERS | frozenset("rundll32 mmc control hh explorer".split())


def _is_one_of(program: str, hosts: frozenset) -> bool:
    """program ("python3.12.exe") is one of hosts, version numbers aside."""
    name = program[:-4] if program.endswith(".exe") else program
    if name.startswith("autohotkey"):          # AutoHotkey64, AutoHotkeyU64, AutoHotkeyUX
        return True
    return name in hosts or re.sub(r"[\d.]+t?$", "", name) in hosts


def _associated_program(extension: str) -> str:
    """Path of the program Windows opens files of this type with ("" if unknown)."""
    try:
        import ctypes
        from ctypes import wintypes
        ASSOCF_NONE, ASSOCSTR_EXECUTABLE = 0, 2
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        result = ctypes.windll.shlwapi.AssocQueryStringW(
            ASSOCF_NONE, ASSOCSTR_EXECUTABLE, f".{extension}", None, buf, ctypes.byref(size))
        return buf.value if result == 0 else ""
    except Exception:
        return ""


def runs_on_open(name: str, program_for: Callable[[str], str] = _associated_program) -> bool:
    """
    True if Windows runs a file of this name when it is opened with its
    default program. SSH users open .js, .bat or .py files to read them;
    Windows Script Host, cmd or Python would execute them. False when the user
    has assigned an editor to the type.

    Trailing dots and spaces do not count, Windows drops them ("x.bat. ").

    Every type is checked against the program Windows assigns, not only the
    listed ones: up to 1.8.0 a .pyc or .pyo from a server opened in py.exe
    without a warning.
    """
    _stem, dot, ext = name.rstrip(". ").lower().rpartition(".")
    if not dot:
        return False
    listed = ext in _RUNS_ON_OPEN or f".{ext}" in os.environ.get("PATHEXT", "").lower().split(";")
    program = ntpath.basename(program_for(ext)).lower()
    if not program.endswith(".exe"):
        return listed                  # the file itself is the program ("%1"), or unknown
    return _is_one_of(program, _SCRIPT_HOSTS if listed else _INTERPRETERS)


def is_batch_file(program: str) -> bool:
    return (program or "").rstrip(". ").lower().endswith((".bat", ".cmd"))


def is_safe_batch_argument(path: str) -> bool:
    """
    False if cmd.exe would interpret characters of this path. Windows starts
    batch files through cmd.exe, which reads the arguments again: a file
    named "a&b&.txt" would run b.
    """
    return not any(c in '&|<>^%!"' or ord(c) < 32 for c in path)


def lparent(path: str) -> str:
    """'C:\\a\\b' -> 'C:\\a', 'C:\\' -> '' (drive list)."""
    if not path:
        return ""
    drive, rest = ntpath.splitdrive(path)
    if rest.strip("\\/") == "":
        return ""
    return ntpath.dirname(path.rstrip("\\/")) or (drive + "\\")


def lparts(path: str) -> list[tuple[str, str]]:
    """Breadcrumb segments for a local path; the first is the drive list."""
    out = [("⌂", "")]
    if not path:
        return out
    drive, rest = ntpath.splitdrive(path)
    current = drive + "\\"
    out.append((drive + "\\", current))
    for part in rest.strip("\\/").replace("/", "\\").split("\\"):
        if not part:
            continue
        current = ntpath.join(current, part)
        out.append((part, current))
    return out


# ── Path comparison (drop targets, moves, undo) ──────────────────────────────

def _norm(path: str, local: bool) -> str:
    if local:
        return (path or "").replace("/", "\\").rstrip("\\").lower()
    return (path or "/").rstrip("/") or "/"


def same_path(a: str, b: str, local: bool) -> bool:
    """Equal paths; local (Windows) paths compare case-insensitively."""
    return _norm(a, local) == _norm(b, local)


def path_within(path: str, base: str, local: bool) -> bool:
    """True when `path` is `base` itself or lies somewhere below it."""
    p, b = _norm(path, local), _norm(base, local)
    if p == b or (not local and b == "/") or (local and not b):
        return True
    return p.startswith(b + ("\\" if local else "/"))


def rebase_path(path: str, old_base: str, new_base: str, local: bool) -> Optional[str]:
    """Where `path` ended up after `old_base` was moved to `new_base` (None: unaffected)."""
    if _norm(old_base, local) in ("/", "") or not path_within(path, old_base, local):
        return None                              # roots never move
    sep = "\\" if local else "/"
    rest = path.rstrip(sep)[len(old_base.rstrip(sep)):]
    return new_base.rstrip(sep) + rest if rest else new_base


# ── "Keep both" naming ───────────────────────────────────────────────────────

def keep_both_name(name: str, exists: Callable[[str], bool]) -> str:
    """First free 'name_1.ext', 'name_2.ext', … according to `exists`."""
    stem, ext = split_name(name)
    n = 1
    while True:
        candidate = f"{stem}_{n}{ext}"
        if not exists(candidate):
            return candidate
        n += 1


# ── Conflicts ────────────────────────────────────────────────────────────────

OVERWRITE = "overwrite"
SKIP = "skip"
KEEP_BOTH = "keep_both"
RESUME = "resume"
CANCEL = "cancel"

# Policies selectable in the settings (what to do without asking).
POLICY_ASK = "ask"
POLICY_OVERWRITE = "overwrite"
POLICY_SKIP = "skip"
POLICY_KEEP_BOTH = "keep_both"
POLICY_NEWER = "newer"
POLICIES = (POLICY_ASK, POLICY_OVERWRITE, POLICY_NEWER, POLICY_SKIP, POLICY_KEEP_BOTH)

MTIME_TOLERANCE = 2.0   # seconds; FTP and FAT only keep 1–2 s resolution


@dataclass
class ConflictInfo:
    """A transfer whose target already exists."""

    source: FileEntry
    target: FileEntry
    direction: str                      # "up" | "down" | "url"
    batch: int = 0

    @property
    def can_resume(self) -> bool:
        return (
            not self.source.is_dir and not self.target.is_dir
            and 0 < self.target.size < self.source.size
        )


def auto_decision(policy: str, info: ConflictInfo) -> Optional[str]:
    """Decision a policy takes without asking, or None to ask the user."""
    if policy == POLICY_OVERWRITE:
        return OVERWRITE
    if policy == POLICY_SKIP:
        return SKIP
    if policy == POLICY_KEEP_BOTH:
        return KEEP_BOTH
    if policy == POLICY_NEWER:
        newer = info.source.mtime > info.target.mtime + MTIME_TOLERANCE
        return OVERWRITE if newer else SKIP
    return None


# ── Directory sync ───────────────────────────────────────────────────────────

SYNC_UPLOAD = "upload"           # local → remote
SYNC_DOWNLOAD = "download"       # remote → local
SYNC_BOTH = "both"               # newer side wins

ACT_UPLOAD = "upload"
ACT_DOWNLOAD = "download"
ACT_DELETE_REMOTE = "delete_remote"
ACT_DELETE_LOCAL = "delete_local"
ACT_NONE = "none"                # only shown: a folder the sync leaves alone


@dataclass
class SyncItem:
    rel: str                                  # path relative to both roots, '/'-separated
    action: str
    reason: str                               # "only_local", "newer_local", "size", …
    local: Optional[FileEntry] = None
    remote: Optional[FileEntry] = None
    selected: bool = True

    @property
    def size(self) -> int:
        src = self.local if self.action == ACT_UPLOAD else self.remote
        return src.size if src else 0


@dataclass
class SyncSide:
    """Flat snapshot of one tree: files and directories by relative path."""

    files: dict[str, FileEntry] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)
    links: set[str] = field(default_factory=set)      # links/junctions to folders, not entered


def _link_above(rel: str, links: dict[str, str]) -> Optional[str]:
    """The link (by its case-folded path) that `rel` is or lies below."""
    parts = rel.casefold().split("/")
    for n in range(1, len(parts) + 1):
        found = links.get("/".join(parts[:n]))
        if found is not None:
            return found
    return None


def compare_trees(
    local: SyncSide,
    remote: SyncSide,
    direction: str,
    delete_extra: bool = False,
    tolerance: float = MTIME_TOLERANCE,
) -> list[SyncItem]:
    """
    Work out what a sync has to do.

    One-way sync copies files missing on the target, files whose size differs
    and files that are newer on the source; with delete_extra it also removes
    target files that no longer exist on the source (mirror). Two-way sync
    copies missing files both ways and lets the newer side win on conflicts;
    it never deletes.

    A folder that is a link or junction on either side was not entered, so its
    files seem to be missing there. They are not: a mirror would delete them on
    the other side, and a copy would write through the link into a folder
    outside the tree. Everything below it is left alone; one row per link
    (ACT_NONE, not ticked) says so when the other side has files there.
    """
    items: list[SyncItem] = []
    links = {rel.casefold(): rel for rel in (*local.links, *remote.links)}
    if links:
        skipped: set[str] = set()

        def without_links(files: dict[str, FileEntry]) -> dict[str, FileEntry]:
            kept = {}
            for rel, entry in files.items():
                link = _link_above(rel, links)
                if link is None:
                    kept[rel] = entry
                else:
                    skipped.add(link)
            return kept

        local = SyncSide(without_links(local.files), local.dirs, local.links)
        remote = SyncSide(without_links(remote.files), remote.dirs, remote.links)
        items += [SyncItem(rel, ACT_NONE, "link", selected=False)
                  for rel in sorted(skipped, key=_natural_key)]
    # The local side (Windows) does not tell "Readme.md" from "README.md":
    # files are matched by their case-folded path. The remote spelling is
    # used for both sides, Windows finds the local file by it.
    local_by_key: dict[str, list[str]] = {}
    remote_by_key: dict[str, list[str]] = {}
    for rel in local.files:
        local_by_key.setdefault(rel.casefold(), []).append(rel)
    for rel in remote.files:
        remote_by_key.setdefault(rel.casefold(), []).append(rel)
    pairs: list[tuple[str, Optional[FileEntry], Optional[FileEntry]]] = []
    for key in set(local_by_key) | set(remote_by_key):
        lrels, rrels = local_by_key.get(key, []), remote_by_key.get(key, [])
        if len(lrels) > 1 or len(rrels) > 1:
            # Names that differ only in case on the server: they cannot both
            # exist on this PC. Shown, not ticked; never deleted.
            for rel in rrels:
                lf = local.files.get(lrels[0]) if lrels else None
                if direction != SYNC_UPLOAD:
                    items.append(SyncItem(rel, ACT_DOWNLOAD, "case_clash", lf, remote.files[rel],
                                          selected=False))
            continue
        lrel, rrel = (lrels or [None])[0], (rrels or [None])[0]
        pairs.append((rrel or lrel, local.files.get(lrel) if lrel else None,
                      remote.files.get(rrel) if rrel else None))
    for rel, lf, rf in sorted(pairs, key=lambda p: _natural_key(p[0])):
        if lf and not rf:
            if direction in (SYNC_UPLOAD, SYNC_BOTH):
                items.append(SyncItem(rel, ACT_UPLOAD, "only_local", lf, None))
            elif delete_extra:
                items.append(SyncItem(rel, ACT_DELETE_LOCAL, "only_local", lf, None))
            continue
        if rf and not lf:
            if direction in (SYNC_DOWNLOAD, SYNC_BOTH):
                items.append(SyncItem(rel, ACT_DOWNLOAD, "only_remote", None, rf))
            elif delete_extra:
                items.append(SyncItem(rel, ACT_DELETE_REMOTE, "only_remote", None, rf))
            continue

        assert lf and rf
        # FTP LIST shows minutes, or only the day for older files: within that
        # margin neither side is newer.
        margin = max(tolerance, lf.mtime_precision, rf.mtime_precision)
        local_newer = lf.mtime > rf.mtime + margin
        remote_newer = rf.mtime > lf.mtime + margin
        size_differs = lf.size != rf.size
        if not size_differs and not local_newer and not remote_newer:
            continue

        if direction == SYNC_UPLOAD:
            if size_differs or local_newer:
                reason = "newer_local" if local_newer else "size"
                items.append(SyncItem(rel, ACT_UPLOAD, reason, lf, rf))
        elif direction == SYNC_DOWNLOAD:
            if size_differs or remote_newer:
                reason = "newer_remote" if remote_newer else "size"
                items.append(SyncItem(rel, ACT_DOWNLOAD, reason, lf, rf))
        else:
            if not (lf.mtime and rf.mtime):
                # A side whose time is unknown (0: the server sent none or one
                # that could not be read) is not "older": no safe winner.
                pass
            elif local_newer:
                items.append(SyncItem(rel, ACT_UPLOAD, "newer_local", lf, rf))
            elif remote_newer:
                items.append(SyncItem(rel, ACT_DOWNLOAD, "newer_remote", lf, rf))
            # Same age but different size: no safe winner, leave it alone.
    return items


# ── Formatting ───────────────────────────────────────────────────────────────

def fmt_size(size: float) -> str:
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def fmt_speed(bytes_per_s: float) -> str:
    return f"{fmt_size(bytes_per_s)}/s" if bytes_per_s > 0 else "—"


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds == float("inf"):
        return "—"
    seconds = int(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_octal_mode(text: str) -> Optional[int]:
    """'755' / '0644' -> int, None if not a valid permission value."""
    text = (text or "").strip()
    if not re.fullmatch(r"0?[0-7]{3,4}", text):
        return None
    return int(text, 8)
