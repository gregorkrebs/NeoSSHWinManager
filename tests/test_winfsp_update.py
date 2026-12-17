"""
"Update now" for a WinFsp with known security holes: the app's own drives are
disconnected only for the setup and come back, whatever the setup did.

Download, signature and msiexec are replaced; no setup is started.
"""

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from src import prereq_installer as pi  # noqa: E402
from src.i18n import set_language, tr  # noqa: E402

OLD = "2.1.25156"


@pytest.fixture
def app():
    from PyQt6.QtWidgets import QApplication
    set_language("en")
    return QApplication.instance() or QApplication([])


class Run:
    """One PC: what happened in which order, and what the setup will do."""

    def __init__(self, monkeypatch):
        self.log, self.code, self.trusted, self.version = [], 0, True, OLD
        self.after = ""                                   # outdated version after the setup
        self.drives, self.stuck, self.connecting = {}, set(), 0
        self.threads = set()
        monkeypatch.setattr(pi, "find_setup", lambda c: pi.SetupFile(c, c.key + ".msi", "", 3, ""))
        monkeypatch.setattr(pi, "download", self._download)
        monkeypatch.setattr(pi, "is_trusted_setup", lambda path: self.trusted)
        monkeypatch.setattr(pi, "run_setup", self._setup)

    def _download(self, setup, folder, progress):
        self.log.append("download")
        path = os.path.join(folder, setup.name)
        with open(path, "wb") as f:
            f.write(b"msi")
        return path

    def _setup(self, path):
        self.log.append("setup")
        if self.code in (0, 3010):
            self.version = self.after
        return self.code

    def ask_drives(self):
        self.threads.add(threading.current_thread())
        if self.connecting:
            self.connecting -= 1
            return {}, True
        return dict(self.drives), False

    def disconnect(self, letter):
        self.log.append(f"disconnect {letter}")
        return SimpleNamespace(success=letter not in self.stuck, message="busy")


@pytest.fixture
def pc(monkeypatch):
    return Run(monkeypatch)


@pytest.fixture
def dialog(app, pc, monkeypatch):
    from src.ui.dialogs import winfsp_update_dialog as wud
    monkeypatch.setattr(wud, "_CONNECTING_WAIT", 0.01)
    dlg = wud.WinfspUpdateDialog(OLD, drives=pc.ask_drives, disconnect=pc.disconnect,
                                 outdated=lambda: pc.version)
    dlg.reconnect.connect(lambda ids: pc.log.append(("reconnect", sorted(ids))))
    yield dlg
    dlg._busy = False
    dlg.reject()


def _update(dlg, app):
    dlg._update_btn.click()
    assert dlg._busy and not dlg._update_btn.isEnabled() and not dlg._later_btn.isEnabled()
    end = time.time() + 10
    while dlg._busy and time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    assert not dlg._busy


def test_drives_are_disconnected_only_for_the_setup(dialog, app, pc):
    pc.drives = {"a": "X:", "b": "Y:"}
    _update(dialog, app)
    assert pc.log == ["download", "disconnect X:", "disconnect Y:", "setup", ("reconnect", ["a", "b"])]
    assert pc.threads == {threading.main_thread()}            # the window is never read elsewhere
    assert dialog._title.text() == dialog.windowTitle() == tr("prereq.update.done.title")
    assert dialog._update_btn.isHidden() and dialog._later_btn.isHidden() and not dialog._ok_btn.isHidden()


@pytest.mark.parametrize("trusted, drives", [(False, {"a": "X:"}), (True, {})])
def test_no_drive_is_touched_without_need(dialog, app, pc, trusted, drives):
    pc.trusted, pc.drives = trusted, drives
    _update(dialog, app)
    assert pc.log == (["download", "setup"] if trusted else ["download"])
    if not trusted:
        assert dialog._setup_state.text() == tr("prereq.setup.bad_signature", name="WinFsp")


@pytest.mark.parametrize("code, key, args", [
    (1602, "prereq.setup.cancelled", {"name": "WinFsp"}),
    (1603, "prereq.setup.failed", {"name": "WinFsp", "code": 1603})])
def test_a_cancelled_or_failed_setup_brings_the_drives_back(dialog, app, pc, code, key, args):
    pc.drives, pc.code = {"a": "X:"}, code
    _update(dialog, app)
    assert pc.log[-1] == ("reconnect", ["a"])
    assert dialog._setup_state.text() == tr(key, **args)
    pc.code = 0                                             # and it can be tried again
    _update(dialog, app)
    assert pc.log.count(("reconnect", ["a"])) == 2 and not dialog._ok_btn.isHidden()


def test_no_setup_while_a_drive_is_still_connected(dialog, app, pc):
    pc.drives, pc.stuck = {"a": "X:", "b": "Y:"}, {"Y:"}
    _update(dialog, app)
    assert "setup" not in pc.log and pc.log[-1] == ("reconnect", ["a"])
    assert dialog._setup_state.text() == tr("prereq.update.disconnect_failed", drives="Y:")


