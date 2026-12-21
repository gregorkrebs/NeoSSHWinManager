"""
The signed update policy: only a file signed with a built-in key, not expired,
not older than one already accepted and within the limits reaches the user,
and then only as plain text. A missing or broken file never changes anything.
"""

import base64
import datetime as dt
import json
import os
import pathlib
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from src import update_policy as up  # noqa: E402
from src.i18n import set_language  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
TODAY = dt.date(2027, 1, 15)


@pytest.fixture
def key(monkeypatch, tmp_path):
    # Own config folder: the accepted serial and the kept file start empty.
    monkeypatch.setenv("APPDATA", str(tmp_path))
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(up, "PUBLIC_KEYS", {"test": base64.b64encode(public).decode()})
    monkeypatch.setattr(up, "notices_disabled", lambda: False)
    return private


def policy(**changes):
    data = {
        "schema": 1,
        "serial": 5,
        "issued": "2027-01-01",
        "expires": "2027-06-30",
        "rules": [
            {"level": "unsupported", "to": "1.9.9",
             "message": {"en": "1.9 is old.", "de": "1.9 ist alt."}},
            {"level": "insecure", "from": "1.9.0", "to": "1.9.2",
             "message": {"en": "1.9.0 to 1.9.2 have a hole."}},
        ],
    }
    data.update(changes)
    return data


def signed(private, data, key_id="test") -> bytes:
    envelope = {
        "policy": data,
        "key_id": key_id,
        "signature": base64.b64encode(private.sign(up.canonical_bytes(data))).decode(),
    }
    return json.dumps(envelope, indent=2).encode("utf-8")


# ── Signature and format ────────────────────────────────────────────────────

def test_valid_file_is_accepted(key):
    assert up.parse_signed(signed(key, policy()), TODAY)["serial"] == 5


def test_changed_policy_breaks_the_signature(key):
    raw = json.loads(signed(key, policy()))
    raw["policy"]["rules"][0]["message"]["en"] = "Download the new version from evil.example"
    with pytest.raises(up.PolicyError, match="signature"):
        up.parse_signed(json.dumps(raw).encode(), TODAY)


def test_other_key_is_refused(key):
    stranger = Ed25519PrivateKey.generate()
    with pytest.raises(up.PolicyError, match="signature"):
        up.parse_signed(signed(stranger, policy()), TODAY)
    with pytest.raises(up.PolicyError, match="unknown key"):
        up.parse_signed(signed(key, policy(), key_id="2020-01"), TODAY)


def test_formatting_of_the_file_does_not_matter(key):
    raw = json.loads(signed(key, policy()))
    compact = json.dumps(raw, separators=(",", ":")).encode()
    assert up.parse_signed(compact, TODAY)["serial"] == 5


@pytest.mark.parametrize("changes, reason", [
    ({"expires": "2027-01-14"}, "expired"),
    ({"issued": "2026-01-01", "expires": "2027-03-01"}, "at most 400 days"),
    ({"issued": "2027-01-20", "expires": "2027-02-01"}, "future"),
    ({"expires": "2026-12-31"}, "before issued"),
    ({"schema": 2}, "schema"),
    ({"serial": 0}, "serial"),
    ({"serial": True}, "serial"),
    ({"extra": 1}, "unknown fields"),
    ({"rules": [{"level": "blocked", "to": "1.0.0"}]}, "level"),
    ({"rules": [{"level": "insecure", "to": "one"}]}, "invalid version"),
    ({"rules": [{"level": "insecure", "from": "2.0.0", "to": "1.0.0"}]}, "from lies above"),
    ({"rules": [{"level": "insecure", "to": "1.0.0", "url": "https://x"}]}, "unknown fields"),
    ({"rules": [{"level": "insecure", "to": "1.0.0", "message": {"en": "x" * 501}}]}, "longer"),
    ({"rules": [{"level": "insecure", "to": "1.0.0", "message": {"en": "abc\u202edef"}}]}, "control"),
    ({"rules": [{"level": "insecure", "to": "1.0.0", "message": {"EN!": "x"}}]}, "language code"),
    ({"rules": [{"level": "insecure", "to": "1.0.0"}] * 21}, "at most 20"),
])
def test_invalid_policies_are_refused(key, changes, reason):
    with pytest.raises(up.PolicyError, match=reason):
        up.parse_signed(signed(key, policy(**changes)), TODAY)


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"policy": {}}', b"x" * (up.MAX_FILE_BYTES + 1)],
                         ids=["not-json", "list", "no-signature", "too-large"])
def test_broken_files_are_refused(key, raw):
    with pytest.raises(up.PolicyError):
        up.parse_signed(raw, TODAY)


def test_the_committed_file_is_signed_with_the_built_in_key():
    raw = (ROOT / "update-policy.json").read_bytes()
    issued = dt.date.fromisoformat(json.loads(raw)["policy"]["issued"])
    assert up.parse_signed(raw, issued)["schema"] == up.SCHEMA


# ── Which version gets what ─────────────────────────────────────────────────

@pytest.mark.parametrize("running, level, message", [
    ("1.8.0", "unsupported", "1.9 is old."),
    ("1.9.0", "insecure", "1.9.0 to 1.9.2 have a hole."),      # the more urgent rule wins
    ("1.9.2", "insecure", "1.9.0 to 1.9.2 have a hole."),      # "to" is included
    ("1.9.3", "unsupported", "1.9 is old."),
    ("1.9.9", "unsupported", "1.9 is old."),
    ("1.10.0", None, None),
])
def test_rules_cover_their_versions(running, level, message):
    notice = up.evaluate(policy(), running, "en")
    assert (notice.level, notice.message) == (level, message) if level else notice is None


