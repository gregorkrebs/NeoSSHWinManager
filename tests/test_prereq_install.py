"""
tests/test_prereq_install.py – Installing WinFsp and SSHFS-Win from the app
(src/prereq_installer.py, src/ui/dialogs/prereq_dialog.py).
"""

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

from src import prereq_installer as pi
from src.prereq_installer import SSHFS_WIN, WINFSP, SetupError

ROOT = Path(__file__).resolve().parent.parent
LANGS = ("en", "de", "es", "fr", "pt-br", "ru", "nl", "ar", "ja", "zh-cn", "zh-tw")


def _catalog(lang):
    return json.loads((ROOT / "src" / "translations" / f"{lang}.json").read_text(encoding="utf-8"))


# ── what is missing, and the winget line ────────────────────────────────────

@pytest.mark.parametrize("status, keys", [
    ({"winfsp": False, "sshfs_win": False}, ["winfsp", "sshfs_win"]),
    ({"winfsp": True, "sshfs_win": False}, ["sshfs_win"]),
    ({"winfsp": False, "sshfs_win": True}, ["winfsp"]),
    ({"winfsp": True, "sshfs_win": True}, []),
])
def test_missing_components_in_install_order(status, keys):
    assert [c.key for c in pi.missing_components(status)] == keys


def test_winget_command_installs_winfsp_first():
    assert pi.winget_command([WINFSP, SSHFS_WIN]) == \
        "winget install --id WinFsp.WinFsp -e; winget install --id SSHFS-Win.SSHFS-Win -e"
    assert pi.winget_command([SSHFS_WIN]) == "winget install --id SSHFS-Win.SSHFS-Win -e"


# ── PowerShell with the command typed in ────────────────────────────────────

def test_script_types_the_command_without_running_it():
    script = pi.powershell_script("winget install --id WinFsp.WinFsp -e", "Press Enter")
    assert "Write-Host 'Press Enter'" in script
    assert "[Microsoft.PowerShell.PSConsoleReadLine]::Insert('winget install --id WinFsp.WinFsp -e')" in script
    # without PSReadLine the command is only printed
    assert "Write-Host 'winget install --id WinFsp.WinFsp -e'" in script
    assert "Invoke-Expression" not in script and "iex" not in script.lower().split()


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\x00b", "a\u2028b", "a\x1bb"])
def test_line_breaks_and_control_characters_are_refused(bad):
    # a line break typed into the prompt would run the command at once
    with pytest.raises(ValueError):
        pi.powershell_script(bad, "hint")
    with pytest.raises(ValueError):
        pi.powershell_script("cmd", bad)


def test_typographic_quotes_are_doubled():
    script = pi.powershell_script("x", "l\u2019installation 'a' \u2018b\u2019")
    assert "'l\u2019\u2019installation ''a'' \u2018\u2018b\u2019\u2019'" in script


@pytest.mark.skipif(not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_every_translated_hint_gives_a_valid_script(tmp_path):
    """Parse each script with PowerShell's own parser (no execution)."""
    command = pi.winget_command([WINFSP, SSHFS_WIN])
    paths = []
    for lang in LANGS:
        path = tmp_path / f"{lang}.ps1"
        path.write_text(pi.powershell_script(command, _catalog(lang)["prereq.winget.ps_hint"]),
                        encoding="utf-8-sig")
        paths.append(str(path))
    check = (
        "$bad = 0; foreach ($p in $env:NEO_SCRIPTS -split ';') {"
        " $t = $null; $e = $null;"
        " $ast = [System.Management.Automation.Language.Parser]::ParseFile($p, [ref]$t, [ref]$e);"
        " if ($e.Count) { $bad++; Write-Output \"$p $($e[0].Message)\" }"
        " $ins = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.StringConstantExpressionAst]"
        " -and $n.Parent -is [System.Management.Automation.Language.InvokeMemberExpressionAst]"
        " -and $n.Parent.Arguments -contains $n }, $true);"
        " if ($ins.Count -ne 1 -or $ins[0].Value -ne $env:NEO_COMMAND) { $bad++; Write-Output \"$p insert\" } };"
        " Write-Output \"bad=$bad\""
    )
    env = dict(os.environ, NEO_SCRIPTS=";".join(paths), NEO_COMMAND=command)
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", check],
                         capture_output=True, text=True, env=env, timeout=120).stdout
    assert out.strip().endswith("bad=0"), out


