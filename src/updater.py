"""
updater.py – Update check, installer download and deferred installation.

Update strategy (since 1.5.4):
    Only the Windows *installer* (Setup exe from the GitHub release) is
    downloaded, never the portable exe. Swapping the running exe in place was
    unreliable — the file is locked while the app runs, and an installed copy
    usually lives in a directory the user may not write to, so the swap failed
    silently and the old version started again.

    Instead the installer is stored in %APPDATA%\\SSHWinManager\\updates together
    with a small marker file (pending_update.json). If the user arms the update,
    the *next* program start hands over to the installer and quits.

Handover (since 1.6.1):
    The app starts the installer itself, silently, and exits. The installer
    waits for the app's processes to end (/WAITPID), installs, and starts the
    app again afterwards (/RELAUNCH) — also when the installation failed. Its
    log goes to updates\\install.log.

    Up to 1.6.0 a hidden cmd script did the waiting. It inherited the invalid
    standard handles of this windowed app and died at its first `find`, so the
    installer never ran.
"""

import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from packaging import version
from PyQt6.QtCore import QObject, pyqtSignal

from src.app_logger import logger

GITHUB_API_URL = "https://api.github.com/repos/gregorkrebs/neosshwinmanager/releases/latest"
# Release assets are only ever fetched from this repository's releases.
_RELEASE_HOST = "github.com"
_RELEASE_PATH_PREFIX = "/gregorkrebs/neosshwinmanager/releases/download/"
# The changelog as released: all versions between the running and the new one.
CHANGELOG_URL = "https://raw.githubusercontent.com/gregorkrebs/NeoSSHWinManager/{tag}/CHANGELOG.md"

_MARKER_NAME = "pending_update.json"
_ATTEMPT_NAME = "update_attempt.json"
_LOG_NAME = "install.log"
# Helper script of 1.5.4–1.6.0; removed when found.
_LEGACY_SCRIPT_NAME = "run_update.cmd"


# ── Integrity helpers ───────────────────────────────────────────────────────

