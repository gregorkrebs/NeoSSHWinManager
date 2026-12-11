"""Active language choice after an installation or update (src/language_choice.py)."""

import json
import os

import pytest

from src import language_choice as lc


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(lc, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr("src.config.get_config_dir", lambda: tmp_path)
    return tmp_path


def _prefs(cfg, data):
    (cfg / "install_prefs.json").write_text(json.dumps(data), encoding="utf-8")


def test_asks_on_first_start_without_setup(cfg):
    # portable version or an update from an older app: nothing recorded yet
    assert lc.needs_choice("1.9.0")


def test_asks_again_after_an_update(cfg):
    lc.record_choice("1.8.0", "de")
    assert not lc.needs_choice("1.8.0")
    assert lc.needs_choice("1.9.0")


def test_no_question_when_the_setup_of_this_version_asked(cfg):
    _prefs(cfg, {"version": "1.9.0", "language": "uk", "theme": "dark"})
    assert not lc.needs_choice("1.9.0")
    # the setup's answer goes to the next sign-in, once
    assert lc.take_pending_language() == "uk"
    assert lc.take_pending_language() is None


def test_setup_of_an_older_version_does_not_count(cfg):
    # install_prefs.json of the first installation stays on disk after updates
    _prefs(cfg, {"version": "1.8.0", "language": "en"})
    assert lc.needs_choice("1.9.0")
    _prefs(cfg, {"language": "en"})  # setups before the choice wrote no version
    assert lc.needs_choice("1.9.0")


def test_choice_seeds_new_accounts_and_keeps_other_prefs(cfg):
    _prefs(cfg, {"language": "en", "theme": "light", "start_with_windows": True})
    assert lc.record_choice("1.9.0", "zh_TW") == "zh-tw"
    prefs = json.loads((cfg / "install_prefs.json").read_text(encoding="utf-8"))
    assert prefs == {"language": "zh-tw", "theme": "light", "start_with_windows": True}
    assert lc.take_pending_language() == "zh-tw"


def test_unknown_version_never_blocks_the_start(cfg):
    assert not lc.needs_choice("")
    assert not lc.needs_choice("?")


def test_dialog_has_nothing_preselected():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from src.i18n import available_languages, set_language
    from src.ui.dialogs.language_choice_dialog import LanguageChoiceDialog
    try:
        dlg = LanguageChoiceDialog()
        assert dlg._list.count() == len(available_languages())
        assert dlg._list.selectedItems() == []
        assert not dlg._ok.isEnabled()
        assert dlg.selected_language() is None
        row = list(available_languages()).index("uk")
        dlg._list.item(row).setSelected(True)
        assert dlg.selected_language() == "uk"
        assert dlg._ok.isEnabled()
        assert dlg._ok.text() == "Продовжити"
    finally:
        set_language("en")