def test_open_powershell_starts_a_new_console_in_the_home_folder(monkeypatch):
    calls = []
    monkeypatch.setattr(pi.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\x")
    pi.open_powershell("winget install --id WinFsp.WinFsp -e", "hint")
    (args, kw), = calls
    assert args[0].lower().endswith(r"windowspowershell\v1.0\powershell.exe") or args[0] == "powershell.exe"
    assert args[1:4] == ["-NoExit", "-NoProfile", "-EncodedCommand"]
    script = base64.b64decode(args[4]).decode("utf-16-le")
    assert script == pi.powershell_script("winget install --id WinFsp.WinFsp -e", "hint")
    assert kw["creationflags"] & subprocess.CREATE_NEW_CONSOLE
    assert kw["cwd"] == os.path.expanduser("~")
    assert not any(k.startswith("_PYI_") for k in kw["env"])
    # no std handles of this windowed app: the console brings its own
    assert not {"stdin", "stdout", "stderr"} & set(kw)


# ── finding and downloading the setups ──────────────────────────────────────

def _asset(name, url, size=10, digest=None):
    return {"name": name, "browser_download_url": url, "size": size, "digest": digest}


def test_pick_setup_takes_the_x64_msi_of_the_project_itself():
    release = {"assets": [
        _asset("sshfs-win-3.5.20357-x86.msi",
               "https://github.com/winfsp/sshfs-win/releases/download/v3.5.20357/sshfs-win-3.5.20357-x86.msi"),
        _asset("sshfs-win-3.5.20357-x64.msi",
               "https://evil.example/winfsp/sshfs-win/releases/download/v3.5.20357/sshfs-win-3.5.20357-x64.msi"),
        _asset("sshfs-win-3.5.20357-x64.msi",
               "https://github.com/other/sshfs-win/releases/download/v1/sshfs-win-3.5.20357-x64.msi"),
        _asset("sshfs-win-3.5.20357-x64.msi",
               "http://github.com/winfsp/sshfs-win/releases/download/v3.5.20357/sshfs-win-3.5.20357-x64.msi"),
        _asset("sshfs-win-3.5.20357-x64.msi",
               "https://github.com/winfsp/sshfs-win/releases/download/v3.5.20357/sshfs-win-3.5.20357-x64.msi",
               5091328),
    ]}
    setup = pi.pick_setup(SSHFS_WIN, release)
    assert setup.url == "https://github.com/winfsp/sshfs-win/releases/download/v3.5.20357/sshfs-win-3.5.20357-x64.msi"
    assert setup.size == 5091328 and setup.sha256 == ""


def test_pick_setup_reads_githubs_digest_and_skips_other_files():
    digest = "36ce01f9eedbbe6842b7fb4bedc79d7d4f71983e8aceb6877b46a07b331c7e19"
    release = {"assets": [
        _asset("winfsp-tests-2.2.26323.zip", "https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-tests-2.2.26323.zip"),
        _asset("winfsp-2.2.26323.msi", "https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi",
               2220032, "sha256:" + digest),
    ]}
    setup = pi.pick_setup(WINFSP, release)
    assert setup.name == "winfsp-2.2.26323.msi" and setup.sha256 == digest


@pytest.mark.parametrize("name", ["..\\winfsp-2.2.1.msi", "winfsp-2.2.1.msi.exe", "winfsp-2.2.1.exe", "x/winfsp-2.2.1.msi"])
def test_pick_setup_refuses_other_names(name):
    release = {"assets": [_asset(name, "https://github.com/winfsp/winfsp/releases/download/v2.2/" + name)]}
    with pytest.raises(SetupError) as e:
        pi.pick_setup(WINFSP, release)
    assert e.value.key == "prereq.setup.no_setup"


class _Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _setup(data, sha=""):
    return pi.SetupFile(WINFSP, "winfsp-2.2.26323.msi",
                        "https://github.com/winfsp/winfsp/releases/download/v2.2/winfsp-2.2.26323.msi",
                        len(data), sha)


def test_download_checks_size_and_digest(monkeypatch, tmp_path):
    import hashlib
    data = os.urandom(200_000)
    monkeypatch.setattr(pi, "_open", lambda url, timeout: _Response(data))
    seen = []
    path = pi.download(_setup(data, hashlib.sha256(data).hexdigest()), str(tmp_path), seen.append)
    assert Path(path).read_bytes() == data and seen[-1] == 100

    with pytest.raises(SetupError) as e:
        pi.download(_setup(data, "0" * 64), str(tmp_path), lambda p: None)
    assert e.value.key == "prereq.setup.bad_file"

    short = pi.SetupFile(WINFSP, "winfsp-2.2.26323.msi", _setup(data).url, len(data) + 1, "")
    with pytest.raises(SetupError) as e:
        pi.download(short, str(tmp_path), lambda p: None)
    assert e.value.key == "prereq.setup.download_failed"


def test_download_refuses_huge_files(monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "_MAX_SETUP_SIZE", 1000)
    monkeypatch.setattr(pi, "_open", lambda url, timeout: _Response(b"x" * 2000, length=0))
    with pytest.raises(SetupError):
        pi.download(pi.SetupFile(WINFSP, "winfsp-2.2.26323.msi", "https://github.com/x", 0, ""),
                    str(tmp_path), lambda p: None)


def test_redirects_must_stay_on_https():
    import urllib.request
    handler = pi._HttpsOnlyRedirects()
    req = urllib.request.Request("https://github.com/winfsp/winfsp/releases/download/v2.2/a.msi")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://example.com/a.msi")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/a.msi")


# ── signature ───────────────────────────────────────────────────────────────

def _powershell_signer(path):
    """Windows PowerShell's verdict: (signer or None, what it said)."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:NEO_FILE; "
              "if ($s.Status -eq 'Valid') { $s.SignerCertificate.GetNameInfo('SimpleName', $false) } "
              "else { [Console]::Error.WriteLine('status: ' + $s.Status + ' ' + $s.StatusMessage) }")
    # Started from PowerShell 7 (the release workflow's shell), Windows
    # PowerShell inherits its module path, cannot load its own
    # Microsoft.PowerShell.Security and prints nothing. Without the variable
    # it builds its default path.
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env["NEO_FILE"] = path
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=60, env=env)
    return out.stdout.strip() or None, (out.stderr.strip() or out.stdout.strip())[:500]


@pytest.mark.skipif(not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_signer_matches_windows_own_check(tmp_path):
    exe = sys._base_executable
    signer, said = _powershell_signer(exe)
    assert pi.authenticode_signer(exe) == signer, said
    unsigned = tmp_path / "unsigned.msi"
    unsigned.write_bytes(b"x" * 4096)
    assert pi.authenticode_signer(str(unsigned)) is None
    if pi.authenticode_signer(exe):
        changed = tmp_path / "changed.exe"
        data = bytearray(Path(exe).read_bytes())
        data[len(data) // 3] ^= 1
        changed.write_bytes(bytes(data))
        assert pi.authenticode_signer(str(changed)) is None


@pytest.mark.parametrize("signer, trusted", [
    ("NAVIMATICS LLC", True), ("Navimatics LLC", True), ("NAVIMATICS LLC Ltd", False),
    ("Python Software Foundation", False), (None, False),
])
def test_only_the_winfsp_publisher_is_trusted(monkeypatch, signer, trusted):
    monkeypatch.setattr(pi, "authenticode_signer", lambda path: signer)
    assert pi.is_trusted_setup("x.msi") is trusted


def test_a_held_file_cannot_be_changed(tmp_path):
    path = tmp_path / "a.msi"
    path.write_bytes(b"abc")
    handle = pi._hold_read_only(str(path))
    try:
        with pytest.raises(PermissionError):
            open(path, "r+b")
        assert path.read_bytes() == b"abc"
    finally:
        pi._close(handle)
    with open(path, "r+b"):
        pass


# ── the whole run ───────────────────────────────────────────────────────────

@pytest.fixture
def fake_setups(monkeypatch, tmp_path):
    """find_setup/download/signature/msiexec replaced; records what ran."""
    state = {"signers": {}, "codes": [], "ran": [], "folders": []}

    def find(component):
        return pi.SetupFile(component, f"{component.key}.msi", "https://github.com/x", 3, "")

    def download(setup, folder, progress):
        state["folders"].append(folder)
        progress(100)
        path = os.path.join(folder, setup.name)
        Path(path).write_bytes(b"msi")
        return path

    monkeypatch.setattr(pi, "find_setup", find)
    monkeypatch.setattr(pi, "download", download)
    monkeypatch.setattr(pi, "is_trusted_setup",
                        lambda path: state["signers"].get(os.path.basename(path), True))

    def run(path):
        state["ran"].append(os.path.basename(path))
        return state["codes"].pop(0)
    monkeypatch.setattr(pi, "run_setup", run)
    return state


def test_setups_run_in_order_and_the_folder_is_removed(fake_setups):
    fake_setups["codes"] = [0, 3010]
    stages = []
    reboot = pi.install_with_setups([WINFSP, SSHFS_WIN], lambda s, c, p: stages.append((s, c.key)))
    assert reboot is True
    assert fake_setups["ran"] == ["winfsp.msi", "sshfs_win.msi"]
    assert ("verify", "sshfs_win") in stages and stages[-1] == ("install", "sshfs_win")
    assert not os.path.exists(fake_setups["folders"][0])


def test_nothing_runs_when_one_setup_is_not_trusted(fake_setups):
    fake_setups["signers"] = {"sshfs_win.msi": False}
    with pytest.raises(SetupError) as e:
        pi.install_with_setups([WINFSP, SSHFS_WIN], lambda *a: None)
    assert e.value.key == "prereq.setup.bad_signature" and e.value.params == {"name": "SSHFS-Win"}
    assert fake_setups["ran"] == []
    assert not os.path.exists(fake_setups["folders"][0])


@pytest.mark.parametrize("code, key", [(1602, "prereq.setup.cancelled"), (1603, "prereq.setup.failed")])
def test_a_cancelled_or_failed_setup_stops_the_run(fake_setups, code, key):
    fake_setups["codes"] = [code, 0]
    with pytest.raises(SetupError) as e:
        pi.install_with_setups([WINFSP, SSHFS_WIN], lambda *a: None)
    assert e.value.key == key and e.value.params["name"] == "WinFsp"
    assert fake_setups["ran"] == ["winfsp.msi"]


def test_run_setup_starts_msiexec_with_its_windows(monkeypatch):
    calls = []

    class Proc:
        def wait(self):
            return 1602

    monkeypatch.setattr(pi.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)) or Proc())
    assert pi.run_setup(r"C:\Users\Jörg Müller\AppData\Local\Temp\a b\winfsp.msi") == 1602
    (args, kw), = calls
    assert args[0].lower().endswith(r"system32\msiexec.exe")
    assert args[1:] == ["/i", r"C:\Users\Jörg Müller\AppData\Local\Temp\a b\winfsp.msi"]
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert "/qn" not in args and "/quiet" not in args


# ── mounting without them ───────────────────────────────────────────────────

@pytest.mark.parametrize("sshfs, winfsp, expected", [
    (None, True, "winget install --id SSHFS-Win.SSHFS-Win -e"),
    (r"C:\sshfs.exe", False, "winget install --id WinFsp.WinFsp -e"),
])
def test_mount_names_the_winget_command(monkeypatch, sshfs, winfsp, expected):
    from src import sshfs_controller
    from src.config import Connection
    from src.i18n import set_language
    monkeypatch.setattr(sshfs_controller, "_find_sshfs_exe", lambda: sshfs)
    monkeypatch.setattr(sshfs_controller, "_has_winfsp", lambda: winfsp)
    set_language("de")
    try:
        result = sshfs_controller.SSHFSController()._mount_direct(
            Connection(name="web", host="example.test", user="alice", drive_letter="X:"))
    finally:
        set_language("en")
    assert not result.success and result.code == "prereq_missing"
    assert result.message.startswith("Auf diesem PC fehlt:") and result.message.endswith(expected)


# ── the dialog ──────────────────────────────────────────────────────────────

@pytest.fixture
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(app, monkeypatch):
    from src.ui.dialogs import prereq_dialog
    monkeypatch.setattr(prereq_dialog, "winget_available", lambda: True)
    status = {"winfsp": False, "sshfs_win": False}
    dlg = prereq_dialog.PrereqDialog(status_fn=lambda: dict(status))
    dlg.status = status
    yield dlg
    dlg._busy = False
    dlg.reject()


def test_dialog_shows_both_commands_and_copies_one_line(dialog, app):
    assert dialog._command.text() == \
        "winget install --id WinFsp.WinFsp -e;\nwinget install --id SSHFS-Win.SSHFS-Win -e"
    dialog._copy_btn.click()
    assert app.clipboard().text() == pi.winget_command([WINFSP, SSHFS_WIN])
    assert "winfsp.dev/rel" in dialog._manual.text() and "sshfs-win/releases/latest" in dialog._manual.text()


def test_dialog_continues_once_both_are_installed(dialog):
    assert dialog._continue_btn.isHidden()
    dialog.status.update(winfsp=True)
    dialog._poll()
    assert dialog._command.text() == "winget install --id SSHFS-Win.SSHFS-Win -e"
    assert dialog._continue_btn.isHidden()
    dialog.status.update(sshfs_win=True)
    dialog._poll()
    assert not dialog._continue_btn.isHidden()
    assert dialog._setup_card.isHidden() and dialog._winget_card.isHidden()
    assert not dialog._timer.isActive()


def test_powershell_button_types_the_missing_commands(dialog, monkeypatch):
    from src.ui.dialogs import prereq_dialog
    from src.i18n import tr
    calls = []
    monkeypatch.setattr(prereq_dialog, "open_powershell", lambda cmd, hint: calls.append((cmd, hint)))
    dialog.status.update(winfsp=True)
    dialog._poll()
    dialog._ps_btn.click()
    assert calls == [("winget install --id SSHFS-Win.SSHFS-Win -e", tr("prereq.winget.ps_hint"))]
    assert dialog._winget_state.text() == tr("prereq.winget.opened")


def test_without_winget_only_the_button_is_off(app, monkeypatch):
    from src.ui.dialogs import prereq_dialog
    from src.i18n import tr
    monkeypatch.setattr(prereq_dialog, "winget_available", lambda: False)
    dlg = prereq_dialog.PrereqDialog(status_fn=lambda: {"winfsp": False, "sshfs_win": True})
    try:
        assert not dlg._ps_btn.isEnabled() and dlg._copy_btn.isEnabled() and dlg._setup_btn.isEnabled()
        assert dlg._winget_state.text() == tr("prereq.winget.missing")
    finally:
        dlg.reject()


def test_setup_error_is_shown_and_quit_waits_for_the_setup(dialog, app, monkeypatch):
    import threading
    from src.ui.dialogs import prereq_dialog
    from src.i18n import tr
    release = threading.Event()

    def install(components, progress, before_install=None):
        progress("install", components[0], -1)
        release.wait(5)
        raise SetupError("prereq.setup.cancelled", name=components[0].name)

    monkeypatch.setattr(prereq_dialog, "install_with_setups", install)
    dialog._setup_btn.click()
    assert dialog._busy and not dialog._setup_btn.isEnabled() and not dialog._quit_btn.isEnabled()
    dialog.reject()                       # ignored while a setup runs
    assert dialog._busy and dialog._timer.isActive()
    release.set()
    for _ in range(200):
        app.processEvents()
        if not dialog._busy:
            break
        threading.Event().wait(0.01)
    assert not dialog._busy and dialog._setup_btn.isEnabled() and dialog._quit_btn.isEnabled()
    assert dialog._setup_state.text() == tr("prereq.setup.cancelled", name="WinFsp")


def test_light_theme_reaches_the_title_without_a_main_window(app, monkeypatch):
    from src.ui.dialogs import prereq_dialog
    from src.ui.titlebar_theme import LIGHT_PALETTE
    monkeypatch.setattr(prereq_dialog, "winget_available", lambda: True)
    dlg = prereq_dialog.PrereqDialog(theme="light", status_fn=lambda: {})
    try:
        dlg.show()
        app.processEvents()
        label = dlg._fdlg_titlebar._title_lbl
        assert label.palette().color(label.foregroundRole()).name() == LIGHT_PALETTE.text
    finally:
        dlg.reject()


def test_dialog_never_grows_past_the_screen(app, monkeypatch):
    """On a low screen the content scrolls and the buttons stay visible."""
    from PyQt6.QtCore import QRect
    from src.ui.dialogs import prereq_dialog
    from src.i18n import tr

    class LowScreen:
        def availableGeometry(self):
            return QRect(0, 0, 1366, 600)

    monkeypatch.setattr(prereq_dialog, "winget_available", lambda: True)
    monkeypatch.setattr(prereq_dialog.PrereqDialog, "screen", lambda self: LowScreen())
    dlg = prereq_dialog.PrereqDialog(status_fn=lambda: {"winfsp": False, "sshfs_win": False})
    try:
        dlg.show()
        app.processEvents()
        dlg._note(dlg._setup_state, tr("prereq.setup.bad_signature", name="WinFsp"))
        dlg._note(dlg._winget_state, tr("prereq.winget.opened"))
        app.processEvents()
        assert dlg.height() <= 570
        assert dlg._scroll.verticalScrollBar().maximum() > 0
        bottom = dlg._quit_btn.mapTo(dlg, dlg._quit_btn.rect().bottomLeft()).y()
        assert bottom < dlg.height()
    finally:
        dlg.reject()