def is_release_asset_url(url: str) -> bool:
    """True for an https download URL of an asset of this repository's releases."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return (parts.scheme == "https"
            and (parts.hostname or "").lower() == _RELEASE_HOST
            and parts.path.lower().startswith(_RELEASE_PATH_PREFIX))


def safe_asset_file_name(name: str) -> str | None:
    """The asset name as a plain .exe file name, or None if it is anything else."""
    name = (name or "").strip()
    if (not name or name != os.path.basename(name.replace("\\", "/"))
            or ":" in name or name.startswith(".") or not name.lower().endswith(".exe")):
        return None
    return name


def file_sha256(path: str) -> str:
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def _inside_updates_dir(path: str) -> bool:
    try:
        target = Path(path).resolve()
        base = updates_dir().resolve()
    except OSError:
        return False
    return target.parent == base


# ── Pending-update bookkeeping ──────────────────────────────────────────────

def updates_dir() -> Path:
    """Directory holding a downloaded installer and its marker file."""
    appdata = os.environ.get("APPDATA", str(Path.home()))
    return Path(appdata) / "SSHWinManager" / "updates"


def _marker_path() -> Path:
    return updates_dir() / _MARKER_NAME


def read_pending_update() -> dict | None:
    """
    Raw pending-update record, or None if there is none / the installer file
    is gone. Does not compare versions — see get_pending_update().
    """
    try:
        with open(_marker_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    installer = data.get("installer_path", "")
    if not installer or not os.path.isfile(installer):
        return None
    return data


def get_pending_update(current_version: str) -> dict | None:
    """
    Pending update that is actually newer than the running version.
    A record for a version we are already running is stale (the update went
    through) and gets cleaned up.
    """
    data = read_pending_update()
    if not data:
        return None
    try:
        if version.parse(str(data.get("version", "0"))) <= version.parse(str(current_version)):
            logger.info("Pending update is not newer than the running version — cleaning up.")
            clear_pending_update()
            return None
    except Exception:
        return None
    return data


def save_pending_update(version_str: str, installer_path: str, asset_name: str,
                        changelog: str = "", install_on_next_start: bool = True,
                        sha256: str = "") -> None:
    """Remember a downloaded installer so later starts/checks can find it."""
    record = {
        "version": version_str,
        "installer_path": str(installer_path),
        "asset_name": asset_name,
        # Verified at download time; checked again right before the start.
        "sha256": sha256,
        # Kept so the dialog can show release notes without asking GitHub again.
        "changelog": changelog,
        "install_on_next_start": bool(install_on_next_start),
    }
    try:
        updates_dir().mkdir(parents=True, exist_ok=True)
        with open(_marker_path(), "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
    except Exception as e:
        logger.error(f"Failed to write pending-update marker: {e}")


def set_install_on_next_start(enabled: bool) -> bool:
    """Arm/disarm the installer for the next program start. Returns success."""
    data = read_pending_update()
    if not data:
        return False
    data["install_on_next_start"] = bool(enabled)
    try:
        with open(_marker_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        logger.info(f"Update install-on-next-start set to {bool(enabled)}.")
        return True
    except Exception as e:
        logger.error(f"Failed to update pending-update marker: {e}")
        return False


def clear_pending_update() -> None:
    """Drop the marker and any downloaded installer."""
    data = read_pending_update()
    # Only ever delete inside the updates folder, whatever the marker says.
    if data and _inside_updates_dir(data["installer_path"]):
        try:
            os.remove(data["installer_path"])
        except Exception:
            pass
    try:
        os.remove(_marker_path())
    except Exception:
        pass


# ── Did the update actually happen? ─────────────────────────────────────────

def _attempt_path() -> Path:
    return updates_dir() / _ATTEMPT_NAME


def record_update_attempt(from_version: str, to_version: str) -> None:
    """
    Remember that we handed over to the installer.

    Whether the update really went through can only be told on the next start:
    if the app now runs the new version, it worked. The installer reports
    nothing back, and the pending-update record is gone by then — the helper
    script deletes the installer once it finished.
    """
    record = {
        "from_version": str(from_version),
        "to_version": str(to_version),
        "started_at": int(time.time()),
    }
    try:
        updates_dir().mkdir(parents=True, exist_ok=True)
        with open(_attempt_path(), "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
    except Exception as e:
        logger.warning(f"Failed to write update-attempt marker: {e}")


def take_update_attempt() -> dict | None:
    """
    Read the attempt record and drop it — it is evaluated exactly once.

    A stale record (older than a week) is discarded without a verdict: the
    machine may have been off in between, and a late "installed" would land in
    the wrong day's statistics.
    """
    try:
        with open(_attempt_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    finally:
        try:
            os.remove(_attempt_path())
        except Exception:
            pass

    if not isinstance(data, dict) or not data.get("to_version"):
        return None
    if time.time() - int(data.get("started_at", 0)) > 7 * 86400:
        logger.info("Discarding stale update-attempt marker.")
        return None
    return data


# ── Handover to the installer ───────────────────────────────────────────────

def _app_pids() -> list[int]:
    """
    The processes the installer has to wait for: this one and, in a onefile
    build, the bootloader that started it. The bootloader keeps the exe locked
    until it has removed its temp folder, a few seconds after this process.
    """
    pids = [os.getpid()]
    try:
        import psutil
        parent = psutil.Process(os.getppid())
        if os.path.normcase(parent.exe()) == os.path.normcase(sys.executable):
            pids.append(parent.pid)
    except Exception:
        pass
    return pids


def installer_command(installer: str, app_exe: str, pids: list[int], log_path: str) -> list[str]:
    """
    Command line for the handover. /WAITPID and /RELAUNCH are handled by the
    installer's [Code] section (installer/NeoSSHWinManager.iss).
    """
    return [
        installer,
        "/SILENT",                  # progress window only, no wizard pages
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",       # safety net if files are still in use
        "/WAITPID=" + ",".join(str(p) for p in pids),
        "/RELAUNCH=" + app_exe,
        "/LOG=" + log_path,
    ]


def installer_environment(environ=None) -> dict[str, str]:
    """
    This app's environment without the PyInstaller onefile variables (_PYI_*).

    The installer hands its environment down to the app it relaunches. With
    these variables the new app — same exe path — takes itself for a child of
    this process and loads its Python DLL from our temp folder, which is gone
    by then ("Failed to load Python DLL"). Up to 1.7.0 they were passed on.
    """
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if not k.upper().startswith("_PYI_")}


def launch_pending_installer(record: dict, from_version: str = "") -> bool:
    """
    Start the installer silently. It waits for this app to exit, installs, and
    starts the app again afterwards (also when the installation failed). The
    caller must quit right after this returns True.

    `from_version` is only used for the statistics marker — pass the running
    version so the next start can tell whether the update took effect.
    """
    installer = str(record.get("installer_path", ""))
    if not installer or not os.path.isfile(installer):
        logger.warning("launch_pending_installer: installer file is missing.")
        return False

    # The installer waited in a user-writable folder since the download.
    # Start it only from there and only if it is still the verified file.
    if not _inside_updates_dir(installer):
        logger.error("launch_pending_installer: installer is outside the updates folder — refused.")
        clear_pending_update()
        return False
    expected = str(record.get("sha256", "")).lower()
    try:
        actual = file_sha256(installer)
    except OSError as e:
        logger.error(f"launch_pending_installer: installer cannot be read: {e}")
        return False
    if not expected or not hmac.compare_digest(actual, expected):
        logger.error("launch_pending_installer: installer does not match its verified SHA-256 — refused.")
        clear_pending_update()
        return False

    if not getattr(sys, "frozen", False):
        logger.info("Not running as a frozen exe — skipping installer handover.")
        return False

    try:
        os.remove(updates_dir() / _LEGACY_SCRIPT_NAME)
    except OSError:
        pass

    cmd = installer_command(installer, sys.executable, _app_pids(), str(updates_dir() / _LOG_NAME))
    # This is a windowed app without standard handles; a child that inherits
    # them can fail on its first read or write, so hand it valid ones.
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True, env=installer_environment())
    flags = subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        try:
            # Outlive this app even if it runs inside a job that is closed on exit.
            subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **kwargs)
    except Exception as e:
        logger.error(f"Failed to start the update installer: {e}")
        return False

    record_update_attempt(from_version, str(record.get("version", "")))
    logger.info(f"Update handover: {' '.join(cmd)}")
    return True


def maybe_install_pending_update(current_version: str) -> bool:
    """
    Startup hook. Returns True if the installer was handed over and the caller
    must exit immediately (the helper restarts the app afterwards).

    Call this as early as possible — after the single-instance check, before
    the database and the main window are touched.
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False

    try:
        record = get_pending_update(current_version)
    except Exception as e:
        logger.warning(f"Pending update check failed: {e}")
        return False

    if not record or not record.get("install_on_next_start"):
        return False

    # Disarm *before* handing over: if the installer crashes or the user keeps
    # cancelling, the app must not get stuck in an install loop. The record
    # itself stays, so the user can re-arm it from the update dialog.
    set_install_on_next_start(False)

    return launch_pending_installer(record, from_version=current_version)


