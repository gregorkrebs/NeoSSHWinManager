"""
i18n.py – Simple translation system for NEO SSH-Win Manager.

Supported languages: English (default), German, Spanish, French, Brazilian
Portuguese, Russian, Ukrainian, Dutch, Arabic, Japanese, Simplified Chinese and
Traditional Chinese.
Language is stored per user in the app_settings table.
Translations loaded from src/translations/<lang>.json.

Usage:
    from src.i18n import tr, set_language
    set_language("de")
    lbl = QLabel(tr("settings.title"))
"""

import json
import os
import sys
from typing import Dict

_DEFAULT_LANG = "en"
_SUPPORTED = ("en", "de", "es", "fr", "pt-br", "ru", "uk", "nl", "ar", "ja", "zh-cn", "zh-tw")
# Languages written right-to-left – the UI mirrors its layout for these.
_RTL = ("ar",)

# Extra spellings accepted from older settings or locale-like values,
# mapped onto the supported codes above.
_ALIASES = {
    "deutsch": "de", "german": "de",
    "english": "en",
    "espanol": "es", "español": "es", "spanish": "es", "cas": "es",
    "french": "fr", "français": "fr", "francais": "fr",
    # Portuguese from Portugal and elsewhere reads the Brazilian texts.
    "pt": "pt-br", "portuguese": "pt-br", "português": "pt-br", "portugues": "pt-br",
    "brazilian portuguese": "pt-br", "português (brasil)": "pt-br",
    "russian": "ru", "русский": "ru", "russkij": "ru",
    "ukrainian": "uk", "українська": "uk", "ua": "uk",
    "nederlands": "nl", "dutch": "nl", "vls": "nl", "be-nl": "nl",
    "arabic": "ar", "عربي": "ar", "العربية": "ar",
    "japanese": "ja", "日本語": "ja", "jp": "ja",
    "zh": "zh-cn", "zh-sg": "zh-cn", "zh-my": "zh-cn",
    "zh-hk": "zh-tw", "zh-mo": "zh-tw",
    "简体中文": "zh-cn", "简体": "zh-cn", "中文": "zh-cn",
    "繁體中文": "zh-tw", "繁體": "zh-tw",
    "simplified chinese": "zh-cn", "traditional chinese": "zh-tw",
}

_current_lang: str = _DEFAULT_LANG
_cache: Dict[str, Dict[str, str]] = {}
# Called with the new code after every set_language (e.g. the UI's script fonts).
_listeners: list = []


def _normalize_lang(lang: str | None) -> str:
    """Normalize persisted/user-provided language identifiers to supported codes."""
    if not lang:
        return _DEFAULT_LANG
    value = str(lang).strip().lower().replace("_", "-")
    if value in _SUPPORTED:
        return value
    if value in _ALIASES:
        return _ALIASES[value]
    # An explicit script takes precedence over region (e.g. zh-Hant-CN).
    parts = value.split("-")
    if parts[0] == "zh":
        if "hant" in parts[1:]:
            return "zh-tw"
        if "hans" in parts[1:]:
            return "zh-cn"
        if any(region in parts[1:] for region in ("tw", "hk", "mo")):
            return "zh-tw"
        return "zh-cn"
    # Locale-like values ("de-DE", "es-419", "ar-EG", …) fall back to their base code.
    base = value.split("-", 1)[0]
    if base in _SUPPORTED:
        return base
    return _ALIASES.get(base, _DEFAULT_LANG)


def _translations_root() -> str:
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "src", "translations")
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "src", "translations")


def _load(lang: str) -> Dict[str, str]:
    if lang in _cache:
        return _cache[lang]
    path = os.path.join(_translations_root(), f"{lang}.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    _cache[lang] = data
    return data


def set_language(lang: str) -> None:
    global _current_lang
    normalized = _normalize_lang(lang)
    if normalized not in _SUPPORTED:
        normalized = _DEFAULT_LANG
    _current_lang = normalized
    _load(normalized)
    for callback in list(_listeners):
        try:
            callback(normalized)
        except Exception:
            pass


def on_language_change(callback) -> None:
    """Call *callback(code)* now and after every later set_language."""
    _listeners.append(callback)
    callback(_current_lang)


def current_language() -> str:
    return _current_lang


def available_languages() -> tuple:
    return _SUPPORTED


# Each language in its own name, for language pickers
LANGUAGE_NAMES = {
    "en": "English",
    "de": "Deutsch",
    "es": "Español",
    "fr": "Français",
    "pt-br": "Português (Brasil)",
    "ru": "Русский",
    "uk": "Українська",
    "nl": "Nederlands",
    "ar": "العربية",
    "ja": "日本語",
    "zh-cn": "简体中文",
    "zh-tw": "繁體中文",
}


def is_rtl(lang: str | None = None) -> bool:
    """True if the given (or current) language is written right-to-left."""
    return (_normalize_lang(lang) if lang else _current_lang) in _RTL


def tr(key: str, **kwargs) -> str:
    """Translate a key. Falls back to English, then to the key itself.
    Supports str.format-style substitution via kwargs."""
    text = _load(_current_lang).get(key)
    if text is None and _current_lang != _DEFAULT_LANG:
        text = _load(_DEFAULT_LANG).get(key)
    if text is None:
        text = key
    if kwargs:
        try:
            text = text.format(**kwargs)
        except Exception:
            pass
    return text
