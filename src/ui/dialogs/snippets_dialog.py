"""Manage the command snippets of the terminal (see src/snippets.py)."""

from __future__ import annotations

import copy
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from src.i18n import tr
from src.snippets import cleaned, display_name, new_snippet
from src.ui.plain_label import PlainLabel
from src.ui.widgets.no_wheel import NoWheelComboBox


class SnippetsDialog(QDialog):
    """
    The snippets for every connection and those of *conn_id*, editable;
    snippets of other connections are kept as they are. ``result_snippets()``
    returns the whole list after "Save".
    """

    def __init__(self, snippets: list[dict], conn_id: Optional[str], conn_name: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dialogSurface")
        self.setWindowTitle(tr("snippets.title"))
        self.setModal(True)
        self.setMinimumSize(720, 460)
        self._conn_id = conn_id
        self._all = copy.deepcopy(snippets)
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(12)
        title = PlainLabel(tr("snippets.title"))
        title.setObjectName("dialogTitle")
        outer.addWidget(title)
        lead = PlainLabel(tr("snippets.lead"))
        lead.setObjectName("hintLabel")
        lead.setWordWrap(True)
        outer.addWidget(lead)

        body = QHBoxLayout()
        body.setSpacing(14)
        left = QVBoxLayout()
        self._list = QListWidget()
        self._list.setObjectName("dialogList")
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setMinimumWidth(230)
        self._list.currentRowChanged.connect(self._show_current)
        left.addWidget(self._list, 1)
        row = QHBoxLayout()
        self._new_btn = QPushButton(tr("snippets.new"))
        self._new_btn.setObjectName("secondaryBtn")
        self._new_btn.clicked.connect(self._add)
        self._delete_btn = QPushButton(tr("snippets.delete"))
        self._delete_btn.setObjectName("secondaryBtn")
        self._delete_btn.clicked.connect(self._delete)
        row.addWidget(self._new_btn)
        row.addWidget(self._delete_btn)
        row.addStretch()
        left.addLayout(row)
        body.addLayout(left)

        form = QWidget()
        fl = QVBoxLayout(form)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(6)
        fl.addWidget(PlainLabel(tr("snippets.name")))
        self._name = QLineEdit()
        self._name.setObjectName("formInput")
        self._name.setPlaceholderText(tr("snippets.name_placeholder"))
        self._name.textEdited.connect(self._store)
        fl.addWidget(self._name)
        fl.addWidget(PlainLabel(tr("snippets.command")))
        self._command = QPlainTextEdit()
        self._command.setObjectName("dialogText")
        self._command.setPlaceholderText(tr("snippets.command_placeholder"))
        self._command.textChanged.connect(self._store)
        fl.addWidget(self._command, 1)
        fl.addWidget(PlainLabel(tr("snippets.scope")))
        self._scope = NoWheelComboBox()
        self._scope.addItem(tr("snippets.scope.all"), None)
        if conn_id:
            self._scope.addItem(tr("snippets.scope.host", name=conn_name), conn_id)
        self._scope.currentIndexChanged.connect(self._store)
        fl.addWidget(self._scope)
        self._enter = QCheckBox(tr("snippets.enter"))
        self._enter.toggled.connect(self._store)
        fl.addWidget(self._enter)
        self._form = form
        body.addWidget(form, 1)
        outer.addLayout(body, 1)

        bar = QHBoxLayout()
        bar.addStretch()
        cancel = QPushButton(tr("dialog.cancel"))
        cancel.setObjectName("secondaryBtn")
        cancel.clicked.connect(self.reject)
        save = QPushButton(tr("snippets.save"))
        save.setObjectName("primaryBtn")
        save.clicked.connect(self.accept)
        for b in (cancel, save, self._new_btn, self._delete_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        bar.addWidget(cancel)
        bar.addWidget(save)
        outer.addLayout(bar)

        self._fill_list()
        if self._list.count():
            self._list.setCurrentRow(0)
        self._update_enabled()

    # ── list ─────────────────────────────────────────────────────────────────

    def _shown(self) -> list[dict]:
        return [s for s in self._all if s.get("conn_id") in (None, self._conn_id)]

    def _fill_list(self, select_id: Optional[str] = None) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for s in self._shown():
            item = QListWidgetItem(self._label(s))
            item.setData(Qt.ItemDataRole.UserRole, s["id"])
            self._list.addItem(item)
            if s["id"] == select_id:
                self._list.setCurrentItem(item)
        self._list.blockSignals(False)

    @staticmethod
    def _label(s: dict) -> str:
        name = display_name(s) or tr("snippets.unnamed")
        return name if s.get("conn_id") is None else f"{name}  ·  {tr('snippets.this_host')}"

    def _current(self) -> Optional[dict]:
        item = self._list.currentItem()
        if item is None:
            return None
        sid = item.data(Qt.ItemDataRole.UserRole)
        return next((s for s in self._all if s["id"] == sid), None)

    def _show_current(self, _row: int = -1) -> None:
        s = self._current()
        self._loading = True
        self._name.setText(s["name"] if s else "")
        self._command.setPlainText(s["command"] if s else "")
        index = self._scope.findData(s.get("conn_id")) if s else 0
        self._scope.setCurrentIndex(max(0, index))
        self._enter.setChecked(bool(s and s.get("enter")))
        self._loading = False
        self._update_enabled()

    def _store(self, *_args) -> None:
        s = self._current()
        if s is None or self._loading:
            return
        s["name"] = self._name.text()
        s["command"] = self._command.toPlainText()
        s["conn_id"] = self._scope.currentData()
        s["enter"] = self._enter.isChecked()
        item = self._list.currentItem()
        if item is not None:
            item.setText(self._label(s))

    def _add(self) -> None:
        s = new_snippet(conn_id=None)
        self._all.append(s)
        self._fill_list(select_id=s["id"])
        self._show_current()
        self._name.setFocus()

    def _delete(self) -> None:
        s = self._current()
        if s is None:
            return
        row = self._list.currentRow()
        self._all = [x for x in self._all if x["id"] != s["id"]]
        self._fill_list()
        if self._list.count():
            self._list.setCurrentRow(min(row, self._list.count() - 1))
        self._show_current()

    def _update_enabled(self) -> None:
        has = self._current() is not None
        self._form.setEnabled(has)
        self._delete_btn.setEnabled(has)

    # ── result ───────────────────────────────────────────────────────────────

    def result_snippets(self) -> list[dict]:
        """Every snippet after editing; ones without a command are dropped."""
        return cleaned(self._all)
