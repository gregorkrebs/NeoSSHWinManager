from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QFrame,
    QWidget, QListWidget, QListWidgetItem, QAbstractItemView,
)
from PyQt6.QtCore import Qt

from src.i18n import tr, set_language, available_languages, LANGUAGE_NAMES, is_rtl
from src.ui.plain_label import PlainLabel


class LanguageChoiceDialog(QDialog):
    """
    Language choice on the first start after an installation or update
    (see src/language_choice.py). Every language is listed in its own name and
    none is preselected: the button stays disabled until the user picks one,
    so nobody clicks through in a language they did not choose. The dialog's
    own texts switch to the picked language right away.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dialogSurface")
        self.setMinimumWidth(460)
        self.setModal(True)
        self._code = None
        self._build_ui()
        self._retranslate()

    def selected_language(self):
        return self._code

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("dialogHeroCard")
        hero_l = QVBoxLayout(hero)
        hero_l.setContentsMargins(22, 20, 22, 20)
        hero_l.setSpacing(8)

        self._title = PlainLabel()
        self._title.setObjectName("dialogTitle")
        self._title.setWordWrap(True)
        hero_l.addWidget(self._title)

        self._lead = PlainLabel()
        self._lead.setObjectName("dialogLead")
        self._lead.setWordWrap(True)
        hero_l.addWidget(self._lead)
        outer.addWidget(hero)

        self._list = QListWidget()
        self._list.setObjectName("languageChoiceList")
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for code in available_languages():
            item = QListWidgetItem(LANGUAGE_NAMES.get(code, code))
            item.setData(Qt.ItemDataRole.UserRole, code)
            self._list.addItem(item)
        self._list.setCurrentRow(-1)
        self._list.clearSelection()
        rows = self._list.count()
        self._list.setMinimumHeight(min(rows, 9) * (self._list.sizeHintForRow(0) + 2) + 8)
        self._list.itemSelectionChanged.connect(self._on_pick)
        self._list.itemDoubleClicked.connect(lambda _item: self._ok.isEnabled() and self.accept())
        outer.addWidget(self._list, 1)

        btn_bar = QWidget()
        btn_bar.setObjectName("dialogBtnBar")
        bar = QHBoxLayout(btn_bar)
        bar.setContentsMargins(0, 10, 0, 0)
        bar.addStretch()
        self._ok = QPushButton()
        self._ok.setObjectName("primaryBtn")
        self._ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ok.setEnabled(False)
        self._ok.clicked.connect(self.accept)
        bar.addWidget(self._ok)
        outer.addWidget(btn_bar)

    def _on_pick(self):
        items = self._list.selectedItems()
        if not items:
            return
        self._code = items[0].data(Qt.ItemDataRole.UserRole)
        set_language(self._code)
        direction = Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight
        app = QApplication.instance()
        if app:
            app.setLayoutDirection(direction)
        self.setLayoutDirection(direction)
        self._ok.setEnabled(True)
        self._retranslate()

    def _retranslate(self):
        self.setWindowTitle(tr("langchoice.window_title"))
        self._title.setText(tr("langchoice.title"))
        self._lead.setText(tr("langchoice.body"))
        self._ok.setText(tr("langchoice.ok"))
