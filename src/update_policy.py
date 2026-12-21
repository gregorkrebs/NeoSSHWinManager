"""
update_policy.py – Signed notices for versions that should be updated.

The app reads a small file from the repository, update-policy.json on main,
each time it checks for updates. The file names version ranges that are no
longer supported or have a known security problem, with a short text per
language. The app then shows a banner in the main window and the text in the
update window. It never stops working because of the file: it only tells the
user, and "continue anyway" always stays possible.

Whoever controls the file can show a text to every user, so the app trusts it
only within tight limits:

* Ed25519 signature over the policy, with a key kept outside the repository
  and the GitHub account. Without a valid signature the file is ignored.
* Serial number: a file with a lower serial than one already accepted is
  refused, so an old, genuine file cannot be played back.
* Expiry: a file must expire, at most 400 days after it was issued. An expired
  file is ignored; without a fresh one the notices simply stop.
* Plain text only, of limited length; no links, no downloads, no actions. The
  "Update now" button always uses the app's own update check.
* A failed download changes nothing: the last accepted file is used, and
  without one there is no notice.
* Administrators can turn the notices off with the registry value
  DisableUpdateNotices = 1 (DWORD) under
  HKLM or HKCU\\Software\\Policies\\NeoSSHWinManager.

Sign a new file with scripts/update_policy.py; docs/update-policy.md explains
the format and the steps.
"""

from __future__ import annotations

import base64
import datetime as _dt
import json
import re
import threading
import urllib.request
from dataclasses import dataclass

from packaging import version as _version

from src.app_logger import logger

POLICY_URL = "https://raw.githubusercontent.com/gregorkrebs/NeoSSHWinManager/main/update-policy.json"
# Fixed download page for the case the update check itself failed. Never taken
# from the policy file.
RELEASES_URL = "https://github.com/gregorkrebs/NeoSSHWinManager/releases/latest"

# Ed25519 public keys the app accepts, by key id (raw 32 bytes, base64). A new
# key is added here one release before it signs; the old one is removed later.
PUBLIC_KEYS: dict[str, str] = {
    "2026-12": "52Q0BXxz2AS6nX5Q481dGNJiIfbHPDPl3r0/V45kOls=",
}

SCHEMA = 1
LEVELS = ("unsupported", "insecure")          # in rising order of urgency
MAX_LIFETIME_DAYS = 400
MAX_CLOCK_SKEW_DAYS = 2
MAX_FILE_BYTES = 64 * 1024
MAX_RULES = 20
MAX_MESSAGE_CHARS = 500
FETCH_TIMEOUT = 8

_CACHE_NAME = "update_policy.json"
_REGISTRY_PATH = r"Software\Policies\NeoSSHWinManager"
_REGISTRY_VALUE = "DisableUpdateNotices"

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LANG_RE = re.compile(r"^[a-z]{2,3}(-[a-z]{2,4})?$")
# Everything below a space except line feed, plus DEL and the bidi controls
# that can make a text read differently from how it is stored.
_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")

_RULE_KEYS = {"level", "from", "to", "message"}
_POLICY_KEYS = {"schema", "serial", "issued", "expires", "rules"}


class PolicyError(ValueError):
    """The file is not a valid, signed policy; it is ignored."""


@dataclass(frozen=True)
class Notice:
    level: str          # "unsupported" or "insecure"
    message: str        # plain text, may be empty


# ── Format ──────────────────────────────────────────────────────────────────

