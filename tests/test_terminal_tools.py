"""
The integrated terminal's search, keys, clipboard and font size.

assets/terminal/term-tools.js runs in node here (skipped without node); the
page itself needs Qt WebEngine and is checked through its template.
"""

import json
import os
import pathlib
import shutil
import subprocess
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS = ROOT / "assets" / "terminal" / "term-tools.js"
NODE = shutil.which("node")


def _js(expression: str):
    """Evaluate *expression* with T = term-tools.js in node; its JSON result."""
    if NODE is None:
        pytest.skip("node is not installed")
    script = (f"const T = require({json.dumps(str(TOOLS))});"
              f"process.stdout.write(JSON.stringify({expression}));")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


LINES = ["$ ls", "error: disk full", "ok", "ERROR again, error twice", "$"]


def test_search_starts_at_the_bottom_and_goes_up():
    found = _js(f"""(() => {{
        const L = {json.dumps(LINES)};
        const a = T.find(L, 'error', null, true);
        const b = T.find(L, 'error', a, true);
        const c = T.find(L, 'error', b, true);
        const d = T.find(L, 'error', c, true);        // wraps to the bottom again
        return [a, b, c, d];
    }})()""")
    assert found == [{"row": 3, "index": 13}, {"row": 3, "index": 0},
                     {"row": 1, "index": 0}, {"row": 3, "index": 13}]


def test_search_downwards_and_without_matches():
    found = _js(f"""(() => {{
        const L = {json.dumps(LINES)};
        const a = T.find(L, 'ERROR', {{row: 1, index: 0}}, false);
        return [a, T.find(L, 'ERROR', a, false), T.find(L, 'nothing', null, true),
                T.find(L, '', null, true), T.find([], 'x', null, true), T.count(L, 'error')];
    }})()""")
    assert found == [{"row": 3, "index": 0}, {"row": 3, "index": 13}, None, None, None, 3]


def test_single_match_is_found_again():
    assert _js("T.find(['abc'], 'b', {row: 0, index: 1}, true)") == {"row": 0, "index": 1}
    assert _js("T.find(['abc'], 'b', {row: 0, index: 1}, false)") == {"row": 0, "index": 1}


def test_wide_characters_are_selected_by_their_cells():
    # "日本 ok": 日 and 本 take two cells each, so "ok" starts in column 5.
    cells = [{"chars": "日", "width": 2}, {"chars": "", "width": 0},
             {"chars": "本", "width": 2}, {"chars": "", "width": 0},
             {"chars": " ", "width": 1}, {"chars": "o", "width": 1}, {"chars": "k", "width": 1}]
    result = _js(f"""(() => {{
        const line = T.lineFromCells({json.dumps(cells)});
        return [line.text, T.cellRange(line, 3, 2), T.cellRange(line, 0, 2)];
    }})()""")
    assert result == ["日本 ok", {"col": 5, "length": 2}, {"col": 0, "length": 4}]


@pytest.mark.parametrize("event, selected, action", [
    ({"code": "KeyC", "key": "c"}, False, None),                   # Ctrl+C goes to the shell
    ({"code": "KeyC", "key": "c"}, True, "copy"),
    ({"code": "KeyC", "key": "C", "shiftKey": True}, False, "copy"),
    ({"code": "KeyV", "key": "v"}, False, "paste"),
    ({"code": "KeyV", "key": "V", "shiftKey": True}, False, "paste"),
    ({"code": "KeyF", "key": "f"}, False, None),                   # bash, less and vim use it
    ({"code": "KeyF", "key": "F", "shiftKey": True}, False, "search"),
    ({"code": "BracketRight", "key": "+"}, False, "zoomIn"),       # German layout
    ({"code": "Equal", "key": "="}, False, "zoomIn"),              # US layout
    ({"code": "NumpadAdd", "key": "+"}, False, "zoomIn"),
    ({"code": "Minus", "key": "-"}, False, "zoomOut"),
    ({"code": "Digit0", "key": "0"}, False, "zoomReset"),
    ({"code": "KeyQ", "key": "@", "altKey": True}, False, None),    # AltGr+Q on a German keyboard
    ({"code": "KeyD", "key": "d"}, False, None),
])
def test_keys(event, selected, action):
    ev = {"type": "keydown", "ctrlKey": True, "shiftKey": False, "altKey": False, **event}
    assert _js(f"T.keyAction({json.dumps(ev)}, {json.dumps(selected)})") == action


def test_keys_without_ctrl_and_other_events_go_to_the_shell():
    assert _js("T.keyAction({type: 'keydown', ctrlKey: false, code: 'KeyV', key: 'v'}, true)") is None
    assert _js("T.keyAction({type: 'keyup', ctrlKey: true, code: 'KeyV', key: 'v'}, true)") is None


