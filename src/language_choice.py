"""
language_choice.py – The user picks the app language actively, nothing preselected.

Asked once per app version, on the first start after an installation or an
update. In-app updates run the installer silently, so the setup cannot ask
then; the portable version has no setup at all. Not asked again when the
interactive setup of this very version already asked: it writes its version
into install_prefs.json next to the chosen language.

The choice
  - is used right away for the sign-in screen,
  - goes into install_prefs.json, which seeds the first account of a new
    installation (src/auth_manager.py, register),
  - is applied to the settings of the user who signs in next (main.py).
"""

import json

from src.config import get_config_dir, read_install_prefs
from src.i18n import _normalize_lang

STATE_FILE = "language_choice.json"
PREFS_FILE = "install_prefs.json"


def _state_path():
    return get_config_dir() / STATE_FILE


def _read_state() -> dict:
    try:
        with _state_path().open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def needs_choice(app_version: str) -> bool:
    """True if this version has not had an active language choice yet."""
    if not app_version or app_version == "?":
        return False
    if _read_state().get("version") == app_version:
        return False
    prefs = read_install_prefs()
    if prefs.get("version") == app_version and prefs.get("language"):
        # The setup of this version just asked: take its answer.
        _write_json(_state_path(), {
            "version": app_version,
            "language": _normalize_lang(prefs["language"]),
            "pending": True,
        })
        return False
    return True


def record_choice(app_version: str, language: str) -> str:
    """Store the language picked in the dialog; returns the normalized code."""
    code = _normalize_lang(language)
    _write_json(_state_path(), {"version": app_version, "language": code, "pending": True})
    prefs = read_install_prefs()
    prefs["language"] = code
    _write_json(get_config_dir() / PREFS_FILE, prefs)
    return code


def take_pending_language() -> str | None:
    """The chosen language once, for the user who signs in next; then None."""
    state = _read_state()
    if not state.get("pending") or not state.get("language"):
        return None
    state["pending"] = False
    _write_json(_state_path(), state)
    return _normalize_lang(state["language"])
