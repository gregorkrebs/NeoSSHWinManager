"""French: locale aliases, a complete catalog, French typography and links."""

import json
import re
from pathlib import Path
from string import Formatter

import pytest

from src import i18n

ROOT = Path(i18n._translations_root())


def _catalog(code):
    return json.loads((ROOT / f"{code}.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _back_to_english():
    yield
    i18n.set_language("en")


@pytest.mark.parametrize("value", ["fr", "FR", "fr-FR", "fr_CA", "fr-BE", "fr-CH", "French", "français", "francais"])
def test_french_locales_map_to_fr(value):
    assert i18n._normalize_lang(value) == "fr"


def test_french_is_listed_by_its_own_name():
    assert "fr" in i18n.available_languages()
    assert i18n.LANGUAGE_NAMES["fr"] == "Français"
    assert not i18n.is_rtl("fr")


def test_catalog_is_complete_and_keeps_placeholders():
    english, french = _catalog("en"), _catalog("fr")
    assert list(french) == list(english)

    def fields(text):
        return sorted(f for _, f, _, _ in Formatter().parse(text) if f is not None)

    for key, source in english.items():
        text = french[key]
        assert text.strip(), key
        assert fields(text) == fields(source), key
        assert text.count("\n") == source.count("\n"), key


def test_french_typography():
    for key, text in _catalog("fr").items():
        # no dashes as punctuation
        assert not re.search("[–—]", text), key
        # a no-break space, never a plain one, before : ; ? ! and inside guillemets
        assert not re.search(r"\S [:;?!](\s|$)", text), key
        assert "« " not in text and " »" not in text, key


def test_runtime_translation():
    i18n.set_language("fr")
    assert i18n.current_language() == "fr"
    assert i18n.tr("dialog.save") == "Enregistrer"
    assert i18n.tr("app.mounted_count", mounted=2, total=5) == "2/5 montées"


def test_docs_open_in_french():
    from src.help_links import help_url
    from src.ui.dialogs.about_dialog import docs_url
    i18n.set_language("fr")
    assert help_url("settings") == "https://www.neosshwinmanager.org/fr/docs/parametres"
    assert docs_url() == "https://www.neosshwinmanager.org/fr/docs/premiers-pas"
    i18n.set_language("de")
    assert docs_url() == "https://www.neosshwinmanager.org/de/docs/erste-schritte"
    i18n.set_language("ar")     # no Arabic docs: English
    assert docs_url() == "https://www.neosshwinmanager.org/en/docs/getting-started"
