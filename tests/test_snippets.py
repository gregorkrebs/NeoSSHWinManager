"""Command snippets of the terminal (src/snippets.py, the dialog and the menu)."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QPushButton  # noqa: E402

from src.snippets import cleaned, display_name, new_snippet, snippets_for  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


SNIPPETS = [
    {"id": "1", "name": "zz restart", "command": "systemctl restart nginx", "conn_id": None, "enter": True},
    {"id": "2", "name": "", "command": "tail -f /var/log/syslog\nsecond line", "conn_id": "web", "enter": False},
    {"id": "3", "name": "db only", "command": "psql", "conn_id": "db", "enter": False},
]


def test_snippets_for_a_host():
    assert [s["id"] for s in snippets_for(SNIPPETS, "web")] == ["2", "1"]     # by name
    assert [s["id"] for s in snippets_for(SNIPPETS, None)] == ["1"]
    assert display_name(SNIPPETS[1]) == "tail -f /var/log/syslog"
    long = {"name": "", "command": "x" * 60}
    assert display_name(long).endswith("…") and len(display_name(long)) == 40


def test_cleaned_drops_what_cannot_be_used():
    data = [{"command": "  "}, "text", {"command": "ls", "name": 5, "conn_id": 7}, *SNIPPETS]
    result = cleaned(data)
    assert [s["command"] for s in result][0] == "ls"
    assert result[0]["name"] == "ls" and result[0]["conn_id"] is None and result[0]["id"]
    assert result[1:] == [dict(s, name=s["name"] or display_name(s)) for s in SNIPPETS]
    assert cleaned("nope") == []


def test_snippets_are_stored_encrypted(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    import src.auth_manager as am
    from src.database import get_db_path, init_db
    monkeypatch.setattr(am, "is_keyring_available", lambda: False)
    init_db()
    am.AuthManager.register("alice", "password-123")
    mgr = am.UserConnectionManager(am.AuthManager.authenticate("alice", "password-123"))
    assert mgr.get_snippets() == []
    secret = new_snippet("deploy", "cd /srv/geheim && ./deploy.sh", None, True)
    mgr.save_snippets([secret])
    assert mgr.get_snippets() == [secret]
    assert b"geheim" not in open(get_db_path(), "rb").read()


def test_dialog_edits_and_keeps_other_hosts(qapp):
    from src.ui.dialogs.snippets_dialog import SnippetsDialog
    dlg = SnippetsDialog(SNIPPETS, "web", "web01")
    assert dlg._list.count() == 2                          # db's snippet is not shown
    dlg._add()
    dlg._name.setText("uptime")
    dlg._name.textEdited.emit("uptime")
    dlg._command.setPlainText("uptime -p")
    dlg._scope.setCurrentIndex(1)                         # only web01
    dlg._enter.setChecked(True)
    dlg._list.setCurrentRow(0)                            # "zz restart"
    dlg._delete()
    result = dlg.result_snippets()
    by_name = {s["name"]: s for s in result}
    assert "zz restart" not in by_name and "db only" in by_name
    assert by_name["uptime"] == dict(by_name["uptime"], command="uptime -p", conn_id="web",
                                     enter=True)
    empty = SnippetsDialog([], None, "")
    assert empty._scope.count() == 1 and not empty._form.isEnabled()
    empty._add()                                          # left without a command: dropped
    assert empty.result_snippets() == []


def _window(snippets, inserted):
    panel = SimpleNamespace(insert_text=lambda text, enter: inserted.append((text, enter)))
    return SimpleNamespace(
        _mgr=SimpleNamespace(get_snippets=lambda: snippets),
        _terminal_panels={"web#2": panel}, _terminal_active_tab={"web": "web#2"})


def test_menu_lists_the_snippets_and_types_one(qapp, monkeypatch):
    from src.ui.main_window import MainWindow
    inserted, shown = [], []
    window = _window(SNIPPETS, inserted)
    window._insert_snippet = lambda cid, s: MainWindow._insert_snippet(window, cid, s)
    window._manage_snippets = lambda cid, parent=None: shown.append("manage")
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: shown.append(
        [a.text() for a in self.actions() if not a.isSeparator()]))
    button = QPushButton("x")
    MainWindow._show_snippets_menu(window, "web", button)
    assert shown == [["tail -f /var/log/syslog", "zz restart", "Manage snippets…"]]
    MainWindow._insert_snippet(window, "web", SNIPPETS[0])
    MainWindow._insert_snippet(window, "other", SNIPPETS[0])       # no session: nothing
    assert inserted == [("systemctl restart nginx", True)]


def test_menu_without_snippets(qapp, monkeypatch):
    from src.ui.main_window import MainWindow
    menus = []
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: menus.append(self))
    MainWindow._show_snippets_menu(_window([], []), "web", QPushButton("x"))
    first = menus[0].actions()[0]
    assert first.text() == "No snippets yet" and not first.isEnabled()


def test_terminal_window_has_the_snippet_button(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from src.terminal.terminal_window import TerminalWindow
    window = TerminalWindow("web", "web", "dark")
    got = []
    window.snippets_requested.connect(lambda cid, btn: got.append((cid, btn)))
    window.snippets_btn.click()
    assert got == [("web", window.snippets_btn)]
    window.force_close()