@pytest.mark.parametrize("event, sequence", [
    ({"key": "ArrowLeft", "altKey": True}, "\x1b[1;5D"),          # word left in bash
    ({"key": "ArrowRight", "altKey": True}, "\x1b[1;5C"),
    ({"key": "ArrowUp", "altKey": True}, "\x1b[1;5A"),
    ({"key": "ArrowDown", "altKey": True}, "\x1b[1;5B"),
    ({"key": "ArrowLeft", "altKey": True, "ctrlKey": True}, None),   # AltGr
    ({"key": "ArrowLeft", "altKey": True, "shiftKey": True}, None),
    ({"key": "ArrowLeft", "altKey": True, "metaKey": True}, None),
    ({"key": "ArrowLeft"}, None),
    ({"key": "b", "altKey": True}, None),
    ({"key": "constructor", "altKey": True}, None),
])
def test_alt_arrows_send_what_xterm_5_sent(event, sequence):
    """xterm.js 6 dropped its Alt+arrow -> Ctrl+arrow mapping; the page keeps it."""
    assert _js(f"T.altArrow({json.dumps(event)})") == sequence


def test_page_takes_alt_arrows_and_keeps_the_scroll_speed():
    page = (ROOT / "assets" / "terminal" / "index.html").read_text(encoding="utf-8")
    assert "TT.altArrow(ev)" in page and "term.input(arrow)" in page
    assert "scrollSensitivity: 2," in page
    assert '<script src="addon-fit.js">' in page and '<script src="addon-web-links.js">' in page
    for name in ("xterm.js", "xterm.css", "addon-fit.js", "addon-web-links.js"):
        assert (ROOT / "assets" / "terminal" / name).is_file()


def test_font_size_is_kept_in_range():
    assert _js("[T.clampFont(7), T.clampFont(33), T.clampFont('x'), T.clampFont(14.4)]") == \
        [8, 32, 13, 14]


# ── Python side ──────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_page_gets_every_text_and_the_font_size(monkeypatch):
    from src.i18n import set_language
    from src.terminal import terminal_panel
    set_language("fr")
    try:
        html = terminal_panel._build_html("ws://127.0.0.1:1/ws/t", "#000000", "#ffffff",
                                          "#00aaaa", "#111111", font_size=40)
    finally:
        set_language("en")
    assert "{{" not in html
    assert "TT.clampFont(32)" in html
    assert '<script src="term-tools.js"></script>' in html
    start = html.index("const L = ") + len("const L = ")
    labels = json.loads(html[start:html.index(";\n", start)])
    assert labels["copy"] == "Copier" and labels["count"].count("{n}") == 1
    assert set(labels) >= {"placeholder", "older", "newer", "close", "none", "count", "copy",
                           "paste", "selectAll", "search", "ctrl", "shift"}


def test_labels_cannot_end_the_script(monkeypatch):
    from src.terminal import terminal_panel
    monkeypatch.setattr("src.i18n.tr", lambda key, **kw: "</script><b>'\"")
    text = terminal_panel._labels()
    assert "</" not in text and json.loads(text)["copy"] == "</script><b>'\""


def test_clipboard_and_font_size_through_the_bridge(qapp):
    from PyQt6.QtGui import QGuiApplication
    from src.terminal.web_channel_bridge import TerminalWebBridge
    bridge = TerminalWebBridge(SimpleNamespace(), "c#1")
    sizes = []
    bridge.font_size_changed.connect(sizes.append)
    bridge.copyText("uptime\n")
    assert QGuiApplication.clipboard().text() == "uptime\n"
    QGuiApplication.clipboard().setText("df -h")
    assert bridge.clipboardText() == "df -h"
    bridge.copyText("")                                   # nothing selected: clipboard stays
    assert QGuiApplication.clipboard().text() == "df -h"
    bridge.fontSizeChanged(99)
    bridge.fontSizeChanged(15)
    assert sizes == [32, 15]


def test_font_size_goes_to_every_terminal_and_is_stored(qapp):
    from src.ui.main_window import MainWindow
    saved, applied = [], []
    settings = SimpleNamespace(terminal_font_size=13)
    window = SimpleNamespace(
        _mgr=SimpleNamespace(get_settings=lambda: settings, save_settings=saved.append),
        _terminal_panels={k: SimpleNamespace(set_font_size=lambda n, k=k: applied.append((k, n)))
                          for k in ("a#1", "b#1")},
        _panel_mode=None)
    MainWindow._on_terminal_font_size(window, 40)
    assert settings.terminal_font_size == 32 and saved == [settings]
    assert sorted(applied) == [("a#1", 32), ("b#1", 32)]
    MainWindow._on_terminal_font_size(window, 32)         # unchanged: not stored again
    assert saved == [settings]


def test_settings_keep_the_font_size(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    import src.auth_manager as am
    from src.config import AppSettings
    from src.database import init_db
    monkeypatch.setattr(am, "is_keyring_available", lambda: False)
    init_db()
    user = am.AuthManager.register("alice", "password-123")
    mgr = am.UserConnectionManager(am.AuthManager.authenticate("alice", "password-123"))
    assert mgr.get_settings().terminal_font_size == 13
    assert mgr.get_settings().terminal_display == "panel"
    mgr.save_settings(AppSettings(terminal_font_size=18, terminal_display="window"))
    assert (mgr.get_settings().terminal_font_size, mgr.get_settings().terminal_display) == \
        (18, "window")
    mgr.save_settings(AppSettings(terminal_font_size=2, terminal_display="other"))
    assert (mgr.get_settings().terminal_font_size, mgr.get_settings().terminal_display) == \
        (8, "panel")
    assert user is not None