# ── Release notes ───────────────────────────────────────────────────────────

_SECTION_RE = re.compile(r"^## \[(?P<version>[^\]]+)\](?P<rest>.*)$", re.M)


def clean_release_notes(text: str) -> str:
    """
    Markdown for the update dialog: without the collapsible technical details
    (<details>…</details>) and without horizontal rules.
    """
    text = re.sub(r"<details>.*?</details>", "", text or "", flags=re.S | re.I)
    lines = [line for line in text.splitlines() if line.strip() != "---"]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def notes_between(changelog: str, current: str, latest: str) -> str:
    """
    The CHANGELOG.md sections of every version newer than `current` up to and
    including `latest`, newest first, cleaned for the update dialog.
    """
    try:
        low, high = version.parse(current), version.parse(latest)
    except version.InvalidVersion:
        return ""
    sections = list(_SECTION_RE.finditer(changelog))
    parts = []
    for i, m in enumerate(sections):
        try:
            v = version.parse(m.group("version"))
        except version.InvalidVersion:
            continue                                   # e.g. "Unreleased"
        if low < v <= high:
            end = sections[i + 1].start() if i + 1 < len(sections) else len(changelog)
            body = changelog[m.end():end]
            parts.append(f"## Version {m.group('version')}{m.group('rest')}\n{body}")
    return clean_release_notes("\n\n".join(parts))


