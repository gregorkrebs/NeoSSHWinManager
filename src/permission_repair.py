"""
permission_repair.py – Detects and repairs a data directory the app can no
longer use, so that database._set_secure_permissions() can keep working.

Two things break access, and both are handled here:

* Wrong DACL. Versions 1.4.0–1.5.5 hardened %APPDATA%\\SSHWinManager down to a
  single ACE granting FILE_GENERIC_READ | FILE_GENERIC_WRITE — no FILE_TRAVERSE,
  no DELETE, no WRITE_DAC, and with SYSTEM and Administrators removed. On
  installs that do not hand out SeChangeNotifyPrivilege ("bypass traverse
  checking") that folder can no longer be opened at all, so the app crashed on
  every start and re-applied the same ACL after any manual icacls reset
  (GitHub issue #22). Fixing this needs WRITE_DAC only, which the owner always
  has implicitly — no elevation, no prompt.

* Wrong owner. Files created while running as the built-in Administrator
  account with UAC Admin Approval Mode disabled end up owned by the
  BUILTIN\\Administrators *group* instead of the user SID. Once Admin Approval
  Mode is enabled (or the account that created them differs from the one now
  running the app), the non-elevated token no longer carries that group, so
  even reading the DACL is denied. Taking ownership back requires
  SeTakeOwnershipPrivilege, which only an elevated token has — hence the UAC
  relaunch here.

This is written defensively: every public entry point is best-effort and never
raises past its own boundary. A user declining or a repair failing must not
block app startup — src.database's own permission hardening already degrades
to a warning log if this module doesn't fix things first.
"""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from pathlib import Path

from src.app_logger import logger

if sys.platform == "win32":
    import ctypes
    import winreg

    import ntsecuritycon
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security

# CreateFile: open a link or junction itself, not its target (not in win32con).
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


def _current_user_sid():
    """SID of the account we actually run as (see database.current_user_sid)."""
    from src.database import current_user_sid
    return current_user_sid()


def is_accessible(root: Path) -> bool:
    """True if the app can still use its data folder and its database file.

    Ownership is only half the story: a DACL that grants the wrong SID — or
    grants ours too little, which is what older versions wrote — denies access
    to a folder we own perfectly well. Probe what actually matters instead of
    inferring it from the owner field (GitHub issue #22).

    Deliberately narrow: the folder plus data.db are the two paths startup
    needs. Probing every child would turn any unrelated file that happens to be
    locked by another process (updater, virus scanner) into a false alarm that
    pops the repair dialog on every start.
    """
    if sys.platform != "win32" or not root.exists():
        return True
    from src.database import _is_usable
    if not _is_usable(root):
        return False
    db = root / "data.db"
    return _is_usable(db) if db.exists() else True


def _children(root: Path) -> list[Path]:
    """Direct children of `root`, or [] if it cannot even be listed.

    Listing is itself an access-checked operation, and a locked folder is
    exactly the case this module exists for — it must not raise here.
    """
    try:
        return list(root.iterdir())
    except OSError as e:
        logger.warning(f"Datenordner nicht auflistbar: {root}: {e}")
        return []


def owner_mismatch(path: Path) -> bool:
    """True if `path` exists on Windows and isn't owned by the current user."""
    if sys.platform != "win32" or not path.exists():
        return False
    try:
        sd = win32security.GetFileSecurity(
            str(path), win32security.OWNER_SECURITY_INFORMATION
        )
        owner_sid = sd.GetSecurityDescriptorOwner()
        current_sid = _current_user_sid()
        return current_sid is not None and owner_sid != current_sid
    except Exception as e:
        logger.debug(f"Eigentümer-Prüfung fehlgeschlagen für {path}: {e}")
        return False


def is_elevated() -> bool:
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


@contextlib.contextmanager
def _privileges(*names: str):
    """
    The privileges *names* enabled for the block, then as they were before.

    Up to 1.8.1 they stayed enabled: an elevated app that repaired its folder
    at the start kept SeBackupPrivilege for the whole session, so listing a
    folder no longer checked its permissions (and in the tests, every later
    test ran with it). A privilege the token does not hold is left alone.
    """
    token, previous = None, ()
    try:
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(),
            win32security.TOKEN_ADJUST_PRIVILEGES | win32security.TOKEN_QUERY,
        )
        wanted = [(win32security.LookupPrivilegeValue(None, name), win32security.SE_PRIVILEGE_ENABLED)
                  for name in names]
        # Returns the earlier state of the privileges it changed.
        previous = win32security.AdjustTokenPrivileges(token, False, wanted) or ()
    except Exception as e:
        logger.warning(f"Privilegien {', '.join(names)} konnten nicht aktiviert werden: {e}")
    try:
        yield
    finally:
        if token is not None and previous:
            try:
                win32security.AdjustTokenPrivileges(token, False, previous)
            except Exception as e:
                logger.warning(f"Privilegien konnten nicht zurückgesetzt werden: {e}")


