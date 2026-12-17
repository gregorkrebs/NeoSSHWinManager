# sshfs_controller.py - Mount/unmount SSH drives using sshfs-win.
#
# Direkter WinFsp-Mount (kein Netzlaufwerk!):
#   - sshfs.exe mountet via WinFsp als lokales FUSE-Laufwerk
#   - WNetGetConnection() gibt None zurück (kein Netzlaufwerk)
#   - WNetCancelConnection2() schlägt fehl (Fehler 2250 = not connected)
#   - Unmount: sshfs.exe-Prozess für diesen Buchstaben finden und beenden
#   - Label: -ovolname=NAME setzt den Namen direkt via WinFsp

import subprocess
import os
import re
import sys
import shutil
import tempfile
import time
import ctypes
import threading
import psutil
from src.utils.system_programs import current_session_id, system_program
from ctypes import wintypes
from dataclasses import dataclass
from src.config import Connection
from src.remote_os import detect_remote_os
from src.remote_path import looks_like_windows_path, normalize_remote_input
from src.ssh_args import CYGWIN_SPECIAL, is_safe_sshfs_value, is_valid_host
from src.ssh_identities import default_identity_files
from src.ui.host_key_utils import confirm_host_key, default_known_hosts, openssh_config_path
from src.utils.secure_memory import SecureBytes

SSHFS_EXE_PATHS = [
    r"C:\Program Files\SSHFS-Win\bin\sshfs.exe",
    r"C:\Program Files (x86)\SSHFS-Win\bin\sshfs.exe",
]
WINFSP_DLL_PATHS = [
    r"C:\Program Files\WinFsp",
    r"C:\Program Files (x86)\WinFsp",
]
# Older drivers let a program with an ordinary account gain system rights:
# CVE-2026-3006 (up to 2.1.25156) and CVE-2026-7162 (up to 2.2.26112).
WINFSP_SAFE_VERSION = (2, 2, 26183)


@dataclass
class MountResult:
    success: bool
    message: str
    # Machine-readable reason for a failure the UI handles itself:
    # "drive_in_use" = the drive letter is already taken;
    # "auth_failed" = the server refused the login, or the key is missing;
    # "sftp_unavailable" = logged in, but the server did not start SFTP
    # (message then explains it, with the server's own notice);
    # "prereq_missing" = WinFsp or SSHFS-Win is not installed.
    code: str = ""


def _sshfs_log_path(letter: str) -> str:
    """Where sshfs.exe writes its error output for drive *letter* (overwritten per mount)."""
    folder = os.path.join(tempfile.gettempdir(), "NeoSSHWinManager")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"sshfs-{letter.upper()}.log")


def _sshfs_error_output(path: str, max_lines: int = 6) -> str:
    """
    What sshfs.exe wrote before it gave up, for the error dialog: the last
    lines, and the first one too when there are more (ssh's "WARNING: REMOTE
    HOST IDENTIFICATION HAS CHANGED!" headline), without ssh's @-frame.
    """
    try:
        with open(path, "rb") as f:
            text = f.read()[-4000:].decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line.strip().strip("@").strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > max_lines:
        lines = [lines[0], "..."] + lines[-(max_lines - 2):]
    return "\n".join(lines)


# What sshfs says when ssh logged in but the SFTP channel ended at once.
_SSHFS_DISCONNECTED = "remote host has disconnected"


def _sftp_unavailable(conn: Connection):
    """
    sshfs only says "remote host has disconnected" when the server logs the
    user in and then ends SFTP (a forced command such as cloud-init's "Please
    login as the user ...", a web host without SSH access). Log in once more
    with paramiko to learn why: returns the SftpUnavailable error, which
    carries the server's notice, or None.
    """
    from src.sftp_client import SftpClient, SftpUnavailable
    client = SftpClient()
    try:
        client.connect(conn)
    except SftpUnavailable as e:
        return e
    except Exception:
        return None
    finally:
        client.disconnect()
    return None


def _find_sshfs_exe() -> str | None:
    for p in SSHFS_EXE_PATHS:
        if os.path.exists(p):
            return p
    return shutil.which("sshfs")


def _is_safe_label(label: str) -> bool:
    """
    Validate label to prevent command injection.
    """
    if not label or not isinstance(label, str):
        return False
    # SECURITY FIX: Only allow alphanumeric, spaces, hyphens, underscores, dots
    # Reject all shell metacharacters and dangerous characters
    allowed = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -_.')
    dangerous = set(';|&`$(){}[]<>!*\\"\'\n\r\t')
    if any(c in dangerous for c in label):
        return False
    return all(c in allowed for c in label)


def _is_safe_remote_path(path: str) -> bool:
    """
    A remote folder sshfs.exe receives as it is: no ".." component, no control
    character, no backslash and nothing Cygwin reads in its command line
    (quotes and * ? [ ] { }).

    The path never reaches a shell: sshfs.exe is started with an argument
    list and opens the folder over SFTP. "&", "(", ")", "!", "$", ";" and the
    like are ordinary characters in folder names ("R&D", "Clients (old)").
    """
    if not path or not isinstance(path, str):
        return True  # Empty path is OK (defaults to /)
    if ".." in path.split("/"):
        return False
    return not any(c == "\\" or c in CYGWIN_SPECIAL or ord(c) < 32 or ord(c) == 127
                   for c in path)


def _ssh_host_key_check_option() -> str:
    """
    sshfs only talks to hosts whose key is in known_hosts. _mount_direct()
    checks the key first and asks the user about an unknown one, so nothing
    is ever trusted silently.
    """
    return "StrictHostKeyChecking=yes"


def _sshfs_opt(name: str, value: str) -> str:
    """
    One "-oName=value" argument for sshfs.exe with the commas escaped.

    sshfs parses -o like FUSE: a comma separates options, so
    "-oPreferredAuthentications=publickey,password" reached ssh as
    "PreferredAuthentications=publickey" and the password was never tried.
    A backslash escapes the comma (and sshfs drops it), so ssh gets the whole
    list. Paths come through openssh_config_path(): forward slashes, so no
    other backslash is left, and in quotes when they contain a space.
    """
    escaped = value.replace(",", "\\,")
    return f"-o{name}={escaped}"


