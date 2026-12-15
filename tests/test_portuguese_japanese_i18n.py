"""Brazilian Portuguese and Japanese: locale aliases, complete catalogs,
typography, docs links and the Japanese UI font for kanji."""

import json
import re
from pathlib import Path
from string import Formatter

import pytest

from src import i18n

ROOT = Path(i18n._translations_root())
# The one text that contains a command line, whose quotes must stay straight.
COMMAND_KEYS = {"permrepair.blocked.body"}


def _catalog(code):
    return json.loads((ROOT / f"{code}.json").read_text(encoding="utf-8"))


@pytest.fixture
def app():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _back_to_english():
    yield
    i18n.set_language("en")


@pytest.mark.parametrize("value", ["pt-br", "pt-BR", "pt_BR", "pt", "pt-PT", "pt_PT", "pt-AO",
                                   "Portuguese", "português", "portugues", "Português (Brasil)"])
def test_portuguese_locales_map_to_pt_br(value):
    assert i18n._normalize_lang(value) == "pt-br"


@pytest.mark.parametrize("value", ["ja", "JA", "ja-JP", "ja_JP", "Japanese", "日本語", "jp"])
def test_japanese_locales_map_to_ja(value):
    assert i18n._normalize_lang(value) == "ja"


def test_listed_by_their_own_names():
    assert {"pt-br", "ja"} <= set(i18n.available_languages())
    assert i18n.LANGUAGE_NAMES["pt-br"] == "Português (Brasil)"
    assert i18n.LANGUAGE_NAMES["ja"] == "日本語"
    assert not i18n.is_rtl("pt-br") and not i18n.is_rtl("ja")


@pytest.mark.parametrize("code", ["pt-br", "ja"])
def test_catalog_is_complete_and_keeps_placeholders(code):
    english, catalog = _catalog("en"), _catalog(code)
    assert list(catalog) == list(english)

    def fields(text):
        return sorted(f for _, f, _, _ in Formatter().parse(text) if f is not None)

    for key, source in english.items():
        text = catalog[key]
        assert text.strip(), key
        assert fields(text) == fields(source), key
        assert text.count("\n") == source.count("\n"), key
        assert not re.search("[–—―]", text), key     # no dashes as punctuation


def test_portuguese_typography():
    for key, text in _catalog("pt-br").items():
        assert not re.search(r"\S [;?!](\s|$)", text), key          # no space before ; ? !
        if key not in COMMAND_KEYS:
            assert '"' not in text, key                              # “ ” instead of straight quotes


def test_japanese_typography():
    for key, text in _catalog("ja").items():
        # Japanese sentences end with 。！？ and quote with 「」, not with ASCII marks
        assert not re.search(r"[぀-ヿ一-鿿][.,!?;]($|\s)", text), key
        if key not in COMMAND_KEYS:
            assert '"' not in text, key


def test_runtime_translation():
    i18n.set_language("pt-br")
    assert i18n.tr("dialog.save") == "Salvar"
    assert i18n.tr("app.mounted_count", mounted=2, total=5) == "2/5 montadas"
    i18n.set_language("ja")
    assert i18n.tr("dialog.save") == "保存"
    assert i18n.tr("app.mounted_count", mounted=2, total=5) == "2/5 マウント済み"


def test_docs_open_in_the_ui_language():
    from src.help_links import help_url
    from src.ui.dialogs.about_dialog import docs_url
    i18n.set_language("pt-br")
    assert help_url("settings") == "https://www.neosshwinmanager.org/pt-br/docs/configuracoes"
    assert docs_url() == "https://www.neosshwinmanager.org/pt-br/docs/primeiros-passos"
    i18n.set_language("ja")
    assert help_url("connections", "field-host") == \
        "https://www.neosshwinmanager.org/ja/docs/connections#field-host"
    assert docs_url() == "https://www.neosshwinmanager.org/ja/docs/getting-started"


def test_language_change_listeners():
    seen = []
    i18n.on_language_change(seen.append)
    try:
        assert seen == ["en"]                   # called right away
        i18n.set_language("ja-JP")
        i18n.set_language("pt_BR")
        assert seen == ["en", "ja", "pt-br"]
    finally:
        i18n._listeners.remove(seen.append)


def test_japanese_font_in_front_only_while_japanese(app, monkeypatch):
    from PyQt6.QtGui import QFontDatabase
    from src.ui import script_fonts
    calls = []
    monkeypatch.setattr(script_fonts, "_active", None)
    monkeypatch.setattr(script_fonts, "japanese_font", lambda: "Yu Gothic UI")
    monkeypatch.setattr(QFontDatabase, "addApplicationFallbackFontFamily",
                        staticmethod(lambda script, family: calls.append(("add", script, family))))
    monkeypatch.setattr(QFontDatabase, "removeApplicationFallbackFontFamily",
                        staticmethod(lambda script, family: calls.append(("remove", script, family))))

    script_fonts.apply_for_language("ja")
    assert calls == [("add", s, "Yu Gothic UI") for s in script_fonts.SCRIPTS]
    calls.clear()
    script_fonts.apply_for_language("ja")       # nothing changes
    assert calls == []
    script_fonts.apply_for_language("zh-cn")    # Chinese keeps the system's choice
    assert calls == [("remove", s, "Yu Gothic UI") for s in script_fonts.SCRIPTS]
    assert script_fonts._active is None


def test_japanese_font_is_registered_with_qt(app):
    from PyQt6.QtCore import QChar
    from PyQt6.QtGui import QFontDatabase
    from src.ui import script_fonts
    family = script_fonts.japanese_font()
    if family is None:
        pytest.skip("no Japanese UI font in this Qt font database")
    try:
        script_fonts.apply_for_language("ja")
        assert family in QFontDatabase.applicationFallbackFontFamilies(QChar.Script.Script_Han)
    finally:
        script_fonts.apply_for_language("en")
    assert family not in QFontDatabase.applicationFallbackFontFamilies(QChar.Script.Script_Han)
