"""
prereq_installer.py – Install WinFsp and SSHFS-Win from inside the app.

Drives need both programs. When one is missing, the app offers two ways to
install it, because either can fail on a given PC (an outdated WinFsp is
updated the first way, see src/ui/dialogs/winfsp_update_dialog.py):

  * Setup: download the official MSI setups from the projects' GitHub
    releases, check their Authenticode signature and start them one after the
    other with their normal setup windows (WinFsp first: SSHFS-Win needs it).
  * winget: open PowerShell with the winget command already typed in. The
    user reads it and presses Enter; nothing runs without that.

No Qt in here: the dialog (src/ui/dialogs/prereq_dialog.py) runs
install_with_setups() in a thread and shows its progress.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from src.app_logger import logger


@dataclass(frozen=True)
class Component:
    key: str            # key in SSHFSController.get_install_status()
    name: str
    repo: str           # GitHub owner/name of the official releases
    winget_id: str
    page: str           # download page for a manual installation
    asset: re.Pattern   # file name of the MSI in a release


WINFSP = Component(
    "winfsp", "WinFsp", "winfsp/winfsp", "WinFsp.WinFsp",
    "https://winfsp.dev/rel/", re.compile(r"winfsp-\d+\.\d+\.\d+\.msi"))
# The app is a 64-bit program, so Windows is 64-bit too (on ARM64 the x64
# setup runs emulated; SSHFS-Win has no ARM64 build).
SSHFS_WIN = Component(
    "sshfs_win", "SSHFS-Win", "winfsp/sshfs-win", "SSHFS-Win.SSHFS-Win",
    "https://github.com/winfsp/sshfs-win/releases/latest",
    re.compile(r"sshfs-win-\d+\.\d+\.\d+-x64\.msi"))
# Install order: SSHFS-Win needs WinFsp.
COMPONENTS = (WINFSP, SSHFS_WIN)

# Publisher of WinFsp and SSHFS-Win (Bill Zissimopoulos' company). A setup
# signed by anyone else is deleted and never started.
TRUSTED_SIGNERS = ("navimatics llc",)

_API_URL = "https://api.github.com/repos/{repo}/releases/latest"
_USER_AGENT = "NeoSSHWinManager"
# Both setups are a few MB; anything far larger is not one of them.
_MAX_SETUP_SIZE = 64 * 1024 * 1024

# msiexec exit codes
_MSI_OK = 0
_MSI_CANCELLED = 1602
_MSI_REBOOT = (3010, 1641)


class SetupError(Exception):
    """A failure the dialog shows as tr(key, **params)."""

    def __init__(self, key: str, **params):
        super().__init__(key)
        self.key = key
        self.params = params


def missing_components(status: dict) -> list[Component]:
    """The components *status* (from get_install_status) lacks, in install order."""
    return [c for c in COMPONENTS if not status.get(c.key)]


# ── winget in PowerShell ─────────────────────────────────────────────────────

def winget_command(components) -> str:
    """One line for PowerShell 5.1 (no &&): the winget installs, in order."""
    return "; ".join(f"winget install --id {c.winget_id} -e" for c in components)


def winget_available() -> bool:
    return shutil.which("winget") is not None


# PowerShell ends a single-quoted string at the apostrophe and at the
# typographic single quotes; each is doubled (hints come from translations).
_PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")


def _ps_quote(value: str) -> str:
    return "'" + "".join(c + c if c in _PS_SINGLE_QUOTES else c for c in value) + "'"


def powershell_script(command: str, hint: str) -> str:
    """
    Script that prints *hint* and types *command* into the prompt without
    running it. PSReadLine inserts the text once it waits for input (its
    OnIdle event); without PSReadLine the command is printed instead.
    A line break would run the command, so control characters are refused.
    """
    if _CONTROL_CHARS.search(command) or _CONTROL_CHARS.search(hint):
        raise ValueError("control character in command or hint")
    cmd = _ps_quote(command)
    return (
        f"Write-Host {_ps_quote(hint)} -ForegroundColor Cyan\n"
        "if (Get-Module PSReadLine) {\n"
        "    $null = Register-EngineEvent -SourceIdentifier PowerShell.OnIdle -MaxTriggerCount 1 "
        f"-Action {{ [Microsoft.PowerShell.PSConsoleReadLine]::Insert({cmd}) }}\n"
        "} else {\n"
        f"    Write-Host {cmd}\n"
        "}\n"
    )


def _system32(name: str) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return os.path.join(root, "System32", name)


def _child_environment() -> dict[str, str]:
    """This app's environment without the PyInstaller variables (see updater)."""
    from src.updater import installer_environment
    return installer_environment()