class _LeadsElsewhere(Exception):
    """The path is, or goes through, a link to something outside the data folder."""


def _final_path(handle) -> str:
    """Where an open file or folder really is, all links resolved (normcase)."""
    path = win32file.GetFinalPathNameByHandle(handle, 0)
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\" + path[7:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    return os.path.normcase(path)


def _open_checked(path: Path, expected: str, access: int):
    """
    Open `path` itself and make sure that it is the object it should be:
    returns (handle, is_dir). Everything is then changed through the handle.

    The data folder belongs to a user who may replace anything in it at any
    moment, e.g. a folder by a junction to C:\\Windows between a check and the
    change. A path would then lead there with the rights of the elevated
    helper; a handle stays with the object that was checked.
    """
    handle = win32file.CreateFile(
        str(path), access | ntsecuritycon.FILE_READ_ATTRIBUTES,
        win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
        None, win32con.OPEN_EXISTING,
        win32con.FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None)
    try:
        info = win32file.GetFileInformationByHandle(handle)
        attributes, links = info[0], info[7]
        is_dir = bool(attributes & win32con.FILE_ATTRIBUTE_DIRECTORY)
        # The number of names first: if a hard link is deleted in between, the
        # final path is the file's other name and gives it away.
        if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT or (not is_dir and links > 1) \
                or _final_path(handle) != expected:
            raise _LeadsElsewhere(str(path))
    except BaseException:
        handle.Close()
        raise
    return handle, is_dir


def _take_ownership_one(handle, path: Path, user_sid) -> bool:
    try:
        sd = win32security.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorOwner(user_sid, False)
        win32security.SetKernelObjectSecurity(
            handle, win32security.OWNER_SECURITY_INFORMATION, sd)
        return True
    except Exception as e:
        logger.error(f"Eigentümer-Übernahme fehlgeschlagen für {path}: {e}")
        return False


def _repair_path(path: Path, expected: str, user_sid, verify: bool) -> bool:
    """
    Owner and DACL of one file or folder. Reports whether it is fixed, not
    whether every single step succeeded: taking ownership is denied when the
    DACL grants us no WRITE_OWNER — including the common case where we already
    *are* the owner and only the DACL was broken — and failing the whole run
    over that would report a repair that plainly worked as a failure.
    Raises _LeadsElsewhere for a link.
    """
    from src.database import _is_usable, secure_dacl

    dacl_access = win32con.WRITE_DAC | win32con.READ_CONTROL
    owned = False
    try:
        try:
            handle, is_dir = _open_checked(path, expected, win32con.WRITE_OWNER | dacl_access)
        except pywintypes.error:
            # Without the backup and restore privileges: the owner first, who
            # may then always change the DACL.
            try:
                handle, _ = _open_checked(path, expected, win32con.WRITE_OWNER)
                try:
                    owned = _take_ownership_one(handle, path, user_sid)
                finally:
                    handle.Close()
            except pywintypes.error:
                pass                             # we may be the owner already
            handle, is_dir = _open_checked(path, expected, dacl_access)
        else:
            owned = _take_ownership_one(handle, path, user_sid)
    except pywintypes.error as e:
        if e.winerror in (2, 3):                 # deleted since it was listed
            return True
        logger.error(f"Rechte-Reparatur fehlgeschlagen für {path}: {e}")
        return False

    info = win32security.DACL_SECURITY_INFORMATION
    try:
        previous = win32security.GetKernelObjectSecurity(handle, info)
        sd = win32security.SECURITY_DESCRIPTOR()
        sd.SetSecurityDescriptorDacl(1, secure_dacl(user_sid, is_dir), 0)
        win32security.SetKernelObjectSecurity(handle, info, sd)
        if not verify:
            # Repairing on somebody else's behalf (the elevated helper): their
            # access is not ours to test, so ownership is the only signal left.
            return owned
        if _is_usable(path):
            return True
        # Never leave a folder behind that the app cannot open (issue #22).
        logger.error(f"ACL-Reparatur hätte {path} gesperrt, vorherige Rechte bleiben.")
        win32security.SetKernelObjectSecurity(handle, info, previous)
        return _is_usable(path)
    except Exception as e:
        logger.error(f"ACL-Reparatur fehlgeschlagen für {path}: {e}")
        return False
    finally:
        handle.Close()


