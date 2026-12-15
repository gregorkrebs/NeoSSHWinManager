"""
help_links.py – Links from the app into the online documentation.

Every help button names a docs page and an anchor on it. The anchors are the
same in every language (the pages are built from one template); the page is
the one in the UI language, or the English one where the site has none
(Arabic).
"""

from __future__ import annotations

from src.i18n import current_language

SITE = "https://www.neosshwinmanager.org"

# page -> {site language: path}; the paths come from the site's _build/routes.json
PAGES = {
    "getting-started": {
        "de": "/de/docs/erste-schritte", "en": "/en/docs/getting-started",
        "es": "/es/docs/primeros-pasos", "fr": "/fr/docs/premiers-pas", "nl": "/nl/docs/aan-de-slag",
        "ru": "/ru/docs/nachalo-raboty", "uk": "/uk/docs/pochatok-roboty",
        "zh-cn": "/zh-cn/docs/getting-started", "zh-tw": "/zh-tw/docs/getting-started",
        "ja": "/ja/docs/getting-started", "pt-br": "/pt-br/docs/primeiros-passos",
    },
    "connections": {
        "de": "/de/docs/verbindungen", "en": "/en/docs/connections",
        "es": "/es/docs/conexiones", "fr": "/fr/docs/connexions", "nl": "/nl/docs/verbindingen",
        "ru": "/ru/docs/podklyucheniya", "uk": "/uk/docs/pidklyuchennya",
        "zh-cn": "/zh-cn/docs/connections", "zh-tw": "/zh-tw/docs/connections",
        "ja": "/ja/docs/connections", "pt-br": "/pt-br/docs/conexoes",
    },
    "settings": {
        "de": "/de/docs/einstellungen", "en": "/en/docs/configuration",
        "es": "/es/docs/configuracion", "fr": "/fr/docs/parametres", "nl": "/nl/docs/instellingen",
        "ru": "/ru/docs/nastroyki", "uk": "/uk/docs/nalashtuvannya",
        "zh-cn": "/zh-cn/docs/configuration", "zh-tw": "/zh-tw/docs/configuration",
        "ja": "/ja/docs/configuration", "pt-br": "/pt-br/docs/configuracoes",
    },
    "interface": {
        "de": "/de/docs/oberflaeche", "en": "/en/docs/interface",
        "es": "/es/docs/interfaz", "fr": "/fr/docs/interface", "nl": "/nl/docs/interface",
        "ru": "/ru/docs/interfeys", "uk": "/uk/docs/interfeys",
        "zh-cn": "/zh-cn/docs/interface", "zh-tw": "/zh-tw/docs/interface",
        "ja": "/ja/docs/interface", "pt-br": "/pt-br/docs/interface",
    },
    "users": {
        "de": "/de/docs/benutzer", "en": "/en/docs/users",
        "es": "/es/docs/usuarios", "fr": "/fr/docs/utilisateurs", "nl": "/nl/docs/gebruikers",
        "ru": "/ru/docs/polzovateli", "uk": "/uk/docs/korystuvachi",
        "zh-cn": "/zh-cn/docs/users", "zh-tw": "/zh-tw/docs/users",
        "ja": "/ja/docs/users", "pt-br": "/pt-br/docs/usuarios",
    },
}

# Anchors on the connections page, one per field of the connection form.
CONNECTION_FORM = "connection-form"
CONNECTION_FIELDS = (
    "field-template", "field-name", "field-protocol", "field-host", "field-port",
    "field-user", "field-auth-method", "field-password", "field-key", "field-ftp-options",
    "field-remote-path", "field-drive-letter", "field-cli-access", "field-putty-key",
    "field-groups", "field-save-as-template",
)


def help_url(page: str, anchor: str = "") -> str:
    """The docs URL of *page* (a key of PAGES) at *anchor*, in the UI language."""
    paths = PAGES[page]
    path = paths.get(current_language(), paths["en"])
    return SITE + path + (f"#{anchor}" if anchor else "")


def open_help(page: str, anchor: str = "") -> None:
    """Open the docs at *page*#*anchor* in the default browser."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl(help_url(page, anchor)))