def open_powershell(command: str, hint: str) -> None:
    """
    Open a Windows PowerShell window in the user's folder with *command*
    typed in. A short prompt there keeps the line from wrapping: a wrapped
    line PSReadLine typed in while Windows Terminal resized the new window
    was drawn twice.
    """
    script = powershell_script(command, hint)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    exe = _system32(r"WindowsPowerShell\v1.0\powershell.exe")
    if not os.path.isfile(exe):
        exe = "powershell.exe"
    home = os.path.expanduser("~")
    subprocess.Popen(
        [exe, "-NoExit", "-NoProfile", "-EncodedCommand", encoded],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        cwd=home if os.path.isdir(home) else None,
        env=_child_environment(),
        close_fds=True,
    )


# ── Download ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SetupFile:
    component: Component
    name: str
    url: str
    size: int
    sha256: str         # from GitHub's asset digest; "" for old releases


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise urllib.error.HTTPError(newurl, code, "redirect away from https refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnlyRedirects)


def _open(url: str, timeout: int):
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    return _opener.open(request, timeout=timeout)


def is_release_url(url: str, component: Component) -> bool:
    """True for an https download of an asset of *component*'s own releases."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    return (parts.scheme == "https"
            and (parts.hostname or "").lower() == "github.com"
            and parts.path.lower().startswith(f"/{component.repo}/releases/download/".lower()))


def pick_setup(component: Component, release: dict) -> SetupFile:
    """The MSI of *component* in a GitHub release (JSON of the releases API)."""
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not component.asset.fullmatch(name) or not is_release_url(url, component):
            continue
        digest = str(asset.get("digest") or "").lower()
        sha256 = digest[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else ""
        return SetupFile(component, name, url, int(asset.get("size") or 0), sha256)
    raise SetupError("prereq.setup.no_setup", name=component.name)


def find_setup(component: Component) -> SetupFile:
    """The setup of the latest release (pre-releases are not 'latest')."""
    try:
        with _open(_API_URL.format(repo=component.repo), timeout=15) as response:
            release = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise SetupError("prereq.setup.download_failed", name=component.name, error=str(e)) from e
    return pick_setup(component, release)


def download(setup: SetupFile, folder: str, progress: Callable[[int], None]) -> str:
    """Download *setup* into *folder*; checks size and GitHub's SHA-256."""
    path = os.path.join(folder, setup.name)
    digest = hashlib.sha256()
    received = 0
    try:
        with _open(setup.url, timeout=30) as response, open(path, "wb") as out:
            total = int(response.headers.get("Content-Length") or setup.size or 0)
            if total > _MAX_SETUP_SIZE:
                raise SetupError("prereq.setup.download_failed", name=setup.component.name,
                                 error=f"{total} bytes")
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                received += len(chunk)
                if received > _MAX_SETUP_SIZE:
                    raise SetupError("prereq.setup.download_failed", name=setup.component.name,
                                     error=f"more than {_MAX_SETUP_SIZE} bytes")
                digest.update(chunk)
                out.write(chunk)
                if total:
                    progress(min(100, received * 100 // total))
    except OSError as e:
        raise SetupError("prereq.setup.download_failed", name=setup.component.name, error=str(e)) from e
    if setup.size and received != setup.size:
        raise SetupError("prereq.setup.download_failed", name=setup.component.name,
                         error=f"{received} of {setup.size} bytes")
    if setup.sha256 and not hmac.compare_digest(digest.hexdigest(), setup.sha256):
        raise SetupError("prereq.setup.bad_file", name=setup.component.name)
    return path


# ── Signature ────────────────────────────────────────────────────────────────

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD), ("pcwszFilePath", wintypes.LPCWSTR),
                ("hFile", wintypes.HANDLE), ("pgKnownSubject", ctypes.POINTER(_GUID))]


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", wintypes.DWORD),
                ("fdwRevocationChecks", wintypes.DWORD), ("dwUnionChoice", wintypes.DWORD),
                ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)), ("dwStateAction", wintypes.DWORD),
                ("hWVTStateData", wintypes.HANDLE), ("pwszURLReference", wintypes.LPCWSTR),
                ("dwProvFlags", wintypes.DWORD), ("dwUIContext", wintypes.DWORD),
                ("pSignatureSettings", ctypes.c_void_p)]


class _CRYPT_PROVIDER_CERT(ctypes.Structure):
    # Only the leading fields; the struct is never allocated here.
    _fields_ = [("cbStruct", wintypes.DWORD), ("pCert", ctypes.c_void_p)]


