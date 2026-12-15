"""
tests/test_help_links.py – Help buttons open the online docs at the right
page and anchor, in the UI language.
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src import help_links


def test_help_url_follows_the_ui_language():
    from src.i18n import current_language, set_language
    before = current_language()
    try:
        set_language("de")
        assert help_links.help_url("connections", "field-remote-path") == \
            "https://www.neosshwinmanager.org/de/docs/verbindungen#field-remote-path"
        set_language("es")
        assert help_links.help_url("connections") == "https://www.neosshwinmanager.org/es/docs/conexiones"
        set_language("fr")
        assert help_links.help_url("connections", "field-host") == \
            "https://www.neosshwinmanager.org/fr/docs/connexions#field-host"
        set_language("zh-tw")
        assert help_links.help_url("settings", "x") == "https://www.neosshwinmanager.org/zh-tw/docs/configuration#x"
        set_language("ar")      # no Arabic docs: English
        assert help_links.help_url("connections") == "https://www.neosshwinmanager.org/en/docs/connections"
    finally:
        set_language(before)


def test_every_anchor_the_form_uses_is_known():
    src = open(os.path.join(os.path.dirname(__file__), "..", "src", "ui", "main_window.py"), encoding="utf-8").read()
    used = set(re.findall(r'"(field-[a-z-]+)"', src))
    assert used and used <= set(help_links.CONNECTION_FIELDS)


def test_every_page_has_every_site_language():
    for page, paths in help_links.PAGES.items():
        assert set(paths) == {"de", "en", "es", "fr", "ja", "nl", "pt-br", "ru", "uk", "zh-cn", "zh-tw"}, page
        for lang, path in paths.items():
            assert path.startswith(f"/{lang}/docs/"), (page, lang)
