"""
Changed host keys that NEO SSHFS-Win refused for \\\\sshfs drives.

NEO SSHFS-Win does not connect a \\\\sshfs drive (Explorer, net use) while the
server shows another host key than the known one, and keeps a request. The
app shows it and passes the user's decision to "sshfs-win hostkey accept|reject".
The key accepted must be the one whose fingerprint the user saw, nothing may
be decided without a click, and without NEO SSHFS-Win nothing runs at all.
"""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import neo_hostkeys  # noqa: E402
from src.neo_hostkeys import HostKeyRequest  # noqa: E402

FP_OLD = "SHA256:ht34ImQIOg/Lq5494tokUjKOM8FKVmodDdH8sY0snHU"
FP_NEW = "SHA256:kMBMm7zNvniqBHx8LvO/oZ0ZKEn2INVtqElGM32Ygbo"

# as printed by "sshfs-win hostkey list --json" (NEO SSHFS-Win)
LISTED = ('{"version":1,"requests":[{"name":"[127.0.0.1]:2222","mount":"\\\\sshfs.kr\\\\me@127.0.0.1!2222'
          '\\\\srv","drive":"X:","since":"2026-12-21 04:23:34","known":["' + FP_OLD + '"],"fingerprint":"'
          + FP_NEW + '","type":"ED25519"}]}\n')