def canonical_bytes(policy: dict) -> bytes:
    """The exact bytes that are signed: sorted keys, no spaces, UTF-8."""
    return json.dumps(policy, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _parse_date(value, field: str) -> _dt.date:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise PolicyError(f"{field} must be a date like 2027-06-30")
    try:
        return _dt.date.fromisoformat(value)
    except ValueError as e:
        raise PolicyError(f"{field}: {e}") from None


def _parse_version(value, field: str) -> _version.Version:
    if not isinstance(value, str) or not value:
        raise PolicyError(f"{field} must be a version like 1.9.0")
    try:
        return _version.Version(value)
    except _version.InvalidVersion:
        raise PolicyError(f"{field}: invalid version {value!r}") from None


def _check_message(message) -> None:
    if not isinstance(message, dict):
        raise PolicyError("message must map language codes to texts")
    for lang, text in message.items():
        if not isinstance(lang, str) or not _LANG_RE.match(lang):
            raise PolicyError(f"invalid language code {lang!r}")
        if not isinstance(text, str):
            raise PolicyError(f"message[{lang}] must be a text")
        if len(text) > MAX_MESSAGE_CHARS:
            raise PolicyError(f"message[{lang}] is longer than {MAX_MESSAGE_CHARS} characters")
        if _CONTROL_RE.search(text):
            raise PolicyError(f"message[{lang}] contains control characters")


def validate_policy(policy, today: _dt.date) -> dict:
    """
    Check the content of a policy (the signature is checked before). Returns
    the policy; raises PolicyError. A file of a newer format (schema) raises
    too: this version cannot know what it means.
    """
    if not isinstance(policy, dict):
        raise PolicyError("policy must be an object")
    unknown = set(policy) - _POLICY_KEYS
    if unknown:
        raise PolicyError(f"unknown fields: {', '.join(sorted(unknown))}")
    if policy.get("schema") != SCHEMA:
        raise PolicyError(f"unsupported schema {policy.get('schema')!r}")

    serial = policy.get("serial")
    if not isinstance(serial, int) or isinstance(serial, bool) or serial < 1:
        raise PolicyError("serial must be a whole number from 1")

    issued = _parse_date(policy.get("issued"), "issued")
    expires = _parse_date(policy.get("expires"), "expires")
    if expires < issued:
        raise PolicyError("expires lies before issued")
    if (expires - issued).days > MAX_LIFETIME_DAYS:
        raise PolicyError(f"a policy may be valid for at most {MAX_LIFETIME_DAYS} days")
    if issued > today + _dt.timedelta(days=MAX_CLOCK_SKEW_DAYS):
        raise PolicyError("issued lies in the future")
    if expires < today:
        raise PolicyError("the policy has expired")

    rules = policy.get("rules")
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise PolicyError(f"rules must be a list of at most {MAX_RULES} entries")
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise PolicyError(f"rules[{i}] must be an object")
        unknown = set(rule) - _RULE_KEYS
        if unknown:
            raise PolicyError(f"rules[{i}]: unknown fields: {', '.join(sorted(unknown))}")
        if rule.get("level") not in LEVELS:
            raise PolicyError(f"rules[{i}]: level must be one of {', '.join(LEVELS)}")
        upper = _parse_version(rule.get("to"), f"rules[{i}].to")
        if "from" in rule:
            lower = _parse_version(rule.get("from"), f"rules[{i}].from")
            if lower > upper:
                raise PolicyError(f"rules[{i}]: from lies above to")
        _check_message(rule.get("message", {}))
    return policy


def _public_key(key_id):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    encoded = PUBLIC_KEYS.get(key_id) if isinstance(key_id, str) else None
    if not encoded:
        raise PolicyError(f"unknown key {key_id!r}")
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(encoded, validate=True))
    except Exception:
        raise PolicyError(f"key {key_id!r} is not usable") from None


def parse_signed(raw: bytes, today: _dt.date) -> dict:
    """Verify a signed file and return its policy; raises PolicyError."""
    from cryptography.exceptions import InvalidSignature

    if len(raw) > MAX_FILE_BYTES:
        raise PolicyError("file is too large")
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PolicyError("file is not JSON") from None
    if not isinstance(envelope, dict) or set(envelope) != {"policy", "key_id", "signature"}:
        raise PolicyError("file must hold exactly policy, key_id and signature")
    policy = envelope["policy"]
    if not isinstance(policy, dict):
        raise PolicyError("policy must be an object")
    try:
        signature = base64.b64decode(envelope["signature"], validate=True)
    except Exception:
        raise PolicyError("signature is not base64") from None

    try:
        _public_key(envelope["key_id"]).verify(signature, canonical_bytes(policy))
    except InvalidSignature:
        raise PolicyError("signature does not match") from None
    return validate_policy(policy, today)


# ── Evaluation ──────────────────────────────────────────────────────────────

def _pick_message(message: dict, language: str) -> str:
    if not message:
        return ""
    language = (language or "").lower()
    for candidate in (language, language.split("-")[0], "en"):
        if candidate in message:
            return message[candidate].strip()
    return ""


