"""Notes per connection and the order of the connection list (drag and drop)."""

import os
import sqlite3
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtCore import QMimeData, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import QDropEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from src.ui.card_order import MIME_TYPE, CardDragController, reordered  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    import src.auth_manager as am
    from src.database import init_db
    monkeypatch.setattr(am, "is_keyring_available", lambda: False)
    init_db()
    am.AuthManager.register("alice", "password-123")
    return am.UserConnectionManager(am.AuthManager.authenticate("alice", "password-123"))


@pytest.mark.parametrize("moved, before, after, expected", [
    ("c", "a", None, ["c", "a", "b", "d"]),
    ("a", None, "d", ["b", "c", "d", "a"]),
    ("a", "c", None, ["b", "a", "c", "d"]),
    ("d", None, "b", ["a", "b", "d", "c"]),
    ("b", "b", None, ["a", "b", "c", "d"]),        # onto itself
    ("x", "a", None, ["a", "b", "c", "d"]),        # unknown card
    ("a", None, None, ["b", "c", "d", "a"]),
])
def test_reordered(moved, before, after, expected):
    assert reordered(["a", "b", "c", "d"], moved, before, after) == expected


def test_hidden_cards_keep_their_order():
    # Filter shows a and d only; d is dropped onto a: b and c stay as they were.
    assert reordered(["a", "b", "c", "d"], "d", before="a") == ["d", "a", "b", "c"]
    # a is dropped below d (the last shown card): it goes right after d.
    assert reordered(["a", "b", "c", "d", "e"], "a", after="d") == ["b", "c", "d", "a", "e"]


def _drop(controller, widget, conn_id, y):
    mime = QMimeData()
    mime.setData(MIME_TYPE, conn_id.encode())
    event = QDropEvent(QPointF(20, y), Qt.DropAction.MoveAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    return controller.eventFilter(widget, event)


def test_drop_lands_between_the_cards(qapp):
    widget = QWidget()
    layout = QVBoxLayout(widget)
    cards = {}
    for cid in ("a", "b", "c"):
        card = QWidget()
        card.setFixedHeight(40)
        layout.addWidget(card)
        cards[cid] = card
    widget.resize(300, 200)
    widget.show()
    qapp.processEvents()
    drops = []
    controller = CardDragController(widget, lambda: list(cards.items()),
                                    lambda *args: drops.append(args))
    top_of_b = cards["b"].geometry().top()
    assert _drop(controller, widget, "c", top_of_b + 5) is True        # upper half of b
    assert _drop(controller, widget, "a", cards["c"].geometry().bottom() + 20) is True
    cards["b"].hide()                                                  # filtered away
    qapp.processEvents()                       # c moves up to where b was; b keeps that place
    assert _drop(controller, widget, "a", cards["c"].geometry().top() + 5) is True
    assert _drop(controller, widget, "c", cards["a"].geometry().bottom() - 2) is True
    assert drops == [("c", "b", None), ("a", None, "c"), ("a", "c", None), ("c", "c", None)]
    other = QMimeData()
    other.setText("x")
    event = QDropEvent(QPointF(5, 5), Qt.DropAction.MoveAction, other,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    assert controller.eventFilter(widget, event) is False             # not a card
    widget.close()


def test_order_and_notes_are_stored(mgr, tmp_path):
    from src.config import Connection
    ids = []
    for name in ("one", "two", "three"):
        c = mgr.add(Connection(name=name, host=f"{name}.example.org", user="u",
                               notes=f"Wartung {name}: Sonntag 03:00" if name != "two" else ""))
        ids.append(c.id)
    assert [c.name for c in mgr.get_connections()] == ["one", "two", "three"]
    mgr.set_order([ids[2], ids[0], ids[1]])
    assert [c.name for c in mgr.get_connections()] == ["three", "one", "two"]
    later = mgr.add(Connection(name="four", host="four.example.org", user="u"))
    assert mgr.get_connections()[-1].id == later.id                    # new ones at the end

    one = mgr.get_by_id(ids[0])
    assert one.notes == "Wartung one: Sonntag 03:00"
    one.notes = "neu: Kontakt Frau Muster\nTel. 123"
    mgr.update(one)
    assert mgr.get_by_id(ids[0]).notes == "neu: Kontakt Frau Muster\nTel. 123"

    from src.database import get_db_path
    raw = open(get_db_path(), "rb").read()
    assert b"Kontakt Frau Muster" not in raw and b"Sonntag" not in raw
    with sqlite3.connect(get_db_path()) as db:
        cols = [row[1] for row in db.execute("PRAGMA table_info(connections)")]
    assert {"notes_enc", "notes_iv"} <= set(cols)


def test_filter_finds_notes():
    from src.connection_filter import matches
    conn = SimpleNamespace(name="web", host="example.org", user="deploy",
                           notes="Kunde Muster, Wartung sonntags")
    assert matches(conn, "muster")
    assert matches(conn, "web sonntags")
    assert not matches(conn, "montags")
    assert matches(SimpleNamespace(name="web", host="h", user="u"), "web")   # no notes field


def test_connection_drop_in_the_main_window():
    from src.ui.main_window import MainWindow
    stored, refreshed = [], []
    conns = [SimpleNamespace(id=i) for i in ("a", "b", "c")]
    window = SimpleNamespace(_mgr=SimpleNamespace(get_connections=lambda: conns,
                                                  set_order=stored.append),
                             _refresh_list=lambda: refreshed.append(1))
    MainWindow._on_card_dropped(window, "c", "a", None)
    MainWindow._on_card_dropped(window, "a", "a", None)                # no change: nothing stored
    assert stored == [["c", "a", "b"]] and refreshed == [1]