def repair_owner(paths: list[Path], target_sid_str: str | None = None) -> bool:
    """
    Hand each path (recursing into directories) back to `target_sid_str`,
    defaulting to the user running this process: first the owner, then the
    DACL. Both are needed — ownership alone leaves a folder whose DACL still
    denies the user everything but WRITE_DAC, which is exactly the state that
    made the app crash on every start in GitHub issue #22.

    `target_sid_str` exists because the elevated relaunch below may run under a
    *different* administrator account than the user whose data folder is being
    repaired (a standard user typing admin credentials into the UAC prompt).
    Without it the repair would quietly hand the folder to that administrator.

    Taking ownership needs SeTakeOwnershipPrivilege, i.e. an already-elevated
    process; fixing only the DACL works unelevated as long as we own the files.
    This is the function the --repair-permissions relaunch invokes.
    """
    if sys.platform != "win32":
        return True
    with _privileges("SeTakeOwnershipPrivilege", "SeRestorePrivilege", "SeBackupPrivilege"):
        return _repair_owner(paths, target_sid_str)


def _repair_owner(paths: list[Path], target_sid_str: str | None) -> bool:
    user_sid = None
    if target_sid_str:
        try:
            user_sid = win32security.ConvertStringSidToSid(target_sid_str)
        except Exception as e:
            logger.warning(f"Ziel-SID {target_sid_str} unbrauchbar: {e}")
    if user_sid is None:
        user_sid = _current_user_sid()
    if user_sid is None:
        logger.error("Rechte-Reparatur abgebrochen: keine Benutzer-SID ermittelbar.")
        return False

    # Only skip the post-write access check when repairing on behalf of someone
    # else — we cannot test their access, and ours would fail by design.
    own_sid = _current_user_sid()
    verify = own_sid is not None and own_sid == user_sid

    ok = True
    for base in paths:
        if not base.exists():
            continue
        if not _is_own_data_path(base):
            logger.error(f"Rechte-Reparatur verweigert für {base}: kein Datenordner der App.")
            ok = False
            continue
        if _is_in_foreign_profile(base, user_sid):
            logger.error(f"Rechte-Reparatur verweigert für {base}: Profil eines anderen Kontos.")
            ok = False
            continue
        top = Path(os.path.abspath(base))
        pending = [top]
        while pending:
            path = pending.pop()
            # Listed before and after the repair: a folder we are locked out
            # of can only be read afterwards, one that is handed to another
            # account perhaps only before.
            children = set(_children(path)) if path.is_dir() else set()
            # Links, junctions and hard-linked files lead to objects outside
            # the folder: run elevated, the repair would hand those to the
            # user. They are left alone. Each path is checked on the opened
            # object, so a listing that was redirected meanwhile does no harm.
            try:
                if not _repair_path(path, os.path.normcase(path), user_sid, verify):
                    ok = False
            except _LeadsElsewhere:
                logger.warning(f"Rechte-Reparatur: übersprungen (Verknüpfung): {path}")
                ok = ok and path != top
                continue
            if path.is_dir():
                pending += sorted(children | set(_children(path)))
    return ok


def _is_in_foreign_profile(path: Path, user_sid) -> bool:
    """
    True if `path` is in the profile folder of an account other than
    `user_sid`: path and SID come from the command line, and whoever confirms
    the UAC prompt sees neither. Nobody is to get another user's data this way.
    """
    target = os.path.normcase(os.path.abspath(path))
    owners = set()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList") as key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                sid = winreg.EnumKey(key, i)
                try:
                    with winreg.OpenKey(key, sid) as profile:
                        folder = winreg.QueryValueEx(profile, "ProfileImagePath")[0]
                except OSError:
                    continue
                folder = os.path.normcase(os.path.expandvars(folder)).rstrip("\\")
                if folder and target.startswith(folder + "\\"):
                    owners.add(sid.removesuffix(".bak"))
    except OSError as e:
        logger.warning(f"Profilliste nicht lesbar: {e}")
    return bool(owners) and win32security.ConvertSidToStringSid(user_sid) not in owners