def _request(**kw):
    values = dict(name="[127.0.0.1]:2222", mount=r"\sshfs.kr\me@127.0.0.1!2222\srv", drive="X:",
                  since="2026-12-21 04:23:34", known=(FP_OLD,), fingerprint=FP_NEW, key_type="ED25519")
    values.update(kw)
    return HostKeyRequest(**values)


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Fake sshfs-win.exe: records every run, answers like NEO SSHFS-Win."""
    exe = tmp_path / "sshfs-win.exe"
    exe.write_bytes(b"")
    folder = tmp_path / "S-1-5-21-1-2-3-1001"
    folder.mkdir()
    monkeypatch.setattr(neo_hostkeys, "sshfs_win_exe", lambda: str(exe))
    monkeypatch.setattr(neo_hostkeys, "request_folder", lambda: str(folder))
    runs = []

    def run(argv, **kw):
        runs.append((argv, kw))
        out, code = b"", 0
        if argv[1:3] == ["hostkey", "list"]:
            out = LISTED.encode()
        return subprocess.CompletedProcess(argv, code, out, b"")

    monkeypatch.setattr(neo_hostkeys.subprocess, "run", run)
    return runs


# ── reading the requests ─────────────────────────────────────────────────────

def test_parses_the_list_of_neo_sshfs_win():
    [req] = neo_hostkeys.parse_requests(LISTED.encode())
    assert req == _request()
    assert req.token == ("[127.0.0.1]:2222", FP_NEW, "2026-12-21 04:23:34")


@pytest.mark.parametrize("raw", [
    b"", b"usage: sshfs-win cmd SSHFS_COMMAND_LINE", b"[]", b'{"version":2,"requests":[]}',
    b'{"version":1,"requests":{}}', b'{"version":1}',
])
def test_anything_unexpected_is_no_request(raw):
    assert neo_hostkeys.parse_requests(raw) == []


def test_requests_without_a_usable_name_or_fingerprint_are_dropped():
    data = json.loads(LISTED)
    good = data["requests"][0]
    data["requests"] = [dict(good, name=""), dict(good, name="-oProxyCommand=x"),
                        dict(good, fingerprint="MD5:aa"), dict(good, fingerprint=""), "x", good]
    assert neo_hostkeys.parse_requests(json.dumps(data)) == [_request()]


def test_a_missing_known_list_or_type_is_fine():
    data = json.loads(LISTED)
    data["requests"][0].update(known=[], type="")
    [req] = neo_hostkeys.parse_requests(json.dumps(data))
    assert req.known == () and req.key_type == ""


def test_lists_with_the_json_option_and_no_window(calls):
    assert neo_hostkeys.list_requests() == [_request()]
    [(argv, kw)] = calls
    assert argv[1:] == ["hostkey", "list", "--json"]
    assert kw["creationflags"] & 0x08000000 and kw["stdin"] is subprocess.DEVNULL


def test_without_the_request_folder_nothing_runs(calls, monkeypatch, tmp_path):
    """SSHFS-Win (not NEO), or no \\\\sshfs drive was ever connected."""
    monkeypatch.setattr(neo_hostkeys, "request_folder", lambda: str(tmp_path / "missing"))
    assert neo_hostkeys.folder_stamp(str(tmp_path / "missing")) is None
    assert neo_hostkeys.folder_stamp(None) is None
    assert neo_hostkeys.list_requests() == [] and calls == []


def test_a_failing_list_is_no_request(calls, monkeypatch):
    monkeypatch.setattr(neo_hostkeys.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 2, b"usage", b""))
    assert neo_hostkeys.list_requests() == []


def test_the_request_folder_belongs_to_the_current_user(monkeypatch):
    monkeypatch.setattr(neo_hostkeys, "_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setenv("ProgramData", r"D:\Data")
    assert neo_hostkeys.request_folder() == r"D:\Data\SSHFS-Win\hostkeys\S-1-5-21-1-2-3-1001"
    monkeypatch.setattr(neo_hostkeys, "_user_sid", lambda: None)
    assert neo_hostkeys.request_folder() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows token")
def test_the_sid_comes_from_the_process_token():
    assert neo_hostkeys._user_sid().startswith("S-1-5-")


# ── passing the decision on ──────────────────────────────────────────────────

def test_accept_passes_the_fingerprint_the_user_saw(calls):
    ok, _ = neo_hostkeys.accept(_request())
    [(argv, kw)] = calls
    assert ok and argv[1:] == ["hostkey", "accept", "[127.0.0.1]:2222", "--fingerprint", FP_NEW]
    assert kw["creationflags"] & 0x08000000 and kw["stdin"] is subprocess.DEVNULL


def test_reject(calls):
    ok, _ = neo_hostkeys.reject(_request())
    assert ok and calls[0][0][1:] == ["hostkey", "reject", "[127.0.0.1]:2222"]


def test_a_refused_decision_reports_what_sshfs_win_said(monkeypatch, calls):
    said = b"sshfs-win: the new host key of [127.0.0.1]:2222 is SHA256:x, not " + FP_NEW.encode()
    monkeypatch.setattr(neo_hostkeys.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", said))
    assert neo_hostkeys.accept(_request()) == (False, said.decode())


def test_without_sshfs_win_nothing_is_decided(monkeypatch):
    monkeypatch.setattr(neo_hostkeys, "sshfs_win_exe", lambda: None)
    ok, _ = neo_hostkeys.accept(_request())
    assert not ok


# ── the question ─────────────────────────────────────────────────────────────

@pytest.fixture
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(params=["en", "de", "fr", "ar", "zh-cn"])
def lang(request):
    from src.i18n import set_language
    set_language(request.param)
    yield request.param
    set_language("en")


def _dialog(req=None):
    from src.ui.dialogs.host_key_request_dialog import HostKeyRequestDialog
    return HostKeyRequestDialog(None, req or _request())


def test_the_question_shows_drive_and_both_fingerprints(app, lang):
    from PyQt6.QtWidgets import QLabel
    from src.i18n import tr
    texts = "\n".join(lbl.text() for lbl in _dialog().findChildren(QLabel))
    assert tr("hostkey_request.title") in texts
    for part in ("X:", r"\\sshfs.kr\me@127.0.0.1!2222\srv", "[127.0.0.1]:2222", FP_OLD, FP_NEW + " (ED25519)"):
        assert part in texts


def test_the_path_is_shown_as_typed_in_explorer():
    from src.ui.dialogs.host_key_request_dialog import unc_path
    assert unc_path(r"\sshfs.kr\me@host\srv") == r"\\sshfs.kr\me@host\srv"
    assert unc_path(r"\\sshfs\me@host") == r"\\sshfs\me@host"
    assert unc_path("") == ""


def test_buttons_follow_the_language_and_accepting_is_red(app, lang):
    from PyQt6.QtWidgets import QPushButton
    from src.i18n import tr
    buttons = {b.text(): b.objectName() for b in _dialog().findChildren(QPushButton) if b.text()}
    assert buttons == {tr("hostkey_request.later"): "secondaryBtn",
                       tr("hostkey_request.reject"): "secondaryBtn",
                       tr("hostkey_request.accept"): "dangerBtn"}


def test_closing_escape_and_enter_decide_nothing(app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from src.ui.dialogs.host_key_request_dialog import LATER
    dlg = _dialog()
    dlg.reject()
    assert dlg.choice == LATER
    dlg = _dialog()
    dlg.show()
    QTest.keyClick(dlg, Qt.Key.Key_Return)
    assert dlg.choice == LATER
    assert dlg._later_btn.isDefault() and not dlg._accept_btn.autoDefault()


def test_each_button_says_what_was_chosen(app):
    from src.ui.dialogs.host_key_request_dialog import ACCEPT, REJECT
    for button, choice in (("_accept_btn", ACCEPT), ("_reject_btn", REJECT)):
        dlg = _dialog()
        getattr(dlg, button).click()
        assert dlg.choice == choice


def test_markup_in_the_request_is_shown_literally(app):
    from PyQt6.QtWidgets import QLabel
    probe = '<img src="file://attacker/x" width=400 height=400>'
    labels = _dialog(_request(mount="\\sshfs\\" + probe)).findChildren(QLabel)
    assert any(probe in lbl.text() for lbl in labels)
    assert all(lbl.textFormat().name == "PlainText" for lbl in labels if lbl.text())


# ── the main window: when it asks and what it does with the answer ───────────

class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in self._slots:
            slot(*args)


class _SyncWorker:
    """CallWorker without a thread: done() before start() returns."""
    started = 0

    def __init__(self, fn, parent=None):
        self._fn, self.done, self.finished = fn, _Signal(), _Signal()

    def start(self):
        _SyncWorker.started += 1
        try:
            result, error = self._fn(), None
        except Exception as e:
            result, error = None, e
        self.done.emit(result, error)

    def deleteLater(self):
        pass


class _Window:
    """Just what MainWindow uses for the host key requests."""

    def __init__(self, folder):
        from src.ui.main_window import MainWindow
        for name in ("_check_hostkey_requests", "_on_hostkey_requests", "_ask_hostkey_request"):
            setattr(self, name, getattr(MainWindow, name).__get__(self))
        self._hostkey_folder = folder
        self._hostkey_stamp = None
        self._hostkey_seen = set()
        self._hostkey_worker = None
        self._hostkey_asking = False
        self.status, self.warnings = [], []

    def _set_status(self, text):
        self.status.append(text)


@pytest.fixture
def window(monkeypatch, tmp_path, calls):
    import src.ui.main_window as mw
    from src.ui import worker
    monkeypatch.setattr(worker, "CallWorker", _SyncWorker)
    _SyncWorker.started = 0
    win = _Window(neo_hostkeys.request_folder())
    monkeypatch.setattr(mw, "StyledMessageBox",
                        SimpleNamespace(warning=lambda _p, title, text: win.warnings.append(text)))
    return win


@pytest.fixture
def answers(monkeypatch):
    from src.ui.dialogs import host_key_request_dialog as dlg
    given, shown = [], []

    def ask(_parent, request):
        shown.append(request)
        return given.pop(0)

    monkeypatch.setattr(dlg.HostKeyRequestDialog, "ask", staticmethod(ask))
    return given, shown


def _decisions(calls):
    return [argv[2:] for argv, _kw in calls if argv[2] != "list"]


def test_accepting_passes_the_shown_fingerprint_on(window, answers, calls):
    given, shown = answers
    given.append("accept")
    window._check_hostkey_requests()
    assert shown == [_request()]
    assert _decisions(calls) == [["accept", "[127.0.0.1]:2222", "--fingerprint", FP_NEW]]
    from src.i18n import tr
    assert window.status == [tr("hostkey_request.accepted", name="[127.0.0.1]:2222")]


def test_rejecting(window, answers, calls):
    answers[0].append("reject")
    window._check_hostkey_requests()
    assert _decisions(calls) == [["reject", "[127.0.0.1]:2222"]]


def test_later_decides_nothing_and_does_not_ask_again_this_session(window, answers, calls):
    given, shown = answers
    given.append("later")
    window._check_hostkey_requests()
    window._hostkey_stamp = None            # the folder changed again
    window._check_hostkey_requests()
    assert len(shown) == 1 and _decisions(calls) == []


def test_a_new_refused_mount_asks_again(window, answers, calls, monkeypatch):
    given, shown = answers
    given += ["later", "later"]
    window._check_hostkey_requests()
    monkeypatch.setattr(neo_hostkeys.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, LISTED.replace("04:23:34", "09:00:00").encode(), b""))
    window._hostkey_stamp = None
    window._check_hostkey_requests()
    assert [r.since for r in shown] == ["2026-12-21 04:23:34", "2026-12-21 09:00:00"]


def test_sshfs_win_only_runs_when_the_folder_changed(window, answers, calls):
    answers[0].append("later")
    for _ in range(3):
        window._check_hostkey_requests()
    assert _SyncWorker.started == 1


def test_without_neo_sshfs_win_nothing_runs(window, answers, calls, tmp_path):
    window._hostkey_folder = str(tmp_path / "missing")
    window._check_hostkey_requests()
    assert calls == [] and answers[1] == [] and _SyncWorker.started == 0


def test_a_refused_decision_is_shown(window, answers, calls, monkeypatch):
    answers[0].append("accept")

    def run(argv, **kw):
        if argv[2] == "list":
            return subprocess.CompletedProcess(argv, 0, LISTED.encode(), b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"sshfs-win: nothing changed")

    monkeypatch.setattr(neo_hostkeys.subprocess, "run", run)
    window._check_hostkey_requests()
    assert len(window.warnings) == 1 and "sshfs-win: nothing changed" in window.warnings[0]
    assert window.status == []
