"""The tray menu: one submenu per connection (src/ui/system_tray.py)."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Main:
    def __init__(self):
        self.calls = []
        for name in ("_on_mount", "_on_unmount", "_on_open_explorer",
                     "_open_terminal_from_tray", "_open_file_browser_from_tray"):
            setattr(self, name, lambda cid, n=name: self.calls.append((n, cid)))

    def quit_app(self):
        pass


def _conn(cid, name, ftp=False, letter="X:"):
    return SimpleNamespace(id=cid, name=name, is_ftp=ftp, drive_letter=letter,
                           protocol_label="FTPS" if ftp else "SFTP")


@pytest.fixture
def tray(qapp):
    from src.i18n import set_language
    from src.ui.system_tray import SystemTray
    set_language("en")
    main = _Main()
    return SystemTray(main), main


def _submenus(tray):
    return [a for a in tray.contextMenu().actions() if a.menu() is not None]


def test_one_submenu_per_host_in_list_order(tray):
    tray, main = tray
    tray.update_connections_menu(
        [_conn("b", "beta"), _conn("a", "alpha", letter="Y:"), _conn("f", "files", ftp=True)],
        {"a": "W:"})
    menus = _submenus(tray)
    assert [m.text() for m in menus] == ["○ beta (X:)", "✓ alpha (W:)", "○ files (FTPS)"]


def test_entries_of_ssh_and_ftp_hosts(tray):
    tray, main = tray
    tray.update_connections_menu([_conn("a", "alpha"), _conn("m", "mounted"),
                                  _conn("f", "files", ftp=True)], {"m": "M:"})
    texts = [[a.text() for a in m.menu().actions()] for m in _submenus(tray)]
    assert texts == [
        ["Connect as X:", "Open terminal", "Open in the file browser"],
        ["Disconnect M:", "Open in Windows Explorer", "Open terminal", "Open in the file browser"],
        ["Open in the file browser"],                     # FTP: no drive, no terminal
    ]


def test_entries_call_the_main_window(tray):
    tray, main = tray
    tray.update_connections_menu([_conn("a", "alpha"), _conn("m", "mounted")], {"m": "M:"})
    for sub in _submenus(tray):
        for action in sub.menu().actions():
            action.trigger()
    assert main.calls == [
        ("_on_mount", "a"), ("_open_terminal_from_tray", "a"), ("_open_file_browser_from_tray", "a"),
        ("_on_unmount", "m"), ("_on_open_explorer", "m"), ("_open_terminal_from_tray", "m"),
        ("_open_file_browser_from_tray", "m"),
    ]


def test_ampersand_in_a_name_is_shown(tray):
    tray, main = tray
    tray.update_connections_menu([_conn("f", "R&D", ftp=True)], {})
    assert _submenus(tray)[0].text() == "○ R&&D (FTPS)"


@pytest.mark.parametrize("client, location, shown", [
    ("xterm", "panel", True), ("xterm", "window", False), ("ssh", "panel", False)])
def test_terminal_from_the_tray(qapp, client, location, shown):
    from src.ui import main_window as mw
    calls = []
    window = SimpleNamespace(
        _mgr=SimpleNamespace(get_settings=lambda: SimpleNamespace(terminal_client=client)),
        _terminal_location=lambda cid: location,
        _show_main_window=lambda: calls.append("show"),
        _panel_mode=mw._PANEL_NONE,
        _main_stack=SimpleNamespace(currentIndex=lambda: 0),
        _on_ssh_requested=lambda cid: calls.append(("ssh", cid)))
    mw.MainWindow._open_terminal_from_tray(window, "a")
    assert calls == (["show"] if shown else []) + [("ssh", "a")]


def test_file_browser_from_the_tray_shows_the_window(qapp):
    from src.ui.main_window import MainWindow
    calls = []
    window = SimpleNamespace(_show_main_window=lambda: calls.append("show"),
                             _open_sftp_browser=lambda cid, mounted_only: calls.append(
                                 (cid, mounted_only)))
    MainWindow._open_file_browser_from_tray(window, "f")
    assert calls == ["show", ("f", False)]