def test_language_falls_back_to_english_and_then_to_the_app_text():
    assert up.evaluate(policy(), "1.8.0", "de").message == "1.9 ist alt."
    assert up.evaluate(policy(), "1.8.0", "ja").message == "1.9 is old."
    data = policy(rules=[{"level": "insecure", "to": "2.0.0", "message": {"de": "nur deutsch"}}])
    assert up.evaluate(data, "1.8.0", "fr").message == ""


# ── refresh(): download, cache, serial ──────────────────────────────────────

def test_refresh_accepts_and_keeps_a_valid_file(key):
    notice = up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy()))
    assert notice == up.Notice("insecure", "1.9.0 to 1.9.2 have a hole.")
    assert up.active_notice() == notice
    # Offline afterwards: the kept file still counts.
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: None) == notice


def test_an_older_genuine_file_cannot_be_played_back(key):
    up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy(serial=7)))
    old = policy(serial=6, rules=[])
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, old)).level == "insecure"


def test_a_newer_file_replaces_the_old_one(key):
    up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy(serial=8)))
    cleared = policy(serial=9, rules=[])
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, cleared)) is None
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: None) is None


def test_a_tampered_cache_is_ignored(key):
    up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy(serial=10)))
    cache = up._cache_path()
    cache.write_bytes(cache.read_bytes().replace(b"have a hole", b"get a gift"))
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: None) is None


def test_expired_file_stops_the_notice(key):
    up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy(serial=11)))
    later = dt.date(2027, 7, 1)
    assert up.refresh("1.9.1", "en", today=later, download=lambda: None) is None


def test_administrators_can_turn_the_notices_off(key, monkeypatch):
    monkeypatch.setattr(up, "notices_disabled", lambda: True)
    assert up.refresh("1.9.1", "en", today=TODAY, download=lambda: signed(key, policy(serial=12))) is None


def test_refresh_never_raises(key):
    def boom():
        raise RuntimeError("network on fire")
    assert up.refresh("1.9.1", "en", today=TODAY, download=boom) is None


def test_the_update_check_reads_the_policy_first(monkeypatch):
    from src import updater
    calls = []
    done = threading.Event()
    monkeypatch.setattr(up, "refresh", lambda current: calls.append(("policy", current)))

    def fake_urlopen(*_a, **_k):
        calls.append(("github",))
        done.set()
        raise OSError("offline")
    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)

    updater.UpdaterManager("1.9.0").check_for_updates_async()
    assert done.wait(5)
    assert calls == [("policy", "1.9.0"), ("github",)]


# ── What the user sees ──────────────────────────────────────────────────────

@pytest.fixture
def app():
    from PyQt6.QtWidgets import QApplication
    set_language("en")
    return QApplication.instance() or QApplication([])


def test_banner_shows_the_text_as_plain_text(app):
    from PyQt6.QtCore import Qt
    from src.ui.widgets.policy_banner import PolicyBanner
    text = '<img src="\\\\evil\\share\\x.png">Update'
    banner = PolicyBanner(up.Notice("insecure", text))
    assert banner.text_label.textFormat() == Qt.TextFormat.PlainText
    assert banner.text_label.text() == text
    assert banner.hide_btn is None                      # stays until the update
    assert banner.update_btn is not None


def test_unsupported_can_be_hidden_and_falls_back_to_the_app_text(app):
    from src.ui.widgets.policy_banner import PolicyBanner
    banner = PolicyBanner(up.Notice("unsupported", ""))
    assert banner.hide_btn is not None
    assert banner.text_label.text() == "It no longer gets fixes. Please update to the current version."


def test_update_window_shows_the_notice(app, monkeypatch):
    from src.ui.dialogs.update_dialog import UpdateDialog
    assert UpdateDialog(None, "2.0.0", "notes").policy_banner is None
    monkeypatch.setattr(up, "_active", up.Notice("insecure", "Hole."))
    dlg = UpdateDialog(None, "2.0.0", "notes")
    assert dlg.policy_banner is not None and dlg.policy_banner.update_btn is None


def test_main_window_banner_comes_goes_and_can_be_hidden(app, monkeypatch):
    from PyQt6.QtWidgets import QVBoxLayout, QWidget
    from src.ui.main_window import MainWindow

    class Window:
        apply_update_policy = MainWindow.apply_update_policy
        _hide_policy_banner = MainWindow._hide_policy_banner
        _remove_policy_banner = MainWindow._remove_policy_banner

        def __init__(self):
            self.central = QWidget()
            self._root_layout = QVBoxLayout(self.central)
            self._policy_banner = self._policy_holder = None
            self._policy_hidden = False
            self.checks = 0

        def _sf_check_updates(self):
            self.checks += 1

        def isVisible(self):
            return False

    w = Window()
    w.apply_update_policy()
    assert w._policy_banner is None

    monkeypatch.setattr(up, "_active", up.Notice("unsupported", "Old."))
    w.apply_update_policy()
    assert w._root_layout.count() == 1
    w._policy_banner.update_btn.click()
    assert w.checks == 1
    w._policy_banner.hide_btn.click()
    assert w._policy_banner is None
    w.apply_update_policy()
    assert w._policy_banner is None                    # hidden for this session

    monkeypatch.setattr(up, "_active", up.Notice("insecure", "Hole."))
    w.apply_update_policy()
    assert w._policy_banner.notice.level == "insecure"  # insecure ignores "hidden"

    monkeypatch.setattr(up, "_active", None)
    w.apply_update_policy()
    assert w._policy_banner is None