def evaluate(policy: dict, current_version: str, language: str) -> Notice | None:
    """The most urgent rule that covers the running version, if any."""
    try:
        running = _version.Version(current_version)
    except _version.InvalidVersion:
        return None
    best: Notice | None = None
    for rule in policy.get("rules", []):
        upper = _version.Version(rule["to"])
        lower = _version.Version(rule["from"]) if "from" in rule else None
        if running > upper or (lower is not None and running < lower):
            continue
        notice = Notice(rule["level"], _pick_message(rule.get("message", {}), language))
        if best is None or LEVELS.index(notice.level) > LEVELS.index(best.level):
            best = notice
    return best


# ── Opt-out, cache, serial ──────────────────────────────────────────────────

def notices_disabled() -> bool:
    """DisableUpdateNotices = 1 under HKLM or HKCU\\Software\\Policies\\NeoSSHWinManager."""
    try:
        import winreg
    except ImportError:
        return False
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, _REGISTRY_PATH) as key:
                value, _kind = winreg.QueryValueEx(key, _REGISTRY_VALUE)
            if int(value) != 0:
                return True
        except (OSError, ValueError, TypeError):
            continue
    return False


def _cache_path():
    from src.config import get_config_dir
    return get_config_dir() / _CACHE_NAME


def _read_cache() -> bytes | None:
    try:
        return _cache_path().read_bytes()
    except OSError:
        return None


def _write_cache(raw: bytes) -> None:
    path = _cache_path()
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_bytes(raw)
        tmp.replace(path)
    except OSError as e:
        logger.warning(f"Update policy: could not keep the file ({e})")


def _accepted_serial() -> int:
    from src.config import _read_config_file
    entry = _read_config_file().get("update_policy")
    serial = entry.get("serial") if isinstance(entry, dict) else None
    return serial if isinstance(serial, int) and not isinstance(serial, bool) else 0


def _store_serial(serial: int) -> None:
    from src.config import _read_config_file, _write_config_file
    data = _read_config_file()
    if isinstance(data.get("update_policy"), dict) and data["update_policy"].get("serial") == serial:
        return
    data["update_policy"] = {"serial": serial}
    try:
        _write_config_file(data)
    except OSError as e:
        logger.warning(f"Update policy: could not store the serial ({e})")


def _download() -> bytes | None:
    req = urllib.request.Request(POLICY_URL, headers={"User-Agent": "NeoSSHWinManager-Updater"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as response:
            return response.read(MAX_FILE_BYTES + 1)
    except Exception as e:
        logger.info(f"Update policy not available: {e}")
        return None


# ── State for the running app ───────────────────────────────────────────────

_lock = threading.Lock()
_active: Notice | None = None


def active_notice() -> Notice | None:
    """The notice for the running version after the last refresh()."""
    with _lock:
        return _active


def _set_active(notice: Notice | None) -> None:
    global _active
    with _lock:
        _active = notice


def _accept(raw: bytes | None, today: _dt.date, minimum_serial: int) -> dict | None:
    if raw is None:
        return None
    try:
        policy = parse_signed(raw, today)
    except PolicyError as e:
        logger.warning(f"Update policy ignored: {e}")
        return None
    if policy["serial"] < minimum_serial:
        logger.warning(f"Update policy ignored: serial {policy['serial']} is older than {minimum_serial}")
        return None
    return policy


def refresh(current_version: str, language: str = "", today: _dt.date | None = None,
            download=None) -> Notice | None:
    """
    Fetch the policy, fall back to the last accepted file, and work out the
    notice for the running version. Never raises; runs in a worker thread.
    """
    try:
        if notices_disabled():
            _set_active(None)
            return None
        if not language:
            from src.i18n import current_language
            language = current_language()
        today = today or _dt.date.today()
        minimum = _accepted_serial()

        fetched = (download or _download)()
        policy = _accept(fetched, today, minimum)
        if policy is not None:
            _write_cache(fetched)
            _store_serial(policy["serial"])
        else:
            policy = _accept(_read_cache(), today, minimum)

        notice = evaluate(policy, current_version, language) if policy else None
        _set_active(notice)
        return notice
    except Exception as e:
        logger.warning(f"Update policy check failed: {e}")
        return active_notice()