def fetch_release_notes(tag: str, current: str, latest: str, release_body: str) -> str:
    """
    Notes for everything between the running and the new version, taken from
    the released CHANGELOG.md; the release body if that cannot be read.
    """
    try:
        req = urllib.request.Request(CHANGELOG_URL.format(tag=tag),
                                     headers={"User-Agent": "NeoSSHWinManager-Updater"})
        with urllib.request.urlopen(req, timeout=10) as response:
            notes = notes_between(response.read().decode("utf-8", errors="replace"), current, latest)
        if notes:
            return notes
    except Exception as e:
        logger.info(f"Changelog not available, using the release notes: {e}")
    return clean_release_notes(release_body) or "No changelog available."


# ── Update check / download ─────────────────────────────────────────────────

class UpdaterManager(QObject):
    # version, changelog, download_url, obj_type ("installer" | "browser")
    update_available = pyqtSignal(str, str, str, str)
    no_update_available = pyqtSignal()
    check_failed = pyqtSignal(str)
    download_progress = pyqtSignal(int)
    download_finished = pyqtSignal(bool, str)  # success, path or error message

    def __init__(self, current_version: str):
        super().__init__()
        self.current_version = current_version
        self.update_file_path = None
        self.latest_version = ""
        self._asset_name = ""
        self._changelog = ""
        self._checksum_url = ""
        self._is_downloading = False

    def pending_update(self) -> dict | None:
        """Already downloaded installer for a newer version, if any."""
        return get_pending_update(self.current_version)

    def check_for_updates_async(self):
        """Checks in the background whether a new version is available."""
        def _worker():
            # The signed notices come first, so the update window that may
            # follow can already show them (see src/update_policy.py). Never
            # raises, and a missing file only means no notice.
            from src import update_policy
            update_policy.refresh(self.current_version)
            try:
                req = urllib.request.Request(GITHUB_API_URL, headers={"User-Agent": "NeoSSHWinManager-Updater"})
                with urllib.request.urlopen(req, timeout=10) as response:
                    data = json.loads(response.read().decode())

                latest_version_tag = data.get("tag_name", "").lstrip("v")
                if not latest_version_tag:
                    self.check_failed.emit("GitHub API returned no tag_name")
                    return

                # Compare versions using packaging.version for proper semantic versioning
                if version.parse(latest_version_tag) > version.parse(self.current_version):
                    changelog = fetch_release_notes(data.get("tag_name", ""), self.current_version,
                                                    latest_version_tag, data.get("body") or "")
                    download_url = ""
                    asset_name = ""
                    checksum_url = ""
                    obj_type = "browser"

                    # Only the installer is a valid auto-update target; the
                    # portable exe cannot replace an installed copy.
                    for asset in data.get("assets", []):
                        name = asset.get("name", "")
                        low = name.lower()
                        url = asset.get("browser_download_url", "")
                        if not is_release_asset_url(url):
                            continue
                        if (low.endswith(".exe") and "setup" in low and not download_url
                                and safe_asset_file_name(name)):
                            download_url = url
                            asset_name = name
                            obj_type = "installer"
                        if name in ("sha256sums.txt", "checksums.txt", "SHA256SUMS"):
                            checksum_url = url

                    if not download_url:
                        # No installer in this release — send the user to the release page.
                        download_url = data.get("html_url", "")
                        obj_type = "browser"
                        logger.warning("Release has no Setup asset — falling back to browser download.")

                    self.latest_version = latest_version_tag
                    self._asset_name = asset_name
                    self._changelog = changelog
                    self._checksum_url = checksum_url
                    self.update_available.emit(latest_version_tag, changelog, download_url, obj_type)
                else:
                    self.no_update_available.emit()

            except Exception as e:
                logger.warning(f"Failed to check for updates: {e}")
                try:
                    self.check_failed.emit(str(e))
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def download_update_async(self, download_url: str):
        if self._is_downloading:
            return
        self._is_downloading = True

        def _worker():
            try:
                target_dir = updates_dir()
                target_dir.mkdir(parents=True, exist_ok=True)

                # A previously downloaded installer of another version is dead weight.
                clear_pending_update()

                if not is_release_asset_url(download_url):
                    raise ValueError("Download URL is not a release asset of this project")
                file_name = safe_asset_file_name(self._asset_name or "NeoSSHWinManager-Setup.exe")
                if not file_name:
                    raise ValueError(f"Unexpected installer name: {self._asset_name!r}")
                self.update_file_path = str(target_dir / file_name)

                req = urllib.request.Request(download_url, headers={"User-Agent": "NeoSSHWinManager-Updater"})
                with urllib.request.urlopen(req, timeout=15) as response:
                    total_size = int(response.headers.get('Content-Length', 0))
                    downloaded = 0
                    chunk_size = 8192

                    with open(self.update_file_path, "wb") as f:
                        while True:
                            buffer = response.read(chunk_size)
                            if not buffer:
                                break
                            f.write(buffer)
                            downloaded += len(buffer)
                            if total_size > 0:
                                percent = int((downloaded / total_size) * 100)
                                self.download_progress.emit(percent)

                sha256 = self._verify_checksum()

                save_pending_update(
                    self.latest_version,
                    self.update_file_path,
                    file_name,
                    changelog=self._changelog,
                    install_on_next_start=True,
                    sha256=sha256,
                )
                self.download_finished.emit(True, self.update_file_path)
            except Exception as e:
                logger.error(f"Download failed: {e}")
                try:
                    if self.update_file_path and os.path.exists(self.update_file_path):
                        os.remove(self.update_file_path)
                except Exception:
                    pass
                self.update_file_path = None
                self.download_finished.emit(False, str(e))
            finally:
                self._is_downloading = False

        threading.Thread(target=_worker, daemon=True).start()

    def _verify_checksum(self) -> str:
        """
        SECURITY: verify the SHA-256 of the download against the release's
        checksum file and return it. Fails closed: without a checksum file, a
        matching entry or on any error the download is discarded — an
        installer that cannot be verified is never kept for installation.
        """
        checksum_url = self._checksum_url
        if not checksum_url or not is_release_asset_url(checksum_url):
            raise ValueError("The release has no checksum file — the installer cannot be verified.")

        cs_req = urllib.request.Request(checksum_url, headers={"User-Agent": "NeoSSHWinManager-Updater"})
        with urllib.request.urlopen(cs_req, timeout=10) as cs_resp:
            checksums_text = cs_resp.read(1024 * 1024).decode('utf-8', errors='replace')

        actual_hex = file_sha256(self.update_file_path)

        # Format: "<hash>  <filename>"
        file_name = os.path.basename(self.update_file_path)
        expected_hex = None
        for line in checksums_text.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1].lstrip('*') == file_name:
                expected_hex = parts[0].lower()
                break

        if expected_hex is None:
            raise ValueError("The checksum file has no entry for the installer — it cannot be verified.")
        if not hmac.compare_digest(actual_hex, expected_hex):
            raise ValueError(f"SHA-256 mismatch: expected {expected_hex}, got {actual_hex}")
        logger.info("Update integrity verified via SHA-256.")
        return actual_hex