def _leads_elsewhere(path: Path) -> bool:
    """A symbolic link, junction or other reparse point, or a file with more than one name."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    reparse = getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(reparse) or (not stat.S_ISDIR(st.st_mode) and st.st_nlink > 1)


def _is_own_data_path(path: Path) -> bool:
    """
    The app's data folder (or a file in it), reached without any link: the
    elevated helper takes its paths from the command line, so it must not be
    usable to take over other folders.
    """
    folder = path if path.is_dir() else path.parent
    if folder.name.lower() != "sshwinmanager":
        return False
    try:
        real = os.path.realpath(path, strict=True)
    except OSError:
        return False
    if os.path.normcase(real) != os.path.normcase(os.path.abspath(path)):
        return False
    return not _leads_elsewhere(path)


def request_elevated_repair(paths: list[Path]) -> bool:
    """Relaunch this program with --repair-permissions via a UAC consent
    prompt, wait for it to finish, and report whether it succeeded."""
    if sys.platform != "win32":
        return True

    try:
        from win32com.shell import shell, shellcon
        import win32con
        import win32event
        import win32process
    except Exception as e:
        logger.warning(f"UAC-Relaunch-Module nicht verfügbar: {e}")
        return False

    joined = ";".join(str(p) for p in paths)
    # Tell the elevated child who to repair *for*: if the UAC prompt is answered
    # with another administrator's credentials, the child runs as that account
    # and would otherwise take the folder away from the user who owns it.
    sid = _current_user_sid()
    sid_arg = ""
    if sid is not None:
        try:
            sid_arg = f' "{win32security.ConvertSidToStringSid(sid)}"'
        except Exception:
            sid_arg = ""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = f'--repair-permissions "{joined}"{sid_arg}'
    else:
        exe = sys.executable
        script = os.path.abspath(sys.argv[0])
        params = f'"{script}" --repair-permissions "{joined}"{sid_arg}'

    try:
        proc_info = shell.ShellExecuteEx(
            nShow=win32con.SW_HIDE,
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS,
            lpVerb="runas",
            lpFile=exe,
            lpParameters=params,
        )
    except Exception as e:
        # Includes the user declining the UAC prompt (ERROR_CANCELLED).
        logger.warning(f"UAC-Elevation abgelehnt oder fehlgeschlagen: {e}")
        return False

    hproc = proc_info["hProcess"]
    try:
        win32event.WaitForSingleObject(hproc, 60_000)
        exit_code = win32process.GetExitCodeProcess(hproc)
    finally:
        win32api.CloseHandle(hproc)
    return exit_code == 0


def run_startup_check(root: Path) -> None:
    """
    Best-effort: detect a data folder we can no longer use — because an older
    version wrote a DACL that locked us out, or because an install/update left
    the files owned by another account — and fix it before init_db() runs.
    Checked non-recursively (the folder itself plus its direct children), which
    is cheap and enough for this app's flat data folder.

    Repair order matters. Rewriting the DACL needs WRITE_DAC, which the owner
    always holds implicitly, so try that in-process first: in the common case
    (our own files, bad permissions) it fixes everything with no UAC prompt at
    all. The user is only asked for elevation when the folder is still
    unusable afterwards, i.e. when ownership really is the problem — an owner
    that merely differs while everything works is left alone rather than
    turned into a prompt on every start. Never raises — if everything fails,
    database.py's own best-effort hardening still degrades to a warning,
    exactly as before.
    """
    if sys.platform != "win32":
        return

    try:
        if not root.exists():
            return

        blocked = not is_accessible(root)
        if not blocked and not any(
            owner_mismatch(p) for p in [root] + _children(root)
        ):
            return

        logger.warning(
            f"Datenordner nicht nutzbar (Rechte/Eigentümer): {root} "
            f"(blockiert={blocked})"
        )

        from src.database import _set_secure_permissions

        # Step 1 – unelevated DACL repair. Works whenever we still own the
        # files, which covers the self-lockout older versions produced.
        # The folder goes first: while its DACL is broken its contents cannot
        # even be listed, so the children are only reachable afterwards.
        def unlock(p: Path) -> None:
            try:
                _set_secure_permissions(p)
            except Exception as e:
                logger.debug(f"ACL-Selbstreparatur fehlgeschlagen für {p}: {e}")

        unlock(root)
        for child in _children(root):
            unlock(child)
        if is_accessible(root):
            logger.info("Rechte-Reparatur ohne Elevation erfolgreich.")
            return

        # Step 2 – ownership is wrong, which only an elevated token can change.
        from src.i18n import tr
        from src.ui.dialogs.styled_message_box import StyledMessageBox

        confirmed = StyledMessageBox.question(
            None,
            tr("permrepair.title"),
            tr("permrepair.body"),
            yes_text=tr("dialog.yes"),
            no_text=tr("dialog.no"),
        )
        if not confirmed:
            logger.info("Nutzer hat die Rechte-Reparatur abgelehnt.")
            return

        ok = repair_owner([root]) if is_elevated() else request_elevated_repair([root])
        logger.info(f"Rechte-Reparatur {'erfolgreich' if ok else 'fehlgeschlagen'}.")
    except Exception as e:
        logger.error(f"Rechte-Reparatur-Check fehlgeschlagen: {e}")