def test_a_drive_that_is_being_connected_is_waited_for(dialog, app, pc):
    pc.drives, pc.connecting = {"a": "X:"}, 3
    _update(dialog, app)
    assert pc.log == ["download", "disconnect X:", "setup", ("reconnect", ["a"])]


def test_unknown_drives_stop_the_update(dialog, app, pc):
    dialog._drives = lambda: 1 / 0
    _update(dialog, app)
    assert pc.log == ["download"] and dialog._setup_state.text()


def test_after_a_restart_request_the_drives_wait(dialog, app, pc):
    pc.drives, pc.code = {"a": "X:"}, 3010
    _update(dialog, app)
    assert pc.log[-1] == "setup"                              # no reconnect before the restart
    assert tr("prereq.setup.reboot") in dialog._lead.text()


def test_the_installed_version_counts_not_the_exit_code(dialog, app, pc):
    pc.after = OLD
    _update(dialog, app)
    assert dialog._ok_btn.isHidden()
    assert dialog._setup_state.text() == tr("prereq.update.still_old", version=OLD)
    pc.code = 3010                                          # replaced at the restart
    _update(dialog, app)
    assert dialog._setup_state.text() == tr("prereq.setup.reboot")


def test_closing_waits_and_the_download_page_stays_an_option(dialog, monkeypatch):
    from src.ui.dialogs import winfsp_update_dialog as wud
    opened = []
    monkeypatch.setattr(wud.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    dialog._page_btn.click()
    assert opened == ["https://winfsp.dev/rel/"] and dialog.result() == 0
    done = []
    dialog.rejected.connect(lambda: done.append(1))
    dialog._busy = True
    dialog.reject()
    assert not done
    dialog._busy = False
    dialog._later_btn.click()
    assert done == [1]


# ── in the main window ───────────────────────────────────────────────────────

def _window():
    from src.ui.main_window import MainWindow
    return MainWindow


def test_the_notice_comes_once_and_the_update_stays_reachable(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    stub = MagicMock()
    stub.isVisible.return_value = True
    _window()._show_winfsp_notice(stub, OLD)
    _window()._show_winfsp_notice(stub, OLD)
    stub._open_winfsp_update.assert_called_once_with(notice=True)


def test_only_the_notice_says_that_it_comes_once(app):
    from src.ui.dialogs.winfsp_update_dialog import WinfspUpdateDialog
    full = tr("prereq.outdated.text", version=OLD)
    for notice, text in ((True, full), (False, full.rpartition("\n\n")[0])):
        dlg = WinfspUpdateDialog(OLD, notice=notice)
        assert dlg._lead.text() == text and OLD in text
        dlg.reject()


def test_the_window_gives_the_dialog_its_drives(app, monkeypatch):
    from src import sshfs_controller
    from src.ui.dialogs import winfsp_update_dialog as wud
    version, made = [OLD], []

    class Dialog:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs
            self.reconnect = MagicMock()
            made.append(self)

        def exec(self):
            version[0] = ""
    monkeypatch.setattr(sshfs_controller, "outdated_winfsp", lambda: version[0])
    monkeypatch.setattr(wud, "WinfspUpdateDialog", Dialog)
    stub = MagicMock()
    stub._compute_mounted.return_value, stub._workers = {"a": "X:"}, {}
    _window()._open_winfsp_update(stub)
    dlg = made[0]
    assert dlg.args[0] == OLD and dlg.kwargs["drives"]() == ({"a": "X:"}, False)
    stub._workers = {"b": object()}
    assert dlg.kwargs["drives"]()[1] is True
    assert dlg.kwargs["disconnect"] is stub._controller.unmount
    stub._check_prerequisites.assert_called_once_with()       # the status line is current
    stub._sf_winfsp_row.setVisible.assert_called_once_with(False)
    _window()._open_winfsp_update(stub)                       # up to date: nothing to offer
    assert len(made) == 1


def test_the_hosts_are_mounted_again_and_keep_their_records():
    stub = MagicMock()
    _window()._reconnect_after_winfsp_update(stub, ["a", "b"])
    assert [c.args for c in stub._mount.call_args_list] == [("a",), ("b",)]
    stub._save_active_mount.assert_not_called()


# ── the hook of the installer ────────────────────────────────────────────────

def test_the_hook_runs_once_everything_is_checked(pc):
    stages = []
    pi.install_with_setups(pi.COMPONENTS, lambda s, c, p: stages.append((s, c.key)),
                           lambda: stages.append("hook"))
    at = stages.index("hook")
    assert stages[at - 1] == ("verify", "sshfs_win") and stages[at + 1] == ("install", "winfsp")


def test_an_error_of_the_hook_stops_the_setups(pc):
    def hook():
        raise pi.SetupError("prereq.update.disconnect_failed", drives="X:")
    with pytest.raises(pi.SetupError):
        pi.install_with_setups([pi.WINFSP], lambda *a: None, hook)
    assert "setup" not in pc.log
