"""
card_order.py – Sorting the connection list by drag and drop.

A card is dragged with the left mouse button; while it is over the list a
line shows where it will land. On the drop the main window stores the new
order (UserConnectionManager.set_order) and rebuilds the list, so the order
also applies to the tray menu.
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import QEvent, QMimeData, QObject, QPoint, Qt
from PyQt6.QtGui import QDrag
from PyQt6.QtWidgets import QApplication, QFrame, QWidget

MIME_TYPE = "application/x-neossh-connection"


def reordered(order: list[str], moved: str, before: Optional[str] = None,
              after: Optional[str] = None) -> list[str]:
    """
    *order* with *moved* placed just before *before*, else just after
    *after*, else at the end. Everything else keeps its order, also cards a
    filter hides.
    """
    if moved not in order or moved in (before, after):
        return list(order)
    rest = [cid for cid in order if cid != moved]
    if before in rest:
        i = rest.index(before)
    elif after in rest:
        i = rest.index(after) + 1
    else:
        i = len(rest)
    return rest[:i] + [moved] + rest[i:]


class CardDragController(QObject):
    """
    Starts drags on the cards and handles drops on the list.

    visible_cards(): [(conn_id, container)] of the shown cards, top to bottom,
    as children of *list_widget*. on_drop(moved, before, after) gets the id
    of the card that is dropped and of its new neighbour.
    """

    def __init__(self, list_widget: QWidget,
                 visible_cards: Callable[[], list[tuple[str, QWidget]]],
                 on_drop: Callable[[str, Optional[str], Optional[str]], None],
                 accent: str = "#14b8a6") -> None:
        super().__init__(list_widget)
        self._list = list_widget
        self._visible = visible_cards
        self._on_drop = on_drop
        self._press: Optional[QPoint] = None
        self._pressed_id: Optional[str] = None
        self._indicator = QFrame(list_widget)
        self._indicator.setObjectName("cardDropIndicator")
        self._indicator.setFixedHeight(3)
        self._indicator.hide()
        self.set_accent(accent)
        list_widget.setAcceptDrops(True)
        list_widget.installEventFilter(self)

    def set_accent(self, accent: str) -> None:
        self._indicator.setStyleSheet(f"background-color: {accent}; border-radius: 1px;")

    def attach(self, card: QWidget, conn_id: str) -> None:
        card.setProperty("conn_id", conn_id)
        card.installEventFilter(self)

    # ── where a drop lands ───────────────────────────────────────────────────

    def drop_target(self, y: int) -> tuple[Optional[str], Optional[str], int]:
        """(before, after, y of the line) for a drop at *y* (list coordinates)."""
        cards = [(cid, w) for cid, w in self._visible() if w.isVisible()]
        for cid, w in cards:
            geo = w.geometry()
            if y < geo.center().y():
                return cid, None, geo.top() - 2
        if cards:
            last_id, last = cards[-1]
            return None, last_id, last.geometry().bottom() + 2
        return None, None, 0

    # ── events ───────────────────────────────────────────────────────────────

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._list:
            return self._list_event(event)
        return self._card_event(obj, event)

    def _card_event(self, card: QWidget, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._press = event.position().toPoint()
            self._pressed_id = card.property("conn_id")
        elif kind == QEvent.Type.MouseButtonRelease:
            self._press = None
        elif (kind == QEvent.Type.MouseMove and self._press is not None
              and event.buttons() & Qt.MouseButton.LeftButton
              and (event.position().toPoint() - self._press).manhattanLength()
              >= QApplication.startDragDistance()):
            self._start_drag(card)
            return True
        return False

    def _start_drag(self, card: QWidget) -> None:
        conn_id, hot_spot = self._pressed_id, self._press
        self._press = None
        if not conn_id:
            return
        drag = QDrag(card)
        mime = QMimeData()
        mime.setData(MIME_TYPE, conn_id.encode())
        drag.setMimeData(mime)
        drag.setPixmap(card.grab())
        drag.setHotSpot(hot_spot)
        drag.exec(Qt.DropAction.MoveAction)
        self._indicator.hide()

    def _list_event(self, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if not event.mimeData().hasFormat(MIME_TYPE):
                return False
            event.acceptProposedAction()
            _before, _after, y = self.drop_target(event.position().toPoint().y())
            self._indicator.setGeometry(8, max(0, y - 1), self._list.width() - 16, 3)
            self._indicator.show()
            self._indicator.raise_()
            return True
        if kind == QEvent.Type.DragLeave:
            self._indicator.hide()
            return False
        if kind == QEvent.Type.Drop:
            self._indicator.hide()
            if not event.mimeData().hasFormat(MIME_TYPE):
                return False
            moved = bytes(event.mimeData().data(MIME_TYPE)).decode()
            before, after, _y = self.drop_target(event.position().toPoint().y())
            event.acceptProposedAction()
            self._on_drop(moved, before, after)
            return True
        return False
