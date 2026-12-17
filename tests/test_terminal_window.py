"""
The integrated terminal in a window of its own (Settings → Terminal → display).

The MainWindow methods run on a stand-in that has only what they use; the
TerminalWindow is real, its panels are plain widgets (the real ones need Qt
WebEngine, which must be loaded before QApplication).
"""

import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtCore import pyqtSignal  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakePanel(QWidget):
    reconnect_requested = pyqtSignal(str)
    font_size_changed = pyqtSignal(int)

    def __init__(self, bridge, key, conn, theme, parent=None, font_size=13):
        super().__init__(parent if isinstance(parent, QWidget) else None)
        self.key, self.closed, self.token = key, False, None

    def load_session(self, token):
        self.token = token

    def close_session(self):
        self.closed = True


_METHODS = {
    "_terminal_location", "_open_integrated_terminal", "_open_terminal_window",
    "_raise_window", "_new_terminal_window", "_on_terminal_window_close",
    "_create_terminal_session", "_on_terminal_connected", "_rebuild_tab_bar",
    "_switch_terminal_tab", "_teardown_session_key", "_teardown_all_terminal_sessions",
    "_end_terminal_session", "_on_terminal_reconnect", "_open_terminal_at",
}


class Host:
    """What MainWindow's terminal code uses, without the window."""

    def __init__(self, display="window"):
        self.settings = SimpleNamespace(theme="dark", terminal_display=display,
                                        terminal_font_size=13)
        conn = SimpleNamespace(id="c", name="web", is_ftp=False)
        self._mgr = SimpleNamespace(get_by_id=lambda cid: conn if cid == "c" else None,
                                    get_settings=lambda: self.settings)
        self._terminal_windows, self._terminal_conn_tabs, self._terminal_panels = {}, {}, {}
        self._terminal_active_tab, self._terminal_session_counter = {}, {}
        self._terminal_connecting, self._terminal_replaces, self._terminal_targets = set(), {}, {}
        self._terminal_pending_conn, self._terminal_connect_workers = {}, {}
        self._bridge_server = SimpleNamespace(take_connect_error=lambda key: "refused",
                                              close_session=lambda key: None)
        self._terminal_stack = SimpleNamespace(addWidget=lambda w: None,
                                               removeWidget=lambda w: None,
                                               setCurrentWidget=lambda w: None)
        from PyQt6.QtWidgets import QHBoxLayout
        self._terminal_tab_bar = QWidget()
        self._terminal_tab_bar_layout = QHBoxLayout(self._terminal_tab_bar)
        self._terminal_tab_bar_layout.addStretch()
        self.started, self.errors, self.panel_opened, self.panel_closed = [], [], [], 0

    def _prepare_auth(self, conn):
        return conn

    def _reject_ftp_action(self, conn, key):
        return False

    def _start_terminal_connect(self, key, conn_auth, initial_input=None):
        self._terminal_connecting.add(key.rsplit("#", 1)[0])
        self._terminal_pending_conn[key] = conn_auth
        self.started.append((key, initial_input))

    def _open_terminal_panel(self, conn_id, initial_input=None):
        self.panel_opened.append((conn_id, initial_input))

    def _close_right_panel_force(self):
        self.panel_closed += 1

    def _err_popup(self, title, text):
        self.errors.append(text)

    def connect(self, key, token="token"):
        self._on_terminal_connected(key, token)

    def __getattr__(self, name):
        from src.ui.main_window import MainWindow
        if name in _METHODS:
            value = getattr(MainWindow, name)
            return value if name == "_raise_window" else value.__get__(self)
        if name.startswith("_"):
            return lambda *a, **kw: None          # status line, card indicator, ...
        raise AttributeError(name)