# WINTRUST_ACTION_GENERIC_VERIFY_V2 = {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
_VERIFY_V2 = _GUID(0x00AAC56B, 0xCD44, 0x11D0,
                   (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
_WTD_UI_NONE = 2
_WTD_REVOKE_NONE = 0
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
_CERT_NAME_SIMPLE_DISPLAY_TYPE = 4


def authenticode_signer(path: str) -> str | None:
    """
    The signer of *path* if Windows trusts its Authenticode signature
    (WinVerifyTrust, the check behind "Verified publisher"), else None.
    """
    wintrust = ctypes.WinDLL("wintrust")
    crypt32 = ctypes.WinDLL("crypt32")
    verify = wintrust.WinVerifyTrust
    verify.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), ctypes.c_void_p]
    verify.restype = wintypes.LONG
    prov_data = wintrust.WTHelperProvDataFromStateData
    prov_data.argtypes = [wintypes.HANDLE]
    prov_data.restype = ctypes.c_void_p
    signer_of = wintrust.WTHelperGetProvSignerFromChain
    signer_of.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    signer_of.restype = ctypes.c_void_p
    cert_of = wintrust.WTHelperGetProvCertFromChain
    cert_of.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    cert_of.restype = ctypes.POINTER(_CRYPT_PROVIDER_CERT)
    name_of = crypt32.CertGetNameStringW
    name_of.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                        wintypes.LPWSTR, wintypes.DWORD]
    name_of.restype = wintypes.DWORD

    file_info = _WINTRUST_FILE_INFO(ctypes.sizeof(_WINTRUST_FILE_INFO), path, None, None)
    data = _WINTRUST_DATA()
    data.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    data.dwUIChoice = _WTD_UI_NONE
    data.fdwRevocationChecks = _WTD_REVOKE_NONE
    data.dwUnionChoice = _WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(file_info)
    data.dwStateAction = _WTD_STATEACTION_VERIFY
    result = verify(None, ctypes.byref(_VERIFY_V2), ctypes.byref(data))
    try:
        if result != 0:
            logger.warning(f"Setup signature not trusted: {path} (0x{result & 0xFFFFFFFF:08X})")
            return None
        provider = prov_data(data.hWVTStateData)
        signer = signer_of(provider, 0, False, 0) if provider else None
        cert = cert_of(signer, 0) if signer else None
        if not cert or not cert.contents.pCert:
            return None
        buf = ctypes.create_unicode_buffer(256)
        name_of(cert.contents.pCert, _CERT_NAME_SIMPLE_DISPLAY_TYPE, 0, None, buf, len(buf))
        return buf.value or None
    finally:
        data.dwStateAction = _WTD_STATEACTION_CLOSE
        verify(None, ctypes.byref(_VERIFY_V2), ctypes.byref(data))


def is_trusted_setup(path: str) -> bool:
    signer = authenticode_signer(path)
    logger.info(f"Setup {os.path.basename(path)} signed by {signer!r}")
    return bool(signer) and signer.casefold() in TRUSTED_SIGNERS


_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_INVALID_HANDLE = wintypes.HANDLE(-1).value


def _hold_read_only(path: str) -> int:
    """
    Open *path* so nobody can write to it while it is open. The signature is
    checked after this, so msiexec starts exactly the file that was checked.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(path, _GENERIC_READ, _FILE_SHARE_READ, None, _OPEN_EXISTING, 0, None)
    if not handle or handle == _INVALID_HANDLE:
        raise OSError(ctypes.get_last_error(), "cannot lock the setup file", path)
    return handle


def _close(handle: int) -> None:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle(handle)


# ── Install ──────────────────────────────────────────────────────────────────

def run_setup(path: str) -> int:
    """Start the MSI with its normal setup windows; msiexec's exit code."""
    proc = subprocess.Popen(
        [_system32("msiexec.exe"), "/i", path],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=_child_environment(), close_fds=True,
    )
    return proc.wait()


# progress(stage, component, percent): stage is "download" (percent 0–100),
# "verify" or "install" (percent -1).
Progress = Callable[[str, Component, int], None]


def install_with_setups(components, progress: Progress,
                        before_install: Callable[[], None] | None = None) -> bool:
    """
    Download, check and run the setups of *components*, in order. Returns
    True if Windows wants a restart. Raises SetupError; nothing is started
    unless every setup was downloaded and is signed by the WinFsp publisher.

    *before_install* runs once everything is ready, right before the first
    setup starts; a SetupError it raises keeps the setups from starting.
    """
    folder = tempfile.mkdtemp(prefix="neossh-setup-")
    handles = []
    try:
        ready = []
        for component in components:
            progress("download", component, 0)
            setup = find_setup(component)
            path = download(setup, folder, lambda p, c=component: progress("download", c, p))
            progress("verify", component, -1)
            try:
                handles.append(_hold_read_only(path))
            except OSError as e:
                raise SetupError("prereq.setup.download_failed", name=component.name, error=str(e)) from e
            if not is_trusted_setup(path):
                raise SetupError("prereq.setup.bad_signature", name=component.name)
            ready.append((component, path))

        if before_install is not None:
            before_install()
        reboot = False
        for component, path in ready:
            progress("install", component, -1)
            try:
                code = run_setup(path)
            except OSError as e:
                raise SetupError("prereq.setup.failed", name=component.name, code=str(e)) from e
            logger.info(f"Setup of {component.name} ended with {code}")
            if code in _MSI_REBOOT:
                reboot = True
            elif code == _MSI_CANCELLED:
                raise SetupError("prereq.setup.cancelled", name=component.name)
            elif code != _MSI_OK:
                raise SetupError("prereq.setup.failed", name=component.name, code=code)
        return reboot
    finally:
        for handle in handles:
            _close(handle)
        shutil.rmtree(folder, ignore_errors=True)