def _cygwin_command(cmd: list[str], env: dict) -> list[str]:
    """
    The sshfs command line in a form Cygwin reads correctly; may add to env.

    Started from a Windows process, Cygwin leaves the quotes around an
    argument to its wildcard expansion, and that gives up on letters outside
    ASCII: "user@host:/Büro 2" kept its quotes, so ssh logged in as '"user',
    and with a Windows user folder like "C:\\Users\\Jörg Müller" nothing could
    be mounted at all. Without the expansion (CYGWIN=noglob) the outer quotes
    are removed, but a quote inside an argument can no longer be written:
    quoted paths go through an environment variable, which ssh reads as
    ${NAME}. Only used when needed, as that takes OpenSSH 8.4 or newer.
    """
    if not any(not arg.isascii() and any(c in ' \t"' for c in arg) for arg in cmd):
        return cmd
    env["CYGWIN"] = f"{env.get('CYGWIN', '')} noglob".strip()
    result = []
    for arg in cmd:
        quoted = re.fullmatch(r'(-o\w+=)"([^"]*)"', arg)
        if quoted:
            name = f"NEOSSH_PATH_{len(result)}"
            env[name] = quoted[2].replace("\\,", ",")        # see _sshfs_opt()
            arg = f"{quoted[1]}${{{name}}}"
        result.append(arg)
    return result


def _redact_remote(cmd: list[str], remote: str) -> str:
    """The sshfs command line for the log, without user, host and path."""
    return " ".join("<remote>" if a == remote else a for a in cmd)


def _sshfs_network_connections() -> list[str]:
    """
    'net use' connections that belong to SSHFS-Win (\\\\sshfs…), by local
    name (drive letter) or, for connections without one, by remote name.
    """
    import win32netcon
    import win32wnet
    names = []
    handle = win32wnet.WNetOpenEnum(win32netcon.RESOURCE_CONNECTED,
                                    win32netcon.RESOURCETYPE_DISK, 0, None)
    try:
        while True:
            items = win32wnet.WNetEnumResource(handle, 64)
            if not items:
                break
            for res in items:
                remote = res.lpRemoteName or ""
                if remote.lower().startswith("\\\\sshfs"):
                    names.append(res.lpLocalName or remote)
    finally:
        win32wnet.WNetCloseEnum(handle)
    return names


def _has_winfsp() -> bool:
    return any(os.path.isdir(p) for p in WINFSP_DLL_PATHS)


def winfsp_version() -> tuple[int, int, int] | None:
    """The installed WinFsp version, e.g. (2, 1, 25156); None if it cannot be read."""
    import win32api
    for folder in WINFSP_DLL_PATHS:
        for name in ("winfsp-x64.dll", "winfsp-a64.dll", "winfsp-x86.dll"):
            path = os.path.join(folder, "bin", name)
            if not os.path.isfile(path):
                continue
            try:
                info = win32api.GetFileVersionInfo(path, "\\")
            except Exception:
                continue
            high, low = info["FileVersionMS"], info["FileVersionLS"]
            return high >> 16, high & 0xFFFF, low >> 16
    return None


def outdated_winfsp() -> str:
    """The installed version as text if it has the holes fixed in 2.2, else ""."""
    version = winfsp_version()
    if version is None or version >= WINFSP_SAFE_VERSION:
        return ""
    return ".".join(str(n) for n in version)


def _drive_letter_in_use(drive_letter: str) -> bool:
    letter = drive_letter.strip("\\").upper()
    if not letter.endswith(":"):
        letter += ":"
    idx = ord(letter[0]) - ord('A')
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    return bool(bitmask & (1 << idx))


def _drive_root_definitely_absent(drive_letter: str) -> bool:
    """Return True only when Windows reports the definitive no-root state."""
    letter = drive_letter.rstrip("\\/").rstrip(":").upper()
    if len(letter) != 1 or letter not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        return False
    try:
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(
            ctypes.c_wchar_p(f"{letter}:\\")
        )
    except (AttributeError, OSError):
        return False
    return drive_type == 1  # DRIVE_NO_ROOT_DIR