@pytest.fixture
def host(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setitem(sys.modules, "src.terminal.terminal_panel",
                        SimpleNamespace(TerminalPanel=FakePanel))
    h = Host()
    yield h
    for window in list(h._terminal_windows.values()):
        window.force_close()


def test_first_session_opens_a_window(host):
    host._open_integrated_terminal("c")
    assert host.started == [("c#1", None)] and host._terminal_windows == {}
    host.connect("c#1")
    window = host._terminal_windows["c"]
    assert window.isVisible() and window.windowTitle() == "web · Terminal"
    assert window.has_panel(host._terminal_panels["c#1"]) and window.session_count() == 1
    assert host.panel_opened == []


def test_no_second_window_for_the_same_host(host):
    host._open_integrated_terminal("c")
    host.connect("c#1")
    host._open_integrated_terminal("c")
    assert host.started == [("c#1", None)] and len(host._terminal_windows) == 1


def test_new_session_and_tabs_in_the_window(host):
    host._open_integrated_terminal("c")
    host.connect("c#1")
    window = host._terminal_windows["c"]
    window.new_session_requested.emit("c")
    host.connect("c#2")
    assert host._terminal_conn_tabs["c"] == ["c#1", "c#2"] and window.session_count() == 2
    assert not window._tab_bar.isHidden()
    assert window._stack.currentWidget() is host._terminal_panels["c#2"]   # the new one
    window.tab_requested.emit("c", "c#1")
    assert host._terminal_active_tab["c"] == "c#1"
    assert window._stack.currentWidget() is host._terminal_panels["c#1"]


@pytest.mark.parametrize("answer", [False, True])
def test_closing_the_window_asks_with_several_sessions(host, monkeypatch, answer):
    from src.ui import main_window
    asked = []
    monkeypatch.setattr(main_window.StyledMessageBox, "question",
                        lambda *a, **kw: asked.append(a[2]) or answer)
    host._open_integrated_terminal("c")
    host.connect("c#1")
    host._create_terminal_session("c", target="window")
    host.connect("c#2")
    window = host._terminal_windows["c"]
    panels = list(host._terminal_panels.values())
    window.close()
    assert len(asked) == 1 and "2" in asked[0]
    if answer:
        assert host._terminal_windows == {} and not window.isVisible()
        assert all(p.closed for p in panels) and "c" not in host._terminal_conn_tabs
    else:
        assert window.isVisible() and not any(p.closed for p in panels)


def test_one_session_closes_without_asking(host, monkeypatch):
    from src.ui import main_window
    monkeypatch.setattr(main_window.StyledMessageBox, "question",
                        lambda *a, **kw: pytest.fail("asked"))
    host._open_integrated_terminal("c")
    host.connect("c#1")
    host._terminal_windows["c"].close()
    assert host._terminal_windows == {} and host._terminal_panels == {}


def test_ending_the_last_session_closes_the_window_not_the_panel(host):
    host._open_integrated_terminal("c")
    host.connect("c#1")
    window = host._terminal_windows["c"]
    window.end_session_requested.emit("c")
    assert host._terminal_windows == {} and not window.isVisible()
    assert host.panel_closed == 0


def test_sessions_stay_where_they_are_when_the_setting_changes(host):
    host._terminal_conn_tabs["c"] = ["c#7"]            # sessions in the side panel
    assert host._terminal_location("c") == "panel"
    host._open_integrated_terminal("c")
    assert host.panel_opened == [("c", None)] and host.started == []
    host._terminal_conn_tabs.clear()
    host.settings.terminal_display = "panel"
    host._open_integrated_terminal("c")
    assert host.panel_opened[-1] == ("c", None)        # the setting says panel
    host.settings.terminal_display = "window"
    host._open_integrated_terminal("c")
    key = host.started[-1][0]
    host.connect(key)
    host.settings.terminal_display = "panel"           # the window stays the place
    assert host._terminal_location("c") == "window"
    host._open_integrated_terminal("c")
    assert len(host.panel_opened) == 2 and len(host._terminal_windows) == 1


def test_terminal_here_opens_a_new_session_in_the_window(host):
    host._open_integrated_terminal("c")
    host.connect("c#1")
    host._open_terminal_at("c", "cd '/var/www'\r")
    assert host.started[-1] == ("c#2", "cd '/var/www'\r")
    host.connect("c#2")
    assert host._terminal_windows["c"].session_count() == 2


def test_failed_connect_opens_no_window(host):
    host._open_integrated_terminal("c")
    host.connect("c#1", token=None)
    assert host._terminal_windows == {} and host.errors == ["refused"]


def test_reconnect_stays_in_the_window(host):
    host._open_integrated_terminal("c")
    host.connect("c#1")
    host._terminal_connecting.clear()
    host._on_terminal_reconnect("c#1")
    host.connect("c#2")
    window = host._terminal_windows["c"]
    assert host._terminal_conn_tabs["c"] == ["c#2"] and window.session_count() == 1
    assert window.has_panel(host._terminal_panels["c#2"])


def test_window_size_is_remembered(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from src.terminal.terminal_window import TerminalWindow
    first = TerminalWindow("c", "web", "dark")
    first.resize(700, 450)
    first.show()
    first.force_close()
    second = TerminalWindow("c", "web", "dark")
    assert (second.width(), second.height()) == (700, 450)
    second.force_close()
