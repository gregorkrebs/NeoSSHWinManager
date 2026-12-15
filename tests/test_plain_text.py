"""
Text from servers and imported files is never interpreted as HTML: an image
reference in a file name would make Windows contact the host it names and
send the user's login response there.
"""

import os
import pathlib
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QImage  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from src.ui.plain_label import PlainLabel, plain_tooltip  # noqa: E402

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def markup(tmp_path):
    """A text whose image is 333 px high if anything renders it."""
    image = QImage(10, 333, QImage.Format.Format_RGB32)
    path = tmp_path / "probe.png"
    assert image.save(str(path))
    return f'<img src="{path.as_uri()}">'


def test_probe_is_rendered_by_a_normal_label(qapp, markup):
    assert QLabel(markup).sizeHint().height() >= 333        # else the tests below prove nothing


@pytest.mark.parametrize("make", [
    lambda t: PlainLabel(t),
    lambda t: PlainLabel(text=t),
    lambda t: (lambda lbl: (lbl.setText(t), lbl)[1])(PlainLabel()),
])
def test_plain_label_shows_markup_literally(qapp, markup, make):
    label = make(markup)
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.text() == markup
    assert label.sizeHint().height() < 100


def test_message_boxes_show_markup_literally(qapp, markup):
    from src.ui.dialogs.styled_message_box import StyledInputDialog, StyledMessageBox
    for dlg in (StyledInputDialog(None, markup, markup), ):
        for label in dlg.findChildren(QLabel):
            assert label.textFormat() == Qt.TextFormat.PlainText or not label.text()
    assert StyledMessageBox is not None


def test_tooltips_escape_markup_only_when_there_is_some(qapp, markup):
    assert plain_tooltip("/srv/www/index.html") == "/srv/www/index.html"
    assert plain_tooltip("C:\\a b\nline 2") == "C:\\a b\nline 2"
    escaped = plain_tooltip("/srv/" + markup)
    assert "<img" not in escaped and "&lt;img" in escaped
    assert QLabel(escaped).sizeHint().height() < 100
    assert "&amp;amp;" in plain_tooltip("a&amp;b")


def test_file_browser_tooltip_of_a_hostile_name(qapp, markup):
    from PyQt6.QtCore import Qt as _Qt
    from src.filebrowser.model import FileEntry
    from src.filebrowser.ui import models
    model = models.FileTableModel(local=False)
    name = markup.replace("/", "&#47;")
    model.set_entries([FileEntry(name=name, path="/up/" + name, is_dir=False)])
    tips = [model.data(model.index(r, models.COL_NAME), _Qt.ItemDataRole.ToolTipRole)
            for r in range(model.rowCount())]
    tips = [t for t in tips if t]
    assert tips and all("<img" not in t for t in tips)


def test_labels_are_plain_unless_they_set_a_format():
    """QLabel guesses whether its text is HTML; new labels have to use PlainLabel."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name in ("plain_label.py", "i18n.py"):
            continue
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        for i, line in enumerate(lines):
            if re.search(r"(?<![\w.#\"])QLabel\(", line) \
                    and "setTextFormat(" not in "".join(lines[i:i + 4]):
                offenders.append(f"{path.relative_to(SRC)}:{i + 1}")
    assert not offenders


def test_message_boxes_of_qt_set_the_format():
    offenders = []
    for path in SRC.rglob("*.py"):
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        for i, line in enumerate(lines):
            if re.search(r"\bQ(MessageBox|ErrorMessage)\(", line) \
                    and "setTextFormat(Qt.TextFormat.PlainText)" not in "".join(lines[i:i + 4]):
                offenders.append(f"{path.relative_to(SRC)}:{i + 1}")
            if re.search(r"\bQInputDialog\.|\bQMessageBox\.(warning|critical|information|question)\(", line):
                offenders.append(f"{path.relative_to(SRC)}:{i + 1}")
    assert not offenders