def _find_sshfs_pid_for_drive(drive_letter: str) -> int | None:
    """
    Findet die PID des sshfs.exe-Prozesses der diesen Laufwerksbuchstaben mounted.
    Sucht in der CommandLine nach dem Buchstaben (z.B. 'F:').
    """
    # SECURITY FIX: Validate drive letter to prevent command injection.
    letter = drive_letter.rstrip("\\/").rstrip(":").upper()
    if len(letter) != 1 or letter not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        return None
    target_arg = f"{letter}:"
    try:
        me = psutil.Process().username()
    except (psutil.Error, OSError):
        me = None

    try:
        for proc in psutil.process_iter(["pid", "name", "cmdline", "username"]):
            try:
                if (proc.info.get("name") or "").lower() != "sshfs.exe":
                    continue
                # Drive letters are per logon: a process of another account
                # (visible when running as administrator) is not this drive.
                owner = proc.info.get("username")
                if me and owner and owner != me:
                    continue

                # The mount point is a standalone argv item (for example X:).
                # Exact matching avoids selecting a different mount merely because
                # an option or remote path contains the same drive-letter prefix.
                for arg in proc.info.get("cmdline") or ():
                    normalized = str(arg).strip().strip('"').rstrip("\\/").upper()
                    if normalized == target_arg:
                        return int(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except (psutil.Error, OSError):
        # Process enumeration is best-effort. The caller can still try WinFsp's
        # launchctl and verify whether the drive disappeared.
        pass

    return None


class SSHFSController:

    def __init__(self):
        self._process_lock = threading.RLock()
        self._pending_letters: set = set()      # letters of mounts that are starting
        self._mount_processes: dict[str, subprocess.Popen] = {}
        self._label_generations: dict[str, object] = {}

    @staticmethod
    def _drive_char(drive_letter: str) -> str | None:
        letter = drive_letter.rstrip("\\/").rstrip(":").upper()
        if len(letter) == 1 and letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            return letter
        return None

    def _remember_mount_process(self, drive_letter: str, proc: subprocess.Popen):
        letter = self._drive_char(drive_letter)
        if letter:
            with self._process_lock:
                self._mount_processes[letter] = proc

    def _forget_mount_process(self, drive_letter: str, expected=None):
        letter = self._drive_char(drive_letter)
        if not letter:
            return
        with self._process_lock:
            current = self._mount_processes.get(letter)
            if expected is None or current is expected:
                self._mount_processes.pop(letter, None)

    def _get_mount_process(self, drive_letter: str):
        letter = self._drive_char(drive_letter)
        if not letter:
            return None
        with self._process_lock:
            proc = self._mount_processes.get(letter)
            if proc is not None and proc.poll() is not None:
                self._mount_processes.pop(letter, None)
                return None
            return proc

    def kill_mount_processes(self, drive_letters) -> list[str]:
        """
        Quitting with "disconnect": end the sshfs process of each of these
        drives at once, without the unmount sequence. Only the processes of
        these drives are ended; "taskkill /IM sshfs.exe" also cut off drives
        of other programs and, run as administrator, of other users.

        Returns the drives that need a normal unmount: without such a process
        (net use mounts), or whose process could not be ended.
        """
        remaining = []
        for drive in drive_letters:
            letter = self._drive_char(drive)
            if not letter:
                continue
            proc = self._get_mount_process(letter)
            pid = proc.pid if proc is not None else _find_sshfs_pid_for_drive(letter)
            if not pid:
                remaining.append(f"{letter}:")
                continue
            try:
                ended = subprocess.run([system_program("taskkill.exe"), "/F", "/PID", str(pid)],
                                       capture_output=True, creationflags=0x08000000,
                                       timeout=5).returncode == 0
            except Exception:
                ended = False
            if not ended and psutil.pid_exists(pid):
                remaining.append(f"{letter}:")   # e.g. "access denied"
                continue
            self._forget_mount_process(letter)
        return remaining

    def _stop_mount_process(self, drive_letter: str, proc: subprocess.Popen):
        """Best-effort cleanup for a mount process that did not become usable."""
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass
        self._forget_mount_process(drive_letter, expected=proc)

    @staticmethod
    def check_sshfs_win_installed() -> bool:
        return _find_sshfs_exe() is not None

    @staticmethod
    def get_install_status() -> dict:
        sshfs_exe = _find_sshfs_exe()
        return {
            "winfsp": _has_winfsp(),
            "winfsp_outdated": outdated_winfsp(),
            "sshfs_win": sshfs_exe is not None,
            "sshfs_exe": sshfs_exe,
        }

    # ------------------------------------------------------------------
    # Mount
    # ------------------------------------------------------------------

    def mount(self, conn: Connection, disable_cache: bool = False,
              safe_writes: bool = True, ignore_config: bool = False,
              reconnect: bool = True) -> MountResult:
        """
        Nur sshfs.exe direkt – erzeugt ein lokales WinFsp-Laufwerk.

        reconnect: the setting "Reconnect on connection loss"; without it
        sshfs ends when the connection drops and the drive goes away.
        """
        # Reserve the letter: until sshfs has mounted, Windows reports it as
        # free, and WinFsp lets two mounts share one letter.
        letter = self._drive_char(conn.drive_letter)
        with self._process_lock:
            if letter is not None and letter in self._pending_letters:
                return MountResult(False, f"Laufwerksbuchstabe {letter}: ist bereits belegt.",
                                   "drive_in_use")
            self._pending_letters.add(letter)
        try:
            result = self._mount_direct(conn, disable_cache=disable_cache,
                                        safe_writes=safe_writes, ignore_config=ignore_config,
                                        reconnect=reconnect)
        finally:
            with self._process_lock:
                self._pending_letters.discard(letter)
        if result.success:
            self._set_drive_label(conn)
        return result

    def _mount_direct(self, conn: Connection, disable_cache: bool = False,
                      safe_writes: bool = True, ignore_config: bool = False,
                      reconnect: bool = True) -> MountResult:
        from src.app_logger import logger

        sshfs_exe = _find_sshfs_exe()
        has_winfsp = _has_winfsp()
        if not sshfs_exe or not has_winfsp:
            from src.i18n import tr
            from src.prereq_installer import missing_components, winget_command
            missing = missing_components({"winfsp": has_winfsp, "sshfs_win": bool(sshfs_exe)})
            return MountResult(False, tr("prereq.mount_missing",
                                         names=" + ".join(c.name for c in missing),
                                         command=winget_command(missing)), "prereq_missing")

        letter = self._drive_char(conn.drive_letter)
        if letter is None:
            return MountResult(False, f"Ungültiger Laufwerksbuchstabe: {conn.drive_letter!r}")
        if _drive_letter_in_use(f"{letter}:"):
            return MountResult(False, f"Laufwerksbuchstabe {letter}: ist bereits belegt.", "drive_in_use")

        # Host, user and path are stored encrypted; keep them out of the log.
        logger.info(f"SSHFS mount: connection {conn.id}, auth {conn.auth_method}, drive {letter}:")
        logger.debug(f"SSHFS exe: {sshfs_exe}")

        # sshfs reads an argument starting with "-" as an option
        # ("-oProxyCommand=…" would run a local program), and Cygwin reads
        # "@file", quotes and wildcards in its command line itself.
        if not (is_valid_host(conn.host) and is_safe_sshfs_value(conn.user)):
            return MountResult(False, "Ungültiger Hostname oder Benutzername.")

        # Windows OpenSSH exposes drives as /C:/… — convert a Windows-style
        # remote path (C:\Users\foo, W:\data, /C:/Users) into the forward-slash
        # form sshfs/SFTP needs, so subpaths (not just "/") can be mounted.
        remote_path = (conn.remote_path or '/').strip() or '/'
        if looks_like_windows_path(remote_path):
            remote_path = normalize_remote_input(remote_path, True)
        elif remote_path == '/' and detect_remote_os(conn.host, conn.port) == "windows":
            # At "/" Windows OpenSSH lists the drive letters ("C:", "E:"), and
            # ":" is illegal in Windows file names, so Explorer would show them
            # as "C" etc. Mount the user's home instead: an empty remote path
            # is relative to the SFTP server's default directory.
            remote_path = ''

        # SECURITY FIX: Validate remote_path to prevent path traversal on server
        if not _is_safe_remote_path(remote_path):
            return MountResult(False, f"Ungültiger remote_path: {conn.remote_path}")

        # An IPv6 address needs brackets, or sshfs splits it at its first colon.
        host = f"[{conn.host}]" if ":" in conn.host else conn.host
        remote = f"{conn.user}@{host}:{remote_path}"
        sshfs_bin_dir = os.path.dirname(sshfs_exe)

        # volname setzt den Label direkt in WinFsp – kein Registry-Trick nötig
        # SECURITY FIX: Validate label to prevent command injection
        if not _is_safe_label(conn.name):
            return MountResult(False, f"Ungültiger Label-Name: {conn.name}")
        safe_name = conn.name[:32].replace("=", "_").replace(",", "_")

        # Absolute path: sshfs cannot expand %USERPROFILE%.
        known_hosts_path = default_known_hosts()
        # sshfs runs with StrictHostKeyChecking=yes: make sure the key is
        # known, asking the user (on the main thread) about an unknown one.
        from src.sftp_client import HostKeyChanged, HostKeyRejected, SftpClientError
        try:
            confirm_host_key(conn.host, conn.port, known_hosts=known_hosts_path)
        except HostKeyChanged as e:
            from src.i18n import tr
            return MountResult(False, tr("fb.hostkey.changed", host=e.host,
                                         fingerprint=e.fingerprint, path=e.known_hosts))
        except HostKeyRejected as e:
            from src.i18n import tr
            return MountResult(False, tr("fb.hostkey.rejected", host=e.host,
                                         fingerprint=e.fingerprint))
        except SftpClientError as e:
            return MountResult(False, f"Verbindung zu {conn.host}:{conn.port} fehlgeschlagen: {e}")
        # Forward slashes for sshfs: it takes a backslash in -o values as an
        # escape and drops it, so C:\Users\me\.ssh\known_hosts became the
        # relative "C:Usersme.sshknown_hosts" - ssh then never read the user's
        # known_hosts and kept (or, without write access, failed to keep) its
        # own list in the SSHFS-Win folder. Quoted when it has a space
        # (C:\Users\John Smith): ssh splits option values at spaces.
        sshfs_known_hosts = openssh_config_path(known_hosts_path)

        cmd = [
            sshfs_exe,
            remote,
            f"{letter}:",
            f"-p{conn.port}",
            f"-ovolname={safe_name}",
            "-f",
            f"-o{_ssh_host_key_check_option()}",
            # The ssh of SSHFS-Win (OpenSSH 8.4) also compares the key stored
            # for the server's IP address and, with strict checking, refuses
            # when it differs, even if it is only another key type of the
            # same server. confirm_host_key() above has checked the key for
            # the host name; OpenSSH turned this check off by default in 8.5.
            "-oCheckHostIP=no",
            _sshfs_opt("UserKnownHostsFile", sshfs_known_hosts),
            *(["-oreconnect"] if reconnect else []),
            "-oServerAliveInterval=15",
            "-oServerAliveCountMax=3",
            "-oidmap=user",
            "-ouid=-1",
            "-ogid=-1",
            # WinFsp turns the mode it shows into the Windows permissions of
            # every file and enforces them. The drive letter belongs to this
            # logon session, the volume behind it (\Device\Volume{...}) does
            # not: with umask 000 "Everyone" had write access, so any other
            # Windows account on this PC could use the server as this user.
            # 077 leaves the mounting user (uid=-1: owner of everything) and
            # nobody else; 007 would not do, the group (gid=-1) holds every
            # local account. The server still applies its own permissions.
            "-oumask=077",
            # Applies to files and folders created through the drive, on the
            # server: 000 made them writable for every account there.
            "-ocreate_umask=022",
            "-odefault_permissions",
        ]

        # Opt-in only: user SSH configs may supply required proxies or aliases.
        # Cygwin's null device avoids config ACL failures without disabling
        # host-key verification or altering the user's files.
        if ignore_config:
            cmd += ["-F", "/dev/null"]

        # NOTE: attr_timeout/entry_timeout/negative_timeout are libfuse/SFTP-side cache
        # knobs — they never reach Explorer. Explorer only ever sees the WinFsp kernel
        # driver's own cache, which is controlled by the separate FileInfoTimeout/
        # DirInfoTimeout/VolumeInfoTimeout options and defaults to sshfs-win's built-in
        # FileInfoTimeout=1000 when unset. Always set these explicitly so the checkbox
        # actually has an effect.
        #
        # WICHTIG (NUL-Byte-Korruption): -oFileInfoTimeout=-1 war die Ursache für
        # Dateien, die nach dem Schreiben nur noch aus Nullbytes bestanden. Die
        # sshfs.exe-Hilfe sagt zu dieser Option wörtlich: "metadata timeout (millis,
        # -1 for data caching)" – d.h. genau der Wert -1 aktiviert das WinFsp-
        # DATEN-Caching, jeder endliche Wert lässt nur (begrenztes) Metadaten-Caching zu.
        #
        # Ablauf des Fehlers: Beim Anlegen/Überschreiben setzt sshfs die Remote-
        # Dateigröße zuerst auf die Endgröße – SFTP füllt diesen Bereich mit Nullen. Die
        # echten Bytes liegen zunächst nur im flüchtigen Write-Back-Datencache. Mit -1
        # hält WinFsp diesen (Null-)Datenzustand dauerhaft für gültig und liefert beim
        # (verzögerten) Zurücklesen die Null-Füllung aus; ein hartes taskkill /F von
        # sshfs.exe beim Unmount verwirft noch nicht geschriebene Cache-Seiten zusätzlich.
        #
        # safe_writes (Default an) stellt das ab – nur von diesem sshfs-win-Build
        # dokumentierte Optionen:
        #   FileInfoTimeout=1000 : endlich statt -1 → Daten-Caching AUS.
        #   -osshfs_sync         : synchrone SFTP-Writes → vor dem ACK am Server,
        #                          taskkill /F kann nichts mehr verlieren.
        #   -ono_readahead       : synchrone Reads → keine spekulativen Null-Seiten.
        if safe_writes:
            cmd += [
                "-oFileInfoTimeout=1000",
                "-oVolumeInfoTimeout=1000",
                "-osshfs_sync",
                "-ono_readahead",
            ]
        else:
            cmd += [
                "-oFileInfoTimeout=-1",
                "-oVolumeInfoTimeout=1000",
            ]

        # WICHTIG (neue Ordner/Dateien erst nach manuellem Explorer-Refresh sichtbar):
        # DirInfoTimeout/attr_timeout/entry_timeout betreffen nur den WinFsp-Kernel-
        # Cache. sshfs.exe führt darunter ein zweites, komplett unabhängiges
        # Verzeichnis-Cache (dir_cache/dcache_*, sshfs --help), das bisher nie gesetzt
        # wurde und mit seinem Default dcache_dir_timeout=20s lief – 20x länger als der
        # WinFsp-Cache oben. dcache_dir_timeout steuert laut --help konkret die Namen
        # (d.h. ob ein frisch angelegter Ordner/Datei überhaupt in der Liste auftaucht),
        # unabhängig vom Refresh-Button: der fragt zwar WinFsp neu ab, aber sshfs
        # antwortet innerhalb der 20s weiterhin aus seinem eigenen Namens-Cache.
        if disable_cache:
            cmd += [
                "-oDirInfoTimeout=0",
                "-oattr_timeout=1",
                "-oentry_timeout=1",
                "-onegative_timeout=0",
                "-odir_cache=no",
            ]
        else:
            cmd += [
                "-oDirInfoTimeout=1000",
                "-odcache_dir_timeout=1",
            ]

        if conn.auth_method == "key" and not conn.key_path and conn.putty_key_path:
            from src.i18n import tr
            return MountResult(False, tr("ssh.ppk_mount"), "auth_failed")

        if conn.auth_method == "key" and conn.key_path:
            key_path = conn.key_path.replace("\\", "/")
            # SECURITY FIX (FINDING-07): Validate key_path for path traversal.
            # Prevents an attacker-controlled key_path value from escaping the
            # intended directory via ".." sequences.
            if ".." in os.path.normpath(key_path).split(os.sep):
                return MountResult(False, "Ungültiger Key-Pfad: Path-Traversal erkannt")

            # Validate key file exists and is readable
            if not os.path.exists(key_path):
                return MountResult(False, f"SSH-Key nicht gefunden: {key_path}", "auth_failed")

            # OpenSSH keys are valid input for current SSHFS-Win/OpenSSH builds.
            # Keep a lightweight readability check only, but do not block by header type.
            try:
                with open(key_path, 'r', encoding='utf-8') as f:
                    first_line = f.readline().strip()
                    if first_line.startswith("-----BEGIN OPENSSH PRIVATE KEY-----"):
                        logger.info(f"Using OpenSSH private key format: {key_path}")
            except Exception as e:
                logger.error(f"Error reading key file: {e}")
                return MountResult(False, f"Fehler beim Lesen des SSH-Keys: {e}", "auth_failed")

            cmd.append(_sshfs_opt("IdentityFile", openssh_config_path(key_path)))
            cmd.append("-oBatchMode=yes")
            cmd.append("-oPreferredAuthentications=publickey")
            logger.info(f"Using SSH key: {key_path}")
        elif conn.auth_method in ("password", "ask") and conn.password:
            # Like the terminal and the file browser (paramiko), try the user's
            # default keys before the password: a server that accepts keys only
            # can be mounted too, and one that wants the password still gets it.
            keys = default_identity_files()
            for key in keys:
                cmd.append(_sshfs_opt("IdentityFile", openssh_config_path(key)))
            if keys:
                cmd.append("-oIdentitiesOnly=yes")
                cmd.append(_sshfs_opt("PreferredAuthentications",
                                      "publickey,password,keyboard-interactive"))
            else:
                cmd.append(_sshfs_opt("PreferredAuthentications",
                                      "password,keyboard-interactive"))
            cmd.append("-opassword_stdin")
            logger.info("Using password authentication"
                        + (f", default keys first: {', '.join(os.path.basename(k) for k in keys)}" if keys else ""))
        else:
            return MountResult(False, "Kein Passwort oder Key konfiguriert.")

        env = os.environ.copy()
        env["PATH"] = f"{sshfs_bin_dir};{env.get('PATH', '')}"
        cmd = _cygwin_command(cmd, env)

        proc = None
        try:
            logger.debug(f"SSHFS command: {_redact_remote(cmd, remote)}")
            logger.info(f"SSHFS bin dir: {sshfs_bin_dir}")

            # Preparing a key or connection can take long enough for another
            # device to claim the letter, so check again immediately before Popen.
            if _drive_letter_in_use(f"{letter}:"):
                return MountResult(False, f"Laufwerksbuchstabe {letter}: ist bereits belegt.", "drive_in_use")

            # "Quit only" deliberately keeps mounts alive after the GUI exits.
            # A PIPE would then lose its reader and can block/terminate sshfs,
            # so its error output goes to a file: it shows in the error dialog
            # when the mount fails ("Permission denied (publickey)", ...).
            log_path = _sshfs_log_path(letter)
            with open(log_path, "wb") as stderr_file:
                proc = subprocess.Popen(
                    cmd,
                    stdin=(
                        subprocess.PIPE
                        if conn.auth_method in ("password", "ask") and conn.password
                        else subprocess.DEVNULL
                    ),
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_file,
                    env=env,
                    creationflags=0x08000000,
                )

            logger.info(f"SSHFS process started with PID: {proc.pid}")
            self._remember_mount_process(letter, proc)

            if conn.auth_method in ("password", "ask") and conn.password:
                try:
                    # SECURITY FIX: Use SecureBytes for password handling
                    from src.utils.secure_memory import SecureBytes
                    password_secure = SecureBytes.from_string(conn.password)
                    # SECURITY FIX: Remove password length from logging to prevent information leakage
                    logger.debug("Sende Passwort an sshfs stdin...")
                    try:
                        proc.stdin.write((password_secure.decode() + "\n").encode("utf-8"))
                        proc.stdin.flush()
                        logger.info("Password sent to stdin successfully")
                    finally:
                        if proc.stdin is not None:
                            proc.stdin.close()
                        # SECURITY FIX: Wipe password from memory immediately after use
                        password_secure.wipe()
                except Exception as e:
                    logger.error(f"stdin Fehler: {e}")
                    self._stop_mount_process(letter, proc)
                    return MountResult(False, f"stdin Fehler: {e}")

            def _wait_for_exit():
                try:
                    proc.wait()
                except Exception as e:
                    logger.debug(f"Error waiting for SSHFS process: {e}")
                finally:
                    # Compare-and-remove prevents an old process from deleting a
                    # newer remount that happens to reuse the same drive letter.
                    self._forget_mount_process(letter, expected=proc)

            threading.Thread(target=_wait_for_exit, daemon=True).start()
            logger.info("Waiting for SSHFS drive to become ready...")
            deadline = time.monotonic() + 30.0
            stable_polls = 0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                if _drive_letter_in_use(f"{letter}:"):
                    stable_polls += 1
                    # It was free before Popen and must now remain present while
                    # this foreground sshfs process is alive for three polls.
                    if stable_polls >= 3:
                        logger.info(
                            f"Drive {letter}: mounted and SSHFS process is running"
                        )
                        return MountResult(
                            True,
                            f"Laufwerk {letter}: eingebunden (sshfs.exe)",
                        )
                else:
                    stable_polls = 0
                time.sleep(0.1)

            returncode = proc.poll()
            logger.error(
                f"Drive {letter}: did not become ready; sshfs returncode={returncode}"
            )
            self._stop_mount_process(letter, proc)
            output = _sshfs_error_output(log_path)
            if returncode is not None and _SSHFS_DISCONNECTED in output:
                unavailable = _sftp_unavailable(conn)
                if unavailable is not None:
                    logger.error(f"SFTP not started: {unavailable.detail}; "
                                 f"server: {unavailable.server_message!r}")
                    return MountResult(False, unavailable.user_text(), "sftp_unavailable")
            code = "auth_failed" if "Permission denied" in output else ""
            if output:
                logger.error(f"sshfs output: {output}")
                output += "\n"
            if returncode is not None:
                return MountResult(
                    False,
                    f"sshfs.exe wurde vor dem Einbinden beendet (Code {returncode}).\n"
                    f"{output}"
                    "Bitte Zugangsdaten, SSH-Key und Server-Verbindung prüfen.",
                    code,
                )
            return MountResult(
                False,
                f"Zeitüberschreitung beim Einbinden von Laufwerk {letter}:.\n{output}".rstrip(),
                code,
            )

        except Exception as e:
            if proc is not None:
                self._stop_mount_process(letter, proc)
            logger.exception(f"Unexpected SSHFS mount error for {letter}:")
            return MountResult(False, str(e))

    # ------------------------------------------------------------------
    # Label – für direkte WinFsp-Mounts
    # ------------------------------------------------------------------

    def _set_drive_label(self, conn: Connection, delay: float = 1.5):
        """
        Set the drive label.

        For direct WinFsp mounts:
          - -ovolname= sets it during mount → Backup via label.exe + DriveIcons
          - WNetGetConnection returns None → no MountPoints2 trick needed/possible

        For net use mounts (fallback):
          - WNetGetConnection returns the UNC path → set MountPoints2 key
        """
        import winreg
        letter = self._drive_char(conn.drive_letter)
        if letter is None:
            return
        name = conn.name
        generation = object()
        with self._process_lock:
            self._label_generations[letter] = generation

        def is_current_mount() -> bool:
            with self._process_lock:
                is_current = self._label_generations.get(letter) is generation
            return is_current and _drive_letter_in_use(f"{letter}:")

        def finish_generation():
            with self._process_lock:
                if self._label_generations.get(letter) is generation:
                    self._label_generations.pop(letter, None)

        def _apply():
            if delay > 0:
                time.sleep(delay)

            from src.app_logger import logger

            if not is_current_mount():
                logger.debug(f"Label: skip stale update for {letter}:")
                finish_generation()
                return

            # Check if direct WinFsp mount or net use
            actual_unc = self._get_actual_unc(letter)
            logger.debug(f"Label: WNetGetConnection({letter}:) = {actual_unc!r}")

            # 1. label.exe – works for both mount types
            # SECURITY FIX: Removed shell=True to prevent command injection
            try:
                subprocess.run(
                    [system_program("label.exe"), f"{letter}:", name],
                    capture_output=True, timeout=5,
                    creationflags=0x08000000,
                )
                logger.debug(f"label.exe gesetzt: {letter}: = {name!r}")
            except Exception as e:
                logger.debug(f"label.exe Fehler: {e}")

            # Registry DriveIcons – Explorer-Override (höchste Priorität)
            # SECURITY FIX: Validate registry key name to prevent registry traversal/injection
            try:
                if not is_current_mount():
                    finish_generation()
                    return
                di_path = (
                    f"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\DriveIcons\\{letter}"
                )
                # Validate registry key components
                if not _is_safe_label(name):
                    logger.warning(f"Rejected unsafe registry value: {name}")
                else:
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, di_path) as k:
                        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, name)
                    logger.debug(f"Registry DriveIcons gesetzt: {di_path} = {name!r}")
            except Exception as e:
                logger.debug(f"DriveIcons Fehler: {e}")

            # 3. MountPoints2 – only for net use (actual_unc present)
            if actual_unc:
                mp_base = (
                    "Software\\Microsoft\\Windows\\CurrentVersion\\"
                    "Explorer\\MountPoints2"
                )
                try:
                    if not is_current_mount():
                        finish_generation()
                        return
                    reg_key = actual_unc.replace("\\", "#")
                    # SECURITY FIX: Validate registry key and value to prevent registry injection
                    if not _is_safe_label(name):
                        logger.warning(f"Rejected unsafe registry value for MountPoints2: {name}")
                    else:
                        with winreg.CreateKey(
                            winreg.HKEY_CURRENT_USER, f"{mp_base}\\{reg_key}"
                        ) as k:
                            winreg.SetValueEx(k, "_LabelFromReg", 0, winreg.REG_SZ, name)
                        logger.debug(f"MountPoints2 gesetzt: {reg_key} = {name!r}")
                except Exception as e:
                    logger.debug(f"MountPoints2 Fehler: {e}")

            # Notify shell – ONLY for this drive letter
            try:
                if not is_current_mount():
                    finish_generation()
                    return
                path_w = ctypes.c_wchar_p(f"{letter}:\\")
                ctypes.windll.shell32.SHChangeNotify(0x00000100, 0x0005, path_w, None)
                ctypes.windll.shell32.SHChangeNotify(0x00008000, 0x0000, None, None)
            except Exception:
                pass
            finally:
                finish_generation()

        threading.Thread(target=_apply, daemon=True).start()

    @staticmethod
    def _get_actual_unc(drive_letter: str) -> str | None:
        """Liest UNC-Pfad via WNetGetConnection. Gibt None bei direkten WinFsp-Mounts."""
        try:
            letter = drive_letter.rstrip("\\").rstrip(":").upper() + ":"
            buf = ctypes.create_unicode_buffer(1024)
            buf_size = ctypes.c_ulong(1024)
            ret = ctypes.windll.mpr.WNetGetConnectionW(letter, buf, ctypes.byref(buf_size))
            if ret == 0:
                return buf.value
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------
    # Unmount – for direct WinFsp mounts (no WNetCancelConnection!)
    # ------------------------------------------------------------------

    def unmount(self, drive_letter: str) -> MountResult:
        drive_char = self._drive_char(drive_letter)
        if drive_char is None:
            return MountResult(False, f"Ungültiger Laufwerksbuchstabe: {drive_letter!r}")
        letter_up = f"{drive_char}:"

        try:
            from src.app_logger import logger
        except Exception:
            logger = None

        def log(msg):
            if logger:
                logger.debug(f"Unmount {letter_up}: {msg}")

        log("Start unmount")

        # Read UNC before unmount (for net use mounts)
        unc_before = self._get_actual_unc(letter_up)
        is_network_mount = unc_before is not None
        log(f"Mount type: {'net use' if is_network_mount else 'WinFsp direct'} | UNC={unc_before!r}")

        def verify(after_sec=0.5) -> bool:
            time.sleep(after_sec)
            if not _drive_letter_in_use(letter_up):
                return True
            return (
                not is_network_mount
                and _find_sshfs_pid_for_drive(drive_char) is None
                and _drive_root_definitely_absent(letter_up)
            )

        def cleanup():
            if tracked_proc is not None:
                self._forget_mount_process(drive_char, expected=tracked_proc)
            self._cleanup_drive_label(letter_up, known_unc=unc_before)

        # Prefer the process handle retained at mount time. Process discovery is
        # only needed after an application restart or for legacy mounts.
        tracked_proc = None if is_network_mount else self._get_mount_process(drive_char)
        direct_pid = (
            tracked_proc.pid
            if tracked_proc is not None
            else (None if is_network_mount else _find_sshfs_pid_for_drive(drive_char))
        )

        # Unmount is intentionally idempotent. WinFsp or the polling timer may
        # remove the drive before this worker starts; that is already success.
        drive_present = _drive_letter_in_use(letter_up)
        if (
            not is_network_mount
            and direct_pid is None
            and (
                not drive_present
                or _drive_root_definitely_absent(letter_up)
            )
        ):
            log("Drive is already disconnected")
            cleanup()
            return MountResult(True, f"Laufwerk {letter_up} war bereits getrennt.")

        # ── Strategy A: Direct WinFsp Mount ──────────────────────────
        if not is_network_mount:
            # Step 1: Find and terminate sshfs.exe process for this drive letter
            pid = direct_pid
            log(f"sshfs PID for {drive_char}: = {pid!r}")

            if pid:
                try:
                    kill_result = subprocess.run(
                        [system_program("taskkill.exe"), "/F", "/PID", str(pid)],
                        capture_output=True, timeout=5,
                        creationflags=0x08000000,
                    )
                    if kill_result.returncode == 0:
                        log(f"PID {pid} terminated.")
                    else:
                        log(f"taskkill PID {pid} returned {kill_result.returncode}")
                except Exception as e:
                    log(f"taskkill PID error: {e}")

                if verify(1.5):
                    cleanup()
                    return MountResult(True, f"Drive {letter_up} disconnected.")
            else:
                log("No sshfs process found for this drive letter.")

            # Step 2: WinFsp launchctl as fallback
            winfsp_bin = next((path for path in [
                r"C:\Program Files\WinFsp\bin\launchctl.exe",
                r"C:\Program Files\WinFsp\bin\launchctl-x64.exe",
                r"C:\Program Files\WinFsp\bin\launchctl-a64.exe",
                r"C:\Program Files\WinFsp\bin\launchctl-x86.exe",
                r"C:\Program Files (x86)\WinFsp\bin\launchctl.exe",
                r"C:\Program Files (x86)\WinFsp\bin\launchctl-x64.exe",
                r"C:\Program Files (x86)\WinFsp\bin\launchctl-a64.exe",
                r"C:\Program Files (x86)\WinFsp\bin\launchctl-x86.exe",
            ] if os.path.exists(path)), None)
            if winfsp_bin:
                for cls in ["sshfs", "sshfs-win"]:
                    try:
                        subprocess.run(
                            [winfsp_bin, "stop", cls, drive_char],
                            capture_output=True, timeout=5,
                            creationflags=0x08000000,
                        )
                    except Exception:
                        pass

            if verify(1.0):
                cleanup()
                return MountResult(True, f"Laufwerk {letter_up} getrennt (launchctl).")

        # ── Strategie B: net use Mount ───────────────────────────────────
        else:
            mpr = ctypes.WinDLL('mpr.dll')
            for dw_flags in (1, 0):
                res = mpr.WNetCancelConnection2W(wintypes.LPCWSTR(letter_up), dw_flags, 1)
                log(f"WNetCancelConnection2W(flags={dw_flags}) = {res}")
                if res == 0 or verify(0.5):
                    cleanup()
                    return MountResult(True, f"Laufwerk {letter_up} getrennt (Windows API).")

            try:
                subprocess.run(
                    [system_program("net.exe"), "use", letter_up, "/delete", "/yes"],
                    capture_output=True, timeout=10,
                    creationflags=0x08000000,
                )
            except Exception:
                pass

            if verify(0.5):
                cleanup()
                return MountResult(True, f"Laufwerk {letter_up} getrennt (net use).")

        # ── Eskalation: bis zu 10s lang sshfs-Prozess suchen & hart killen ──
        # Deckt Fälle ab, in denen der Prozess beim ersten Versuch noch nicht
        # auffindbar war (Race Condition) bzw. net-use-Mounts ohne Kill-Fallback.
        log("Escalating to force-kill (up to 10s)")
        if self._force_kill_escalation(drive_char, letter_up, log=log):
            cleanup()
            return MountResult(True, f"Laufwerk {letter_up} getrennt (force-kill).")

        return MountResult(
            False,
            f"Laufwerk {letter_up} konnte nicht getrennt werden.\n\n"
            "Alle Programme schließen die auf das Laufwerk zugreifen "
            "und erneut versuchen – oder Windows neu starten.",
        )

    def _force_kill_escalation(self, drive_char: str, letter_up: str,
                               timeout: float = 10.0, log=None) -> bool:
        """Zuletzt eingesetzte Eskalationsstufe beim Unmount: pollt bis zu
        ``timeout`` Sekunden lang, sucht den sshfs.exe-Prozess für das Laufwerk
        und killt ihn hart (``taskkill /F``). Gibt True zurück, sobald der
        Laufwerksbuchstabe frei ist, sonst nach Ablauf des Timeouts False."""
        def _log(msg):
            if log:
                log(msg)

        deadline = time.time() + timeout
        while time.time() < deadline:
            pid = _find_sshfs_pid_for_drive(drive_char)
            if pid:
                try:
                    subprocess.run(
                        [system_program("taskkill.exe"), "/F", "/PID", str(pid)],
                        capture_output=True, timeout=5,
                        creationflags=0x08000000,
                    )
                    _log(f"Force-kill PID {pid}")
                except Exception as e:
                    _log(f"Force-kill taskkill error: {e}")
            else:
                _log("No sshfs PID found during escalation")

            time.sleep(1.0)
            if not _drive_letter_in_use(letter_up):
                return True
            if (
                _find_sshfs_pid_for_drive(drive_char) is None
                and _drive_root_definitely_absent(letter_up)
            ):
                return True

        if not _drive_letter_in_use(letter_up):
            return True
        return (
            _find_sshfs_pid_for_drive(drive_char) is None
            and _drive_root_definitely_absent(letter_up)
        )

    # ------------------------------------------------------------------
    # Label Cleanup
    # ------------------------------------------------------------------

    def _cleanup_drive_label(self, drive_letter: str, known_unc: str | None = None):
        import winreg
        try:
            letter = self._drive_char(drive_letter)
            if letter is None:
                return
            with self._process_lock:
                self._label_generations.pop(letter, None)

            # Remove DriveIcons ONLY for this drive letter
            di_path = (
                f"Software\\Microsoft\\Windows\\CurrentVersion\\"
                f"Explorer\\DriveIcons\\{letter}"
            )
            self._delete_reg_key_recursive(winreg.HKEY_CURRENT_USER, di_path)

            # MountPoints2 only if net use (UNC known)
            if known_unc:
                mp_base = (
                    "Software\\Microsoft\\Windows\\CurrentVersion\\"
                    "Explorer\\MountPoints2"
                )
                try:
                    reg_key = known_unc.replace("\\", "#")
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER, mp_base, 0, winreg.KEY_ALL_ACCESS
                    ) as base_key:
                        self._delete_reg_key_recursive(base_key, reg_key)
                except Exception:
                    pass

            # Notify shell ONLY for this drive letter
            ctypes.windll.shell32.SHChangeNotify(
                0x00000080, 0x0005, ctypes.c_wchar_p(f"{letter}:\\"), None
            )
        except Exception:
            pass

    def _delete_reg_key_recursive(self, root, subkey):
        import winreg
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
                while True:
                    try:
                        child = winreg.EnumKey(key, 0)
                        self._delete_reg_key_recursive(key, child)
                    except OSError:
                        break
            winreg.DeleteKey(root, subkey)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Misc
    # ------------------------------------------------------------------

    def purge_all_stale_mounts(self):
        import winreg
        from src.app_logger import logger
        logger.info("Starte Registry-Purge für SSHFS...")
        try:
            mp_base = "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\MountPoints2"
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, mp_base, 0, winreg.KEY_ALL_ACCESS) as base_key:
                    keys_to_delete = []
                    i = 0
                    while True:
                        try:
                            name = winreg.EnumKey(base_key, i)
                            if "sshfs" in name.lower():
                                keys_to_delete.append(name)
                            i += 1
                        except OSError:
                            break
                    for k in keys_to_delete:
                        self._delete_reg_key_recursive(base_key, k)
            except Exception:
                pass

            # Only SSHFS-Win's own connections: "net use * /delete" also
            # dropped every other mapped network drive (SMB shares, ...).
            try:
                stale = _sshfs_network_connections()
            except Exception as e:
                logger.warning(f"Netzwerkverbindungen konnten nicht gelesen werden: {e}")
                stale = []
            for name in stale:
                subprocess.run([system_program("net.exe"), "use", name, "/delete", "/y"],
                               capture_output=True, creationflags=0x08000000)
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
            logger.info("Purge abgeschlossen.")
            return True
        except Exception as e:
            logger.error(f"Purge Fehler: {e}")
            return False

    @staticmethod
    def restart_explorer():
        """
        Restart the Explorer of this Windows session only. Up to 1.8.1
        "taskkill /IM explorer.exe" ran without a filter: with "Always run as
        administrator" it also ended the Explorer of every other user signed
        in to the PC (Remote Desktop, fast user switching).
        """
        from src.app_logger import logger
        session = current_session_id()
        if session is None:
            logger.error("Explorer Neustart: Sitzung unbekannt — abgebrochen.")
            return False
        try:
            subprocess.run([system_program("taskkill.exe"), "/F", "/IM", "explorer.exe",
                            "/FI", f"SESSION eq {session}"],
                           capture_output=True, creationflags=0x08000000)
            time.sleep(1)
            subprocess.Popen([system_program("explorer.exe")], creationflags=0x08000000)
            return True
        except Exception as e:
            logger.error(f"Explorer Neustart Fehler: {e}")
            return False

    def is_mounted(self, drive_letter: str) -> bool:
        return _drive_letter_in_use(drive_letter)

    def sshfs_letters(self, letters) -> set:
        """Those of *letters* that hold an SSHFS mount: a direct mount (an
        sshfs.exe with the letter as mount point) or a net-use mount of an
        \\\\sshfs UNC path. Other drives on a letter (USB stick, subst, a
        network share) are not ours."""
        wanted = {self._drive_char(l) for l in letters} - {None}
        if not wanted:
            return set()
        found = set()
        for ch in wanted:
            unc = (self._get_actual_unc(f"{ch}:") or "").lower()
            if unc.startswith("\\\\sshfs"):
                found.add(f"{ch}:")
        rest = wanted - {f[0] for f in found}
        if rest:
            try:
                for proc in psutil.process_iter(["name", "cmdline"]):
                    try:
                        if (proc.info.get("name") or "").lower() != "sshfs.exe":
                            continue
                        for arg in proc.info.get("cmdline") or ():
                            a = str(arg).strip().strip('"').rstrip("\\/").upper()
                            if len(a) == 2 and a[1] == ":" and a[0] in rest:
                                found.add(a)
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                        continue
            except (psutil.Error, OSError):
                pass
        return found

    def get_mounted_drives(self) -> dict:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        return {
            f"{ch}:": ""
            for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            if bitmask & (1 << i)
        }
