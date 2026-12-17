# auth_manager.py – Benutzerverwaltung und Session für NEO SSH-Win Manager.
#
# Konzept:
#   - Benutzer registrieren sich mit Username + Passwort
#   - Login → Session (enc_key im Speicher, nie auf Disk im Klartext)
#   - Jeder Benutzer sieht nur seine eigenen Verbindungen
#   - Admin-Benutzer können andere Benutzer verwalten
#   - SSH-Passwörter werden mit dem benutzerspezifischen enc_key ver-/entschlüsselt

import contextlib
import hashlib
import json
import uuid
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.database import get_connection
from src.crypto import (
    hash_password, verify_password, generate_enc_key, PW_HASH_CURRENT, PW_HASH_LEGACY,
    encrypt_key, decrypt_key, encrypt, decrypt, is_available,
    is_keyring_available, store_key_in_credential_manager,
    retrieve_key_from_credential_manager, delete_key_from_credential_manager
)
from src.config import Connection, AppSettings, CliHistoryEntry
from src.app_logger import logger
from src.utils.secure_memory import SecureBytes, secure_wipe_bytes

# CWE-307: Brute-Force-Schutz — Tier-basiertes Lockout-Schema
#
# Jede Zeile: (Fehlversuche_im_Tier, Sperrdauer_in_Sekunden)
# Nach Ablauf der Sperre bekommt der Nutzer die nächste Tier-Menge an Versuchen.
# Der letzte Tier wiederholt sich unbegrenzt.
#
# Tier 1:  5 Versuche  →  30 s   (Tippfehler toleriert)
# Tier 2: 10 Versuche  →  10 min
# Tier 3:  5 Versuche  →   1 h
# Tier 4:  3 Versuche  →  24 h
# Tier 5+: 2 Versuche  →   7 Tage (Wiederholung)
_LOCKOUT_SCHEDULE: list[tuple[int, int]] = [
    (5,       30),
    (10,     600),
    (5,    3_600),
    (3,   86_400),
    (2,  604_800),
]

# SECURITY FIX (FINDING-05): _login_attempts is now a cache backed by the
# database.  On startup the cache is populated from the DB so that a process
# restart cannot be used to bypass lockouts.
_login_attempts: dict = {}   # key: username.lower() → {"count": int, "locked_until": float}
_LOGIN_LOCK = threading.Lock()


def _lockout_for_count(count: int) -> int:
    """Gibt Sperrdauer in Sekunden zurück, wenn `count` eine Tier-Grenze trifft, sonst 0."""
    cumulative = 0
    for threshold, duration in _LOCKOUT_SCHEDULE:
        cumulative += threshold
        if count == cumulative:
            return duration
    # Hinter dem letzten Tier: alle 2 weiteren Fehlversuche → 7 Tage
    last_boundary = sum(t for t, _ in _LOCKOUT_SCHEDULE)
    last_step, last_dur = _LOCKOUT_SCHEDULE[-1]
    if count > last_boundary and (count - last_boundary) % last_step == 0:
        return last_dur
    return 0


# Stand-in for unknown user names (see AuthManager.authenticate).
_DUMMY_HASH_HEX = "00" * 32
_DUMMY_SALT_HEX = "00" * 32


def _pw_hash_version(row) -> int:
    """Format of users.pw_hash (src/crypto.py PW_HASH_*); old rows lack the column."""
    try:
        return int(row["pw_hash_ver"]) if "pw_hash_ver" in row.keys() else PW_HASH_LEGACY
    except (TypeError, ValueError):
        return PW_HASH_LEGACY


# ------------------------------------------------------------------
# FINDING-05: Persistent login-attempt helpers
# ------------------------------------------------------------------

def _ensure_login_attempts_table() -> None:
    """Create the login_attempts persistence table if it does not exist."""
    try:
        with get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS login_attempts (
                    username_key TEXT PRIMARY KEY,
                    fail_count   INTEGER NOT NULL DEFAULT 0,
                    locked_until REAL    NOT NULL DEFAULT 0.0
                )
            """)
    except Exception as e:
        logger.warning(f"login_attempts Tabelle konnte nicht erstellt werden: {e}")


def _load_login_attempts_from_db() -> None:
    """Populate in-memory cache from the database on startup."""
    try:
        _ensure_login_attempts_table()
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT username_key, fail_count, locked_until FROM login_attempts"
            ).fetchall()
        with _LOGIN_LOCK:
            for row in rows:
                _login_attempts[row["username_key"]] = {
                    "count": row["fail_count"],
                    "locked_until": row["locked_until"],
                }
    except Exception as e:
        logger.warning(f"Fehlversuche konnten nicht aus DB geladen werden: {e}")


def _persist_login_attempt(key: str, attempt: dict) -> None:
    """Write a single attempt record to the database (called under _LOGIN_LOCK)."""
    try:
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO login_attempts (username_key, fail_count, locked_until)
                   VALUES (?, ?, ?)
                   ON CONFLICT(username_key) DO UPDATE SET
                     fail_count   = excluded.fail_count,
                     locked_until = excluded.locked_until""",
                (key, attempt["count"], attempt["locked_until"])
            )
    except Exception as e:
        logger.warning(f"Fehlversuch konnte nicht in DB persistiert werden: {e}")


def _clear_login_attempt_from_db(key: str) -> None:
    """Remove a successfully-authenticated user's attempt record from the DB."""
    try:
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM login_attempts WHERE username_key = ?", (key,)
            )
    except Exception as e:
        logger.warning(f"Login-Attempt konnte nicht aus DB gelöscht werden: {e}")


def _forget_login_attempts(username: str) -> None:
    """
    Drop the failed attempts and lockout of a name: after a password reset,
    when its account is deleted and when an account of this name is created.
    Up to 1.8.1 a deleted account passed its lockout on to a new one of the
    same name, which was refused with its right password.
    """
    key = (username or "").strip().lower()
    with _LOGIN_LOCK:
        _login_attempts.pop(key, None)
    _clear_login_attempt_from_db(key)


# Load persisted attempts when this module is first imported.
# This ensures lockouts survive process restarts (FINDING-05).
_load_login_attempts_from_db()


class LoginLockedError(Exception):
    """Wird geworfen, wenn ein Account wegen zu vieler Fehlversuche gesperrt ist."""
    def __init__(self, seconds_remaining: int, total_failures: int):
        self.seconds_remaining = seconds_remaining
        self.total_failures = total_failures
        super().__init__(
            f"Login gesperrt für {seconds_remaining}s ({total_failures} Fehlversuche)"
        )


class SingleUserModeError(RuntimeError):
    """A login mode switch was refused. *key* is the translation key of the
    message the UI shows."""
    def __init__(self, key: str):
        self.key = key
        super().__init__(key)

    @staticmethod
    def text_for(exc: Exception) -> str:
        """User-facing, translated message for an error from a mode switch."""
        from src.i18n import tr
        if isinstance(exc, SingleUserModeError):
            return tr(exc.key)
        return f"{tr('login.mode_failed')} ({exc})"


# ------------------------------------------------------------------
# Datenmodelle
# ------------------------------------------------------------------

@dataclass
class AppUser:
    id: str
    username: str
    is_admin: bool
    # enc_key wird NUR im RAM gehalten, nie persistiert
    _enc_key: bytes = field(default=b"", repr=False)

    @property
    def enc_key(self) -> bytes:
        return self._enc_key


# ------------------------------------------------------------------
# Session (Singleton – aktuell eingeloggter Benutzer)
# ------------------------------------------------------------------

class Session:
    _current_user: Optional[AppUser] = None
    # CWE-362: Lock verhindert Race Condition bei gleichzeitigem Login/Passwortänderung
    _lock: threading.RLock = threading.RLock()

    @classmethod
    def login(cls, user: AppUser) -> None:
        with cls._lock:
            cls._current_user = user
        logger.info(f"Benutzer eingeloggt: {user.username}")

    @classmethod
    def logout(cls) -> None:
        with cls._lock:
            if cls._current_user:
                logger.info(f"Benutzer ausgeloggt: {cls._current_user.username}")
            cls._current_user = None

    @classmethod
    def current(cls) -> Optional[AppUser]:
        with cls._lock:
            return cls._current_user

    @classmethod
    def is_logged_in(cls) -> bool:
        with cls._lock:
            return cls._current_user is not None

    @classmethod
    def is_admin(cls) -> bool:
        with cls._lock:
            return cls._current_user is not None and cls._current_user.is_admin

    @classmethod
    def update_enc_key(cls, user_id: str, enc_key: bytes) -> None:
        """Atomares Update des enc_key im Session-Objekt nach Passwortänderung."""
        with cls._lock:
            if cls._current_user and cls._current_user.id == user_id:
                cls._current_user._enc_key = enc_key


# ------------------------------------------------------------------
# Benutzerverwaltung
# ------------------------------------------------------------------

class AuthManager:

    # ------------------------------------------------------------------
    # Single-user mode
    #
    # The only account gets a random password that lives in Windows
    # Credential Manager, so the app signs in without a login dialog.
    # The account id and its encryption key stay the same when switching
    # between the modes; only the key wrapping changes.
    # ------------------------------------------------------------------

    _SINGLE_CREDENTIAL = "single_user_password"
    _SINGLE_USERNAME = "default"

    @staticmethod
    def single_user_mode_enabled() -> bool:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT single_user FROM application_mode WHERE id=1"
            ).fetchone()
        return bool(row and row["single_user"])

    @staticmethod
    def can_enable_single_user_mode() -> bool:
        if not is_keyring_available():
            return False
        with get_connection() as conn:
            return conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] <= 1

    @staticmethod
    def _set_single_user_mode(enabled: bool) -> None:
        with get_connection() as conn:
            conn.execute(
                "UPDATE application_mode SET single_user=? WHERE id=1",
                (int(enabled),),
            )

    @classmethod
    def authenticate_single_user(cls) -> Optional[AppUser]:
        """Sign in the account whose password is stored in Credential Manager.

        Returns None when single-user mode is off or the stored password is
        unavailable; the caller then shows the normal login dialog.
        """
        if not cls.single_user_mode_enabled():
            return None
        if not is_keyring_available():
            logger.warning("Single-User-Modus aktiv, aber die Windows-Anmeldeinformationsverwaltung ist nicht verfügbar.")
            return None
        password = retrieve_key_from_credential_manager(cls._SINGLE_CREDENTIAL)
        if not password:
            logger.warning("Single-User-Modus aktiv, aber das gespeicherte App-Passwort fehlt.")
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT username FROM users ORDER BY created_at LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return cls.authenticate(row["username"], password, stored=True)

    @classmethod
    def single_user_sign_in_failed(cls) -> bool:
        """
        Ask after sign_in_automatically() returned None: True when that was
        single-user mode failing (its password in Credential Manager is
        missing or wrong), not a password login. The normal login dialog
        cannot help then: nobody knows that password.
        """
        return cls.single_user_mode_enabled() and cls.has_any_users()

    @classmethod
    def _keep_single_credential(cls, label: str) -> bool:
        """
        Copy the stored single-user password to "single_user_password.<label>"
        before a new one replaces it. Every single-user database uses the same
        entry: replacing it destroyed the only key to a database that was set
        aside ("Start over"), or to the database an older entry belongs to.
        """
        old = retrieve_key_from_credential_manager(cls._SINGLE_CREDENTIAL)
        if not old:
            return False
        name = f"{cls._SINGLE_CREDENTIAL}.{label}"
        if store_key_in_credential_manager(old, name):
            logger.warning(f"Gespeichertes Single-User-Passwort aufbewahrt als {name}")
            return True
        logger.warning(f"Single-User-Passwort konnte nicht als {name} aufbewahrt werden")
        return False

    @staticmethod
    def _credential_label() -> str:
        return time.strftime("before-%Y%m%d-%H%M%S")

    @classmethod
    def start_over(cls) -> str:
        """
        Put the app's database aside (renamed, never deleted) and create an
        empty one, so the next start is like the first. Returns the name the
        old database has now. A stored single-user password is kept under
        "single_user_password.<that name>": it may still open the old one.
        """
        from src.database import init_db, set_aside_database
        name = set_aside_database()
        if cls._keep_single_credential(name):
            # Kept under the new name; the next start sets up a new one.
            delete_key_from_credential_manager(cls._SINGLE_CREDENTIAL)
        init_db()
        logger.warning(f"Datenbank beiseitegelegt als {name}; Neustart wie beim ersten Start.")
        return name

    @classmethod
    def initialize_single_user_mode(cls) -> AppUser:
        """First start: create the hidden ``default`` administrator."""
        if not is_keyring_available():
            raise SingleUserModeError("login.single_unavailable_keyring")
        if cls.has_any_users():
            raise SingleUserModeError("login.single_unavailable_users")
        import secrets
        password = secrets.token_urlsafe(32)
        user = cls.register(cls._SINGLE_USERNAME, password, is_admin=True)
        cls._keep_single_credential(cls._credential_label())
        if not store_key_in_credential_manager(password, cls._SINGLE_CREDENTIAL):
            with get_connection() as conn:
                conn.execute("DELETE FROM users WHERE id=?", (user.id,))
            raise SingleUserModeError("login.single_store_failed")
        cls._set_single_user_mode(True)
        return user

    @classmethod
    def sign_in_automatically(cls) -> Optional[AppUser]:
        """The account the app starts with without a login dialog, if any.

        Single-user mode signs in its account. On the very first start there
        is no account yet: single-user mode is set up, so nobody has to
        create an account before using the app; one with a password can be
        created later in the user management. Returns None when the login
        dialog is needed: password login is on, or Windows Credential
        Manager is unavailable on the first start.
        """
        user = cls.authenticate_single_user()
        if user is not None or cls.has_any_users():
            return user
        try:
            return cls.initialize_single_user_mode()
        except Exception as e:
            reason = e.key if isinstance(e, SingleUserModeError) else e
            logger.warning(f"Single-User-Modus beim ersten Start nicht eingerichtet ({reason}); Registrierung wird angezeigt.")
            return None

    @classmethod
    def enable_single_user_mode(cls) -> AppUser:
        """Switch the signed-in only account to automatic ``default`` login."""
        if not is_keyring_available():
            raise SingleUserModeError("login.single_unavailable_keyring")
        current = Session.current()
        if not current or not current.is_admin or not current.enc_key:
            # Not reachable from the UI: only administrators see the switch.
            raise SingleUserModeError("login.mode_failed")
        with get_connection() as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            row = conn.execute("SELECT id FROM users WHERE id=?", (current.id,)).fetchone()
        if count != 1 or not row:
            raise SingleUserModeError("login.single_unavailable_users")

        import secrets
        password = secrets.token_urlsafe(32)
        pw_hash, salt = hash_password(password)
        enc_key_enc, enc_key_iv = encrypt_key(
            current.enc_key, password, salt, kdf="argon2"
        )
        cls._keep_single_credential(cls._credential_label())
        if not store_key_in_credential_manager(password, cls._SINGLE_CREDENTIAL):
            raise SingleUserModeError("login.single_store_failed")
        try:
            with get_connection() as conn:
                conn.execute(
                    """UPDATE users SET username=?, pw_hash=?, pw_salt=?, pw_hash_ver=?,
                       enc_key_enc=?, enc_key_iv=?, enc_key_kdf='argon2',
                       is_admin=1 WHERE id=?""",
                    (cls._SINGLE_USERNAME, pw_hash, salt, PW_HASH_CURRENT,
                     enc_key_enc, enc_key_iv, current.id),
                )
                conn.execute("UPDATE application_mode SET single_user=1 WHERE id=1")
        except Exception:
            delete_key_from_credential_manager(cls._SINGLE_CREDENTIAL)
            raise
        user = AppUser(current.id, cls._SINGLE_USERNAME, True, current.enc_key)
        Session.login(user)
        return user

    @classmethod
    def migrate_single_user_to_multi_user(cls, username: str, password: str) -> AppUser:
        """Give the ``default`` account a name and password; login is required again."""
        if not cls.single_user_mode_enabled():
            raise SingleUserModeError("login.mode_failed")
        if not is_keyring_available():
            raise SingleUserModeError("login.single_unavailable_keyring")
        username = username.strip()
        if len(username) < 3 or len(password) < 8:
            raise ValueError("Username must have at least 3 characters and password at least 8 characters.")

        old_password = retrieve_key_from_credential_manager(cls._SINGLE_CREDENTIAL)
        if not old_password:
            raise SingleUserModeError("users.mode.credential_missing")
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (cls._SINGLE_USERNAME,),
            ).fetchone()
        if not row:
            raise SingleUserModeError("login.mode_failed")

        key = decrypt_key(
            row["enc_key_enc"], row["enc_key_iv"], old_password,
            row["pw_salt"], kdf=row["enc_key_kdf"],
        )
        pw_hash, salt = hash_password(password)
        enc_key_enc, enc_key_iv = encrypt_key(key, password, salt, kdf="argon2")
        with get_connection() as conn:
            conn.execute(
                """UPDATE users SET username=?, pw_hash=?, pw_salt=?, pw_hash_ver=?,
                   enc_key_enc=?, enc_key_iv=?, enc_key_kdf='argon2',
                   is_admin=1 WHERE id=?""",
                (username, pw_hash, salt, PW_HASH_CURRENT, enc_key_enc, enc_key_iv, row["id"]),
            )
            conn.execute("UPDATE application_mode SET single_user=0 WHERE id=1")

        # The stored password is no longer needed for automatic login.
        if not delete_key_from_credential_manager(cls._SINGLE_CREDENTIAL):
            logger.warning("Single-User-Passwort konnte nicht aus der Anmeldeinformationsverwaltung entfernt werden.")

        user = AppUser(row["id"], username, True, key)
        Session.login(user)
        return user

    # ------------------------------------------------------------------
    # Login screen
    # ------------------------------------------------------------------

    @staticmethod
    def record_login(user_id: str) -> None:
        """Remember who signed in last; the login screen takes its look from them."""
        with get_connection() as conn:
            conn.execute(
                "UPDATE users SET last_login_at = datetime('now') WHERE id = ?", (user_id,)
            )

    @staticmethod
    def set_user_language(user_id: str, language: str) -> None:
        """Store the language picked on the login screen for this user."""
        with get_connection() as conn:
            conn.execute(
                "UPDATE app_settings SET language = ? WHERE user_id = ?", (language, user_id)
            )

    @staticmethod
    def login_screen_appearance() -> dict:
        """Theme, accent colour, language and background network for the
        login screen.

        They are those of the user who signed in last (accounts from before
        last_login_at existed count as never signed in; then the oldest
        account wins). Before the first account exists, the installer's
        choices apply. None of these settings is encrypted.
        """
        with get_connection() as conn:
            row = conn.execute(
                """SELECT s.theme, s.accent_color, s.accent_text_color, s.language, s.background_network
                   FROM users u JOIN app_settings s ON s.user_id = u.id
                   ORDER BY u.last_login_at IS NULL, u.last_login_at DESC, u.created_at
                   LIMIT 1"""
            ).fetchone()
        if row:
            return {
                "theme": row["theme"] or "dark",
                "accent": row["accent_color"] or "",
                "accent_text": row["accent_text_color"] or "",
                "language": row["language"] or "en",
                "background_network": row["background_network"] != 0,
            }
        from src.config import read_install_prefs
        prefs = read_install_prefs()
        return {
            "theme": prefs.get("theme", "dark"),
            "accent": "",
            "accent_text": "",
            "language": prefs.get("language", "en"),
            "background_network": True,
        }

    @staticmethod
    def has_any_users() -> bool:
        with get_connection() as conn:
            row = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()
            return row["c"] > 0

    @staticmethod
    def register(username: str, password: str, is_admin: bool = False) -> AppUser:
        """
        Neuen Benutzer registrieren.
        Beim ersten Benutzer wird is_admin automatisch True gesetzt.
        """
        if not is_available():
            raise RuntimeError(
                "cryptography nicht installiert.\n"
                "Bitte ausführen: pip install cryptography"
            )

        with get_connection() as conn:
            # Erster Benutzer wird automatisch Admin
            count = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()["c"]
            if count == 0:
                is_admin = True

            pw_hash, salt = hash_password(password)
            enc_key = generate_enc_key()
            # Neue Benutzer erhalten Argon2 als KDF
            enc_key_enc, enc_key_iv = encrypt_key(enc_key, password, salt, kdf='argon2')
            user_id = str(uuid.uuid4())

            conn.execute(
                """INSERT INTO users
                   (id, username, pw_hash, pw_salt, pw_hash_ver, enc_key_enc, enc_key_iv,
                    enc_key_kdf, is_admin)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, username.strip(), pw_hash, salt, PW_HASH_CURRENT,
                 enc_key_enc, enc_key_iv, 'argon2', int(is_admin))
            )
            # Default-Einstellungen anlegen. Falls der Windows-Installer
            # Sprache/Theme/Autostart voreingestellt hat (install_prefs.json),
            # übernehmen wir diese für den neuen Benutzer statt der
            # Spalten-Defaults ('en' / 'dark' / 0).
            from src.config import read_install_prefs
            prefs = read_install_prefs()
            if prefs:
                conn.execute(
                    """INSERT INTO app_settings
                       (user_id, language, theme, start_with_windows)
                       VALUES (?, ?, ?, ?)""",
                    (
                        user_id,
                        prefs.get("language", "en"),
                        prefs.get("theme", "dark"),
                        int(bool(prefs.get("start_with_windows", False))),
                    )
                )
            else:
                conn.execute(
                    "INSERT INTO app_settings (user_id) VALUES (?)",
                    (user_id,)
                )

        # Guesses for this name from before the account existed do not count.
        _forget_login_attempts(username)
        user = AppUser(
            id=user_id,
            username=username.strip(),
            is_admin=is_admin,
            _enc_key=enc_key,
        )
        logger.info(f"Benutzer registriert: {username} (admin={is_admin})")
        return user

    @staticmethod
    def authenticate(username: str, password: str, *, stored: bool = False) -> Optional[AppUser]:
        """
        Login: Prüft Passwort und lädt den Encryption Key in den RAM.
        Returns None bei falschem Passwort/unbekanntem User.
        Raises LoginLockedError wenn der Account gesperrt ist.

        stored: the password comes from Windows Credential Manager (single-
        user mode), not from someone typing it. The lockout against guessing
        does not apply then: it kept the automatic login locked out after
        others had guessed at the account.
        """
        key = username.strip().lower()
        now = time.time()  # wall-clock: survives process restarts correctly

        # CWE-307: Aktive Sperre prüfen → sofort mit verbleibender Zeit melden
        with _LOGIN_LOCK if not stored else contextlib.nullcontext():
            attempt = {"locked_until": 0.0} if stored else \
                _login_attempts.get(key, {"count": 0, "locked_until": 0.0})
            if attempt["locked_until"] > now:
                remaining = int(attempt["locked_until"] - now) + 1
                logger.warning(
                    f"Login gesperrt für '{username}': noch {remaining}s "
                    f"(nach {attempt['count']} Fehlversuchen)"
                )
                raise LoginLockedError(remaining, attempt["count"])

        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),)
            ).fetchone()

        def _record_failure():
            """Zählt Fehlversuch; wirft LoginLockedError wenn Tier-Grenze getroffen.
            FINDING-05: count and locked_until are written to DB for persistence."""
            if stored:
                return 0
            with _LOGIN_LOCK:
                a = _login_attempts.get(key, {"count": 0, "locked_until": 0.0})
                a["count"] += 1
                lockout = _lockout_for_count(a["count"])
                if lockout > 0:
                    a["locked_until"] = time.time() + lockout  # wall-clock for DB persistence
                    logger.warning(
                        f"Login für '{username}' gesperrt für {lockout}s "
                        f"(Versuch #{a['count']})"
                    )
                _login_attempts[key] = a
                # SECURITY FIX (FINDING-05): persist to DB so process restart
                # cannot reset the counter and bypass brute-force protection.
                _persist_login_attempt(key, a)
                return lockout

        if not row:
            # Spend the time a real check costs, so the response time does
            # not tell which user names exist.
            verify_password(password, _DUMMY_HASH_HEX, _DUMMY_SALT_HEX, PW_HASH_CURRENT)
            lockout = _record_failure()
            logger.warning(f"Login fehlgeschlagen: Benutzer '{username}' nicht gefunden.")
            if lockout:
                raise LoginLockedError(lockout, _login_attempts[key]["count"])
            return None

        pw_hash_ver = _pw_hash_version(row)
        if not verify_password(password, row["pw_hash"], row["pw_salt"], pw_hash_ver):
            lockout = _record_failure()
            logger.warning(f"Login fehlgeschlagen: Falsches Passwort für '{username}'.")
            if lockout:
                raise LoginLockedError(lockout, _login_attempts[key]["count"])
            return None

        kdf = row["enc_key_kdf"] if "enc_key_kdf" in row.keys() else "pbkdf2"
        try:
            enc_key = decrypt_key(
                row["enc_key_enc"], row["enc_key_iv"],
                password, row["pw_salt"], kdf=kdf
            )
        except Exception as e:
            logger.error(f"Encryption Key konnte nicht entschlüsselt werden: {e}")
            return None

        user = AppUser(
            id=row["id"],
            username=row["username"],
            is_admin=bool(row["is_admin"]),
            _enc_key=enc_key,
        )

        # Transparente Migration beim ersten Login nach Update: Argon2 als
        # KDF und ein Passwort-Hash im aktuellen Format. Neues Salt, damit
        # weder Hash noch Schlüssel etwas mit den alten Werten teilen.
        if kdf != "argon2" or pw_hash_ver != PW_HASH_CURRENT:
            try:
                new_hash, new_salt = hash_password(password)
                new_enc, new_iv = encrypt_key(enc_key, password, new_salt, kdf='argon2')
                with get_connection() as db:
                    db.execute(
                        """UPDATE users SET pw_hash=?, pw_salt=?, pw_hash_ver=?,
                           enc_key_enc=?, enc_key_iv=?, enc_key_kdf='argon2' WHERE id=?""",
                        (new_hash, new_salt, PW_HASH_CURRENT, new_enc, new_iv, row["id"])
                    )
                logger.info(f"Passwort-/KDF-Migration abgeschlossen für Benutzer '{row['username']}'.")
            except Exception as e:
                logger.warning(f"KDF-Migration fehlgeschlagen (nicht kritisch): {e}")

        # Migration: Plaintext CLI-Keys → Encrypted + Metadaten-Verschlüsselung
        try:
            conn_mgr = UserConnectionManager(user)
            conn_mgr.migrate_cli_keys()
            conn_mgr.migrate_metadata_encryption()
        except Exception as e:
            logger.warning(f"Migrations fehlgeschlagen (nicht kritisch): {e}")

        # Erfolgreichen Login → Fehlversuchs-Zähler zurücksetzen (CWE-307)
        # FINDING-05: also clear from DB so persistent counter is removed.
        with _LOGIN_LOCK:
            _login_attempts.pop(key, None)
        _clear_login_attempt_from_db(key)

        return user

    @staticmethod
    def change_password(user_id: str, old_pw: str, new_pw: str) -> bool:
        """Passwort ändern und Encryption Key re-verschlüsseln."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()

        if not row or not verify_password(old_pw, row["pw_hash"], row["pw_salt"],
                                          _pw_hash_version(row)):
            return False

        kdf = row["enc_key_kdf"] if "enc_key_kdf" in row.keys() else "pbkdf2"

        try:
            enc_key = decrypt_key(
                row["enc_key_enc"], row["enc_key_iv"],
                old_pw, row["pw_salt"], kdf=kdf
            )
        except Exception:
            return False

        new_hash, new_salt = hash_password(new_pw)
        new_enc_key_enc, new_enc_key_iv = encrypt_key(enc_key, new_pw, new_salt, kdf='argon2')

        with get_connection() as conn:
            conn.execute(
                """UPDATE users SET pw_hash=?, pw_salt=?, pw_hash_ver=?, enc_key_enc=?, enc_key_iv=?,
                   enc_key_kdf='argon2' WHERE id=?""",
                (new_hash, new_salt, PW_HASH_CURRENT, new_enc_key_enc, new_enc_key_iv, user_id)
            )

        # CWE-362: Atomares Update über Session.update_enc_key (thread-safe)
        Session.update_enc_key(user_id, enc_key)

        logger.info(f"Passwort geändert für user_id={user_id}")
        return True

    @staticmethod
    def admin_reset_password(user_id: str) -> Optional[str]:
        """
        Admin-Reset: generiert neues Passwort + neuen enc_key für den User.

        Everything encrypted with the old key is unreadable without the old
        password: since 1.4 that is name, host, user and path of every
        connection too, not just the SSH passwords. Those connections are
        deleted (the dialog says so); left in place they showed up empty.
        Rows from before the encryption of the metadata keep their plain
        fields and lose only their secrets.

        Returns das neue Klartext-Passwort oder None wenn der User nicht existiert.
        Raises PermissionError wenn der Aufrufer kein Admin ist.
        """
        # SECURITY: verify caller has admin rights (defence-in-depth beyond UI layer)
        if not Session.is_admin():
            raise PermissionError("admin_reset_password: Admin-Rechte erforderlich")

        import secrets, string
        alphabet = string.ascii_letters + string.digits
        new_pw = ''.join(secrets.choice(alphabet) for _ in range(14))

        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, username FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if not row:
                return None

            new_hash, new_salt = hash_password(new_pw)
            new_enc_key = generate_enc_key()
            new_enc_key_enc, new_enc_key_iv = encrypt_key(new_enc_key, new_pw, new_salt, kdf='argon2')

            conn.execute(
                """UPDATE users SET pw_hash=?, pw_salt=?, pw_hash_ver=?, enc_key_enc=?, enc_key_iv=?,
                   enc_key_kdf='argon2' WHERE id=?""",
                (new_hash, new_salt, PW_HASH_CURRENT, new_enc_key_enc, new_enc_key_iv, user_id)
            )
            conn.execute("PRAGMA secure_delete = ON")
            removed = conn.execute(
                "DELETE FROM connections WHERE user_id=? AND COALESCE(name_iv, '') != ''",
                (user_id,)
            ).rowcount
            conn.execute(
                """UPDATE connections SET pw_enc='', pw_iv='', cli_access_enabled=0,
                   cli_access_key=NULL, cli_access_key_iv=NULL, cli_access_key_hash=NULL
                   WHERE user_id=?""",
                (user_id,)
            )
            conn.execute("DELETE FROM cli_history WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM active_mounts WHERE user_id=?", (user_id,))
            conn.execute(
                """UPDATE app_settings SET sftp_browser_enc='', sftp_browser_iv='',
                   connection_filter_enc='', connection_filter_iv='' WHERE user_id=?""",
                (user_id,)
            )

        # The new password must work at once: a lockout from the guesses that
        # led to the reset would otherwise hold for up to 7 days.
        _forget_login_attempts(row["username"])

        logger.warning(f"Admin-Reset: Passwort für user_id={user_id} neu generiert, "
                       f"{removed} verschlüsselte Verbindung(en) gelöscht.")
        return new_pw

    @staticmethod
    def delete_user(user_id: str) -> bool:
        """Benutzer und alle zugehörigen Verbindungen löschen (CASCADE).
        Raises PermissionError wenn der Aufrufer kein Admin ist.
        """
        # SECURITY: verify caller has admin rights (defence-in-depth beyond UI layer)
        if not Session.is_admin():
            raise PermissionError("delete_user: Admin-Rechte erforderlich")
        with get_connection() as conn:
            row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        # A new account of the same name starts without the old one's lockout.
        if row is not None:
            _forget_login_attempts(row["username"])
        return True

    @staticmethod
    def list_users() -> List[dict]:
        """Alle Benutzer auflisten (nur für Admins).
        Raises PermissionError wenn der Aufrufer kein Admin ist.
        """
        # SECURITY: verify caller has admin rights (defence-in-depth beyond UI layer)
        if not Session.is_admin():
            raise PermissionError("list_users: Admin-Rechte erforderlich")
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT id, username, is_admin, created_at FROM users ORDER BY username"
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def get_user_by_username(username: str) -> Optional[dict]:
        """Sucht einen Benutzer anhand des Benutzernamens (für Windows Auto-Login).
        Gibt nur nicht-sensible Felder zurück (kein pw_hash, kein pw_salt, kein enc_key_enc).
        """
        with get_connection() as conn:
            row = conn.execute(
                "SELECT id, username, is_admin, enc_key_kdf, created_at FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),)
            ).fetchone()
        return dict(row) if row else None


# ------------------------------------------------------------------
# Verbindungsverwaltung (mit Verschlüsselung)
# ------------------------------------------------------------------

class UserConnectionManager:
    """
    Verwaltet Verbindungen für den aktuell eingeloggten Benutzer.
    SSH-Passwörter werden transparent ver-/entschlüsselt.
    """

    def __init__(self, user: AppUser):
        self._user = user

    def migrate_metadata_encryption(self) -> None:
        """
        CWE-312: Verschlüsselt host, ssh_user, name, remote_path beim ersten Login nach Update.
        Idempotent — überspringt Zeilen, bei denen host_iv bereits gesetzt ist.
        """
        try:
            with get_connection() as conn:
                rows = conn.execute(
                    """SELECT id, host, ssh_user, name, remote_path FROM connections
                       WHERE user_id = ?
                       AND (host_iv IS NULL OR host_iv = '')""",
                    (self._user.id,)
                ).fetchall()

            if not rows:
                return

            for row in rows:
                host_enc, host_iv = self._encrypt_pw(row["host"])
                user_enc, user_iv = self._encrypt_pw(row["ssh_user"])
                name_enc, name_iv = self._encrypt_pw(row["name"])
                path_enc, path_iv = self._encrypt_pw(row["remote_path"] or "/")
                with get_connection() as db:
                    db.execute(
                        """UPDATE connections SET
                           host='', host_enc=?, host_iv=?,
                           ssh_user='', ssh_user_enc=?, ssh_user_iv=?,
                           name='', name_enc=?, name_iv=?,
                           remote_path='', remote_path_enc=?, remote_path_iv=?
                           WHERE id=? AND user_id=?""",
                        (host_enc, host_iv, user_enc, user_iv,
                         name_enc, name_iv, path_enc, path_iv,
                         row["id"], self._user.id)
                    )

            logger.info(
                f"Metadaten-Verschlüsselung abgeschlossen für '{self._user.username}': "
                f"{len(rows)} Verbindung(en) verschlüsselt."
            )
        except Exception as e:
            logger.error(f"Metadaten-Verschlüsselung fehlgeschlagen: {e}")

    def migrate_cli_keys(self) -> None:
        """
        Migration: verschlüsselt alte Klartext-CLI-Keys und befüllt für alle
        eigenen Verbindungen den deterministischen Lookup-Hash
        (cli_access_key_hash — siehe _hash_cli_key/get_by_cli_key für den
        Grund: der verschlüsselte Wert selbst ist wegen zufälliger AES-GCM-IVs
        nicht per "=" vergleichbar). Idempotent — kann beliebig oft aufgerufen werden.
        """
        try:
            with get_connection() as conn:
                plaintext_rows = conn.execute(
                    """SELECT id, cli_access_key FROM connections
                       WHERE user_id = ?
                       AND cli_access_key IS NOT NULL
                       AND cli_access_key != ''
                       AND (cli_access_key_iv IS NULL OR cli_access_key_iv = '')""",
                    (self._user.id,)
                ).fetchall()

            for row in plaintext_rows:
                plaintext_key = row["cli_access_key"]
                if plaintext_key:
                    cli_key_enc, cli_key_iv = self._encrypt_pw(plaintext_key)
                    cli_key_hash = self._hash_cli_key(plaintext_key)
                    with get_connection() as db:
                        db.execute(
                            """UPDATE connections SET cli_access_key = ?, cli_access_key_iv = ?,
                               cli_access_key_hash = ? WHERE id = ? AND user_id = ?""",
                            (cli_key_enc, cli_key_iv, cli_key_hash, row["id"], self._user.id)
                        )

            if plaintext_rows:
                logger.info(
                    f"CLI-Key Migration (Klartext→verschlüsselt) abgeschlossen für "
                    f"Benutzer {self._user.username}: {len(plaintext_rows)} Keys."
                )

            # Zweiter Schritt: bereits verschlüsselte Keys, denen (z.B. vor
            # diesem Fix angelegt) noch der Lookup-Hash fehlt, nachträglich
            # entschlüsseln und hashen.
            with get_connection() as conn:
                unhashed_rows = conn.execute(
                    """SELECT id, cli_access_key, cli_access_key_iv FROM connections
                       WHERE user_id = ?
                       AND cli_access_key IS NOT NULL AND cli_access_key != ''
                       AND cli_access_key_iv IS NOT NULL AND cli_access_key_iv != ''
                       AND (cli_access_key_hash IS NULL OR cli_access_key_hash = '')""",
                    (self._user.id,)
                ).fetchall()

            backfilled = 0
            for row in unhashed_rows:
                try:
                    plaintext_key = decrypt(row["cli_access_key"], row["cli_access_key_iv"], self._user.enc_key)
                except Exception as e:
                    logger.error(f"CLI-Key Hash-Backfill: Entschlüsselung fehlgeschlagen für {row['id']}: {e}")
                    continue
                cli_key_hash = self._hash_cli_key(plaintext_key)
                with get_connection() as db:
                    db.execute(
                        "UPDATE connections SET cli_access_key_hash = ? WHERE id = ? AND user_id = ?",
                        (cli_key_hash, row["id"], self._user.id)
                    )
                backfilled += 1

            if backfilled:
                logger.info(
                    f"CLI-Key Hash-Backfill abgeschlossen für Benutzer "
                    f"{self._user.username}: {backfilled} Keys."
                )
        except Exception as e:
            logger.error(f"CLI-Key Migration fehlgeschlagen: {e}")

    def _encrypt_pw(self, password: str) -> tuple[str, str]:
        if not password:
            return "", ""
        return encrypt(password, self._user.enc_key)

    @staticmethod
    def _hash_cli_key(cli_key: str) -> Optional[str]:
        """Deterministic lookup index for a CLI access key.

        cli_access_key itself is AES-GCM ciphertext with a fresh random IV per
        encryption, so re-encrypting an incoming key can never equal a
        previously stored ciphertext even for the same plaintext — a plain
        `WHERE cli_access_key = ?` lookup can only ever miss. SHA-256 of the
        (128 hex char / 64-byte random) plaintext is safe to use as a direct
        lookup index: the key space is far too large to hash-brute-force.
        """
        if not cli_key:
            return None
        return hashlib.sha256(cli_key.encode("utf-8")).hexdigest()

    def _decrypt_pw(self, pw_enc: str, pw_iv: str) -> str:
        if not pw_enc or not pw_iv:
            return ""
        try:
            val = decrypt(pw_enc, pw_iv, self._user.enc_key)
            return val
        except Exception as e:
            logger.error(f"SSH-Passwort konnte nicht entschlüsselt werden: {e}")
            return ""

    def _dec_meta(self, row, enc_col: str, iv_col: str, plain_col: str) -> str:
        """Liest verschlüsselte Metadaten-Spalte; fällt auf Klartext zurück (pre-migration)."""
        try:
            iv = row[iv_col]
            if iv:
                return self._decrypt_pw(row[enc_col], iv)
        except (KeyError, IndexError):
            pass
        return row[plain_col] or ""

    def _row_to_conn(self, row) -> Connection:
        pw = self._decrypt_pw(row["pw_enc"] or "", row["pw_iv"] or "")

        # CWE-312: Bevorzuge verschlüsselte Metadaten-Spalten (post-migration)
        name = self._dec_meta(row, "name_enc", "name_iv", "name")
        host = self._dec_meta(row, "host_enc", "host_iv", "host")
        ssh_user = self._dec_meta(row, "ssh_user_enc", "ssh_user_iv", "ssh_user")
        remote_path = self._dec_meta(row, "remote_path_enc", "remote_path_iv", "remote_path")

        cli_key = ""
        try:
            cli_key_iv = row["cli_access_key_iv"]
            if cli_key_iv:
                try:
                    cli_key = decrypt(row["cli_access_key"], cli_key_iv, self._user.enc_key)
                except Exception as e:
                    logger.error(f"CLI-Key entschlüsselung fehlgeschlagen: {e}")
        except (KeyError, IndexError):
            pass

        # Neue Felder mit Fallback für alte Datenbanken
        try:
            groups = row["groups"] or ""
        except (KeyError, IndexError):
            groups = ""
        try:
            is_template = bool(row["is_template"])
        except (KeyError, IndexError):
            is_template = False
        try:
            template_id = row["template_id"] or None
        except (KeyError, IndexError):
            template_id = None

        # FTP-Felder: Datenbanken vor der FTP-Unterstützung kennen sie nicht
        try:
            protocol = row["protocol"] or "sftp"
        except (KeyError, IndexError):
            protocol = "sftp"
        try:
            ftp_implicit_tls = bool(row["ftp_implicit_tls"])
        except (KeyError, IndexError):
            ftp_implicit_tls = False
        try:
            ftp_passive = bool(row["ftp_passive"])
        except (KeyError, IndexError):
            ftp_passive = True
        try:
            ftp_verify_cert = bool(row["ftp_verify_cert"])
        except (KeyError, IndexError):
            ftp_verify_cert = True
        try:
            notes = self._decrypt_pw(row["notes_enc"] or "", row["notes_iv"] or "")
        except (KeyError, IndexError):
            notes = ""

        return Connection(
            id=row["id"],
            name=name,
            host=host,
            user=ssh_user,
            remote_path=remote_path,
            port=row["port"],
            auth_method=row["auth_method"],
            password=pw,
            key_path=row["key_path"] or "",
            putty_key_path=row["putty_key_path"] or "",
            drive_letter=row["drive_letter"],
            protocol=protocol,
            ftp_implicit_tls=ftp_implicit_tls,
            ftp_passive=ftp_passive,
            ftp_verify_cert=ftp_verify_cert,
            notes=notes,
            cli_access_enabled=bool(row["cli_access_enabled"]),
            cli_access_key=cli_key,
            groups=groups,
            is_template=is_template,
            template_id=template_id,
        )

    def get_all(self, include_templates: bool = False) -> List[Connection]:
        """Alle Verbindungen holen. Wenn include_templates=False, werden Templates ausgeschlossen."""
        with get_connection() as conn:
            if include_templates:
                rows = conn.execute(
                    """SELECT * FROM connections
                       WHERE user_id = ?
                       ORDER BY sort_order, name""",
                    (self._user.id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM connections
                       WHERE user_id = ? AND is_template = 0
                       ORDER BY sort_order, name""",
                    (self._user.id,)
                ).fetchall()
        return [self._row_to_conn(r) for r in rows]

    def get_connections(self) -> List[Connection]:
        """Nur normale Verbindungen (keine Templates)."""
        return self.get_all(include_templates=False)

    def get_templates(self) -> List[Connection]:
        """Nur Templates holen."""
        with get_connection() as conn:
            rows = conn.execute(
                """SELECT * FROM connections
                   WHERE user_id = ? AND is_template = 1
                   ORDER BY name""",
                (self._user.id,)
            ).fetchall()
        return [self._row_to_conn(r) for r in rows]

    def get_by_id(self, conn_id: str) -> Optional[Connection]:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE id = ? AND user_id = ?",
                (conn_id, self._user.id)
            ).fetchone()
        return self._row_to_conn(row) if row else None

    def get_by_cli_key(self, cli_key: str) -> Optional[Connection]:
        """Sucht eine der eigenen, aktivierten Verbindungen anhand des CLI-Keys.

        Lookup über cli_access_key_hash (siehe _hash_cli_key) statt über den
        AES-verschlüsselten cli_access_key selbst — der ändert sich bei jeder
        Verschlüsselung durch die zufällige IV und wäre nie vergleichbar.
        Scoped auf self._user.id: andere Nutzer könnten ohnehin nicht
        entschlüsselt werden (jeder hat seinen eigenen enc_key), ein Treffer
        außerhalb des eigenen Kontos wäre nur eine kaputte Antwort.
        """
        key_hash = self._hash_cli_key(cli_key)
        if not key_hash:
            return None
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE cli_access_key_hash = ? "
                "AND cli_access_enabled = 1 AND user_id = ?",
                (key_hash, self._user.id)
            ).fetchone()
        return self._row_to_conn(row) if row else None

    def add(self, c: Connection) -> Connection:
        if not c.id:
            c.id = str(uuid.uuid4())
        pw_enc, pw_iv = self._encrypt_pw(c.password)
        cli_key_enc, cli_key_iv = (self._encrypt_pw(c.cli_access_key)
                                   if c.cli_access_key else (None, None))
        cli_key_hash = self._hash_cli_key(c.cli_access_key)
        # CWE-312: Metadaten verschlüsseln; Klartext-Spalten bleiben leer
        name_enc, name_iv = self._encrypt_pw(c.name)
        host_enc, host_iv = self._encrypt_pw(c.host)
        user_enc, user_iv = self._encrypt_pw(c.user)
        path_enc, path_iv = self._encrypt_pw(c.remote_path or "/")
        notes_enc, notes_iv = self._encrypt_pw(c.notes or "")
        with get_connection() as conn:
            max_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) FROM connections WHERE user_id = ?",
                (self._user.id,)
            ).fetchone()[0]
            c.sort_order = max_order + 1
            conn.execute(
                """INSERT INTO connections
                   (id, user_id, name, host, ssh_user, remote_path, port,
                    auth_method, pw_enc, pw_iv, key_path, putty_key_path, drive_letter,
                    protocol, ftp_implicit_tls, ftp_passive, ftp_verify_cert,
                    sort_order, cli_access_enabled, cli_access_key, cli_access_key_iv, cli_access_key_hash,
                    name_enc, name_iv, host_enc, host_iv,
                    ssh_user_enc, ssh_user_iv, remote_path_enc, remote_path_iv,
                    groups, is_template, template_id, notes_enc, notes_iv)
                   VALUES (?, ?, '', '', '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    c.id, self._user.id, c.port, c.auth_method,
                    pw_enc, pw_iv, c.key_path, c.putty_key_path, c.drive_letter,
                    c.protocol, int(c.ftp_implicit_tls), int(c.ftp_passive),
                    int(c.ftp_verify_cert),
                    c.sort_order, int(c.cli_access_enabled), cli_key_enc, cli_key_iv, cli_key_hash,
                    name_enc, name_iv, host_enc, host_iv,
                    user_enc, user_iv, path_enc, path_iv,
                    c.groups, int(c.is_template), c.template_id, notes_enc, notes_iv,
                )
            )
        return c

    def update(self, c: Connection) -> bool:
        pw_enc, pw_iv = self._encrypt_pw(c.password)
        cli_key_enc, cli_key_iv = (self._encrypt_pw(c.cli_access_key)
                                   if c.cli_access_key else (None, None))
        cli_key_hash = self._hash_cli_key(c.cli_access_key)
        # CWE-312: Metadaten verschlüsseln; Klartext-Spalten leeren
        name_enc, name_iv = self._encrypt_pw(c.name)
        host_enc, host_iv = self._encrypt_pw(c.host)
        user_enc, user_iv = self._encrypt_pw(c.user)
        path_enc, path_iv = self._encrypt_pw(c.remote_path or "/")
        notes_enc, notes_iv = self._encrypt_pw(c.notes or "")
        with get_connection() as conn:
            result = conn.execute(
                """UPDATE connections SET
                   name='', host='', ssh_user='', remote_path='', port=?,
                   auth_method=?, pw_enc=?, pw_iv=?, key_path=?, putty_key_path=?, drive_letter=?,
                   protocol=?, ftp_implicit_tls=?, ftp_passive=?, ftp_verify_cert=?,
                   cli_access_enabled=?, cli_access_key=?, cli_access_key_iv=?, cli_access_key_hash=?,
                   name_enc=?, name_iv=?, host_enc=?, host_iv=?,
                   ssh_user_enc=?, ssh_user_iv=?, remote_path_enc=?, remote_path_iv=?,
                   groups=?, is_template=?, template_id=?, notes_enc=?, notes_iv=?
                   WHERE id=? AND user_id=?""",
                (c.port, c.auth_method, pw_enc, pw_iv,
                 c.key_path, c.putty_key_path, c.drive_letter,
                 c.protocol, int(c.ftp_implicit_tls), int(c.ftp_passive),
                 int(c.ftp_verify_cert),
                 int(c.cli_access_enabled), cli_key_enc, cli_key_iv, cli_key_hash,
                 name_enc, name_iv, host_enc, host_iv,
                 user_enc, user_iv, path_enc, path_iv,
                 c.groups, int(c.is_template), c.template_id, notes_enc, notes_iv,
                 c.id, self._user.id)
            )
        return result.rowcount > 0

    def set_order(self, conn_ids: list[str]) -> None:
        """Store the order of the list: conn_ids from top to bottom."""
        with get_connection() as conn:
            conn.executemany(
                "UPDATE connections SET sort_order=? WHERE id=? AND user_id=?",
                [(i + 1, cid, self._user.id) for i, cid in enumerate(conn_ids)],
            )

    def delete(self, conn_id: str) -> bool:
        with get_connection() as conn:
            result = conn.execute(
                "DELETE FROM connections WHERE id=? AND user_id=?",
                (conn_id, self._user.id)
            )
        return result.rowcount > 0

    # ------------------------------------------------------------------
    # CLI-Verlauf
    # ------------------------------------------------------------------

    # Maximal gespeicherte Einträge pro Host — begrenzt DB-Wachstum bei
    # dauerhaft genutztem CLI-Zugriff.
    _CLI_HISTORY_MAX_ROWS = 500

    def add_cli_history(
        self, conn_id: str, kind: str,
        command: Optional[str], output: str, exit_code: Optional[int],
        started_at: str, ended_at: Optional[str], truncated: bool = False,
    ) -> None:
        """Speichert einen CLI-Verlaufseintrag (Befehl+Ausgabe verschlüsselt).

        Best effort: wird vom IPC-Listener aufgerufen, nachdem der CLI-Prozess
        bereits getrennt hat — ein Fehler hier darf die aufrufende SSH-Session
        nie beeinflusst haben (das ist zu dem Zeitpunkt bereits vorbei), daher
        werden Fehler geloggt statt propagiert.
        """
        try:
            command_enc, command_iv = (self._encrypt_pw(command) if command else (None, None))
            output_enc, output_iv = self._encrypt_pw(output or "")
            with get_connection() as conn:
                conn.execute(
                    """INSERT INTO cli_history
                       (id, user_id, conn_id, kind, command_enc, command_iv,
                        output_enc, output_iv, exit_code, truncated, started_at, ended_at)
                       VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (self._user.id, conn_id, kind, command_enc, command_iv,
                     output_enc, output_iv, exit_code, int(truncated), started_at, ended_at)
                )
                # Pruning nach Einfüge-Reihenfolge (id), nicht nach started_at:
                # eine lang laufende interaktive Session kann später eingefügt
                # werden als mehrere kurze --exec-Aufrufe, die währenddessen
                # liefen — started_at-Sortierung könnte sie fälschlich zuerst
                # verwerfen.
                conn.execute(
                    """DELETE FROM cli_history
                       WHERE conn_id = ? AND user_id = ?
                       AND id NOT IN (
                           SELECT id FROM cli_history
                           WHERE conn_id = ? AND user_id = ?
                           ORDER BY id DESC LIMIT ?
                       )""",
                    (conn_id, self._user.id, conn_id, self._user.id, self._CLI_HISTORY_MAX_ROWS)
                )
        except Exception as e:
            logger.error(f"CLI-Verlauf konnte nicht gespeichert werden: {e}")

    def get_cli_history(self, conn_id: str) -> List[CliHistoryEntry]:
        """CLI-Verlauf für einen Host, neueste zuerst."""
        with get_connection() as conn:
            rows = conn.execute(
                """SELECT * FROM cli_history WHERE conn_id = ? AND user_id = ?
                   ORDER BY started_at DESC, id DESC""",
                (conn_id, self._user.id)
            ).fetchall()

        entries = []
        for row in rows:
            command = (self._decrypt_pw(row["command_enc"], row["command_iv"])
                       if row["command_enc"] else None)
            output = self._decrypt_pw(row["output_enc"] or "", row["output_iv"] or "")
            entries.append(CliHistoryEntry(
                id=row["id"],
                conn_id=row["conn_id"],
                kind=row["kind"],
                command=command,
                output=output,
                exit_code=row["exit_code"],
                truncated=bool(row["truncated"]),
                started_at=row["started_at"],
                ended_at=row["ended_at"],
            ))
        return entries

    def clear_cli_history(self, conn_id: str) -> None:
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM cli_history WHERE conn_id = ? AND user_id = ?",
                (conn_id, self._user.id)
            )

    # ------------------------------------------------------------------
    # Einstellungen
    # ------------------------------------------------------------------

    def get_settings(self) -> AppSettings:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM app_settings WHERE user_id = ?",
                (self._user.id,)
            ).fetchone()
        if not row:
            return AppSettings()
        auto_reconnect = bool(row["auto_reconnect"]) if "auto_reconnect" in row.keys() else True
        return AppSettings(
            start_with_windows=bool(row["start_with_windows"]),
            minimize_to_tray=bool(row["minimize_to_tray"]),
            check_interval_seconds=row["check_interval_seconds"],
            debug_mode=bool(row["debug_mode"]),
            require_admin=bool(row["require_admin"]),
            terminal_client=(row["terminal_client"] if "terminal_client" in row.keys() and row["terminal_client"] else "ssh"),
            use_putty=(row["terminal_client"] == "putty") if "terminal_client" in row.keys() and row["terminal_client"] else bool(row["use_putty"]),
            putty_path=row["putty_path"] or "",
            auto_login=bool(row["auto_login"]) if "auto_login" in row.keys() else False,
            auto_reconnect=auto_reconnect,
            auto_reconnect_mounts=auto_reconnect,
            auto_remount_on_lost=bool(row["auto_remount_on_lost"]) if "auto_remount_on_lost" in row.keys() else True,
            language=(row["language"] if "language" in row.keys() and row["language"] else "en"),
            theme=(row["theme"] if "theme" in row.keys() and row["theme"] else "dark"),
            security_level=row["security_level"] if "security_level" in row.keys() else 0,
            allow_passwordless_key_auth=bool(row["allow_passwordless_key_auth"]) if "allow_passwordless_key_auth" in row.keys() else False,
            allow_insecure_password_auth=bool(row["allow_insecure_password_auth"]) if "allow_insecure_password_auth" in row.keys() else False,
            telemetry_enabled=bool(row["telemetry_enabled"]) if "telemetry_enabled" in row.keys() else False,
            telemetry_prompt_shown=bool(row["telemetry_prompt_shown"]) if "telemetry_prompt_shown" in row.keys() else False,
            sshfs_disable_cache=bool(row["sshfs_disable_cache"]) if "sshfs_disable_cache" in row.keys() else False,
            sshfs_ignore_config=bool(row["sshfs_ignore_config"]) if "sshfs_ignore_config" in row.keys() else False,
            accent_color=(row["accent_color"] or "") if "accent_color" in row.keys() else "",
            accent_text_color=(row["accent_text_color"] or "") if "accent_text_color" in row.keys() else "",
            allow_shared_drive_letters=bool(row["allow_shared_drive_letters"]) if "allow_shared_drive_letters" in row.keys() else False,
            auto_pick_free_drive_letter=bool(row["auto_pick_free_drive_letter"]) if "auto_pick_free_drive_letter" in row.keys() else False,
            background_network=bool(row["background_network"]) if "background_network" in row.keys() else True,
            terminal_display=_terminal_display(row["terminal_display"] if "terminal_display" in row.keys() else ""),
            terminal_font_size=clamp_font_size(row["terminal_font_size"] if "terminal_font_size" in row.keys() else None),
        )

    def save_settings(self, s: AppSettings) -> None:
        try:
            from src.config import save_startup_flags
            save_startup_flags(s)
        except Exception as e:
            logger.warning(f"config.json konnte nicht geschrieben werden: {e}")
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO app_settings
                   (user_id, start_with_windows, minimize_to_tray,
                    check_interval_seconds, debug_mode, require_admin,
                    use_putty, putty_path, terminal_client, auto_login, auto_reconnect, language, theme,
                    security_level, allow_passwordless_key_auth, allow_insecure_password_auth,
                    auto_remount_on_lost, telemetry_enabled, telemetry_prompt_shown,
                    sshfs_disable_cache, sshfs_ignore_config, accent_color, accent_text_color,
                    allow_shared_drive_letters, auto_pick_free_drive_letter,
                    background_network, terminal_display, terminal_font_size, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))
                   ON CONFLICT(user_id) DO UPDATE SET
                     start_with_windows=excluded.start_with_windows,
                     minimize_to_tray=excluded.minimize_to_tray,
                     check_interval_seconds=excluded.check_interval_seconds,
                     debug_mode=excluded.debug_mode,
                     require_admin=excluded.require_admin,
                     use_putty=excluded.use_putty,
                     putty_path=excluded.putty_path,
                     terminal_client=excluded.terminal_client,
                     auto_login=excluded.auto_login,
                     auto_reconnect=excluded.auto_reconnect,
                     language=excluded.language,
                     theme=excluded.theme,
                     security_level=excluded.security_level,
                     allow_passwordless_key_auth=excluded.allow_passwordless_key_auth,
                     allow_insecure_password_auth=excluded.allow_insecure_password_auth,
                     auto_remount_on_lost=excluded.auto_remount_on_lost,
                     telemetry_enabled=excluded.telemetry_enabled,
                     telemetry_prompt_shown=excluded.telemetry_prompt_shown,
                     sshfs_disable_cache=excluded.sshfs_disable_cache,
                     sshfs_ignore_config=excluded.sshfs_ignore_config,
                     accent_color=excluded.accent_color,
                     accent_text_color=excluded.accent_text_color,
                     allow_shared_drive_letters=excluded.allow_shared_drive_letters,
                     auto_pick_free_drive_letter=excluded.auto_pick_free_drive_letter,
                     background_network=excluded.background_network,
                     terminal_display=excluded.terminal_display,
                     terminal_font_size=excluded.terminal_font_size,
                     updated_at=excluded.updated_at""",
                (self._user.id,
                 int(s.start_with_windows), int(s.minimize_to_tray),
                 s.check_interval_seconds, int(s.debug_mode),
                 int(s.require_admin), int(s.use_putty), s.putty_path,
                 getattr(s, "terminal_client", "ssh") or "ssh",
                 int(s.auto_login), int(bool(getattr(s, "auto_reconnect", False) or getattr(s, "auto_reconnect_mounts", False))), s.language, s.theme,
                 int(s.security_level),
                 int(s.allow_passwordless_key_auth), int(s.allow_insecure_password_auth),
                 int(bool(getattr(s, "auto_remount_on_lost", True))),
                 int(bool(getattr(s, "telemetry_enabled", False))),
                 int(bool(getattr(s, "telemetry_prompt_shown", False))),
                 int(bool(getattr(s, "sshfs_disable_cache", False))),
                 int(bool(getattr(s, "sshfs_ignore_config", False))),
                 getattr(s, "accent_color", "") or "",
                 getattr(s, "accent_text_color", "") or "",
                 int(bool(getattr(s, "allow_shared_drive_letters", False))),
                 int(bool(getattr(s, "auto_pick_free_drive_letter", False))),
                 int(bool(getattr(s, "background_network", True))),
                 _terminal_display(getattr(s, "terminal_display", "panel")),
                 clamp_font_size(getattr(s, "terminal_font_size", 13)))
            )

    # Backwards-compatible alias used by main.py
    def update_settings(self, s: AppSettings) -> None:
        self.save_settings(s)

    # File browser settings live in their own columns so that saving the
    # regular settings form can never overwrite them (and vice versa).
    def get_sftp_browser_settings(self) -> dict:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT sftp_browser_enc, sftp_browser_iv FROM app_settings WHERE user_id = ?",
                (self._user.id,),
            ).fetchone()
        if not row or not row["sftp_browser_iv"]:
            return {}
        text = self._decrypt_pw(row["sftp_browser_enc"] or "", row["sftp_browser_iv"])
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            logger.warning("File browser settings unreadable, using defaults")
            return {}
        return data if isinstance(data, dict) else {}

    # The connection list's text filter stays until the user changes it,
    # across restarts too. It may name hosts, so it is encrypted like them,
    # and it has columns of its own, which saving the settings never touches.
    def get_connection_filter(self) -> str:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT connection_filter_enc, connection_filter_iv FROM app_settings WHERE user_id = ?",
                (self._user.id,),
            ).fetchone()
        if not row:
            return ""
        return self._decrypt_pw(row["connection_filter_enc"] or "", row["connection_filter_iv"] or "")

    def save_connection_filter(self, text: str) -> None:
        enc, iv = self._encrypt_pw(text)
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO app_settings (user_id, connection_filter_enc, connection_filter_iv)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     connection_filter_enc=excluded.connection_filter_enc,
                     connection_filter_iv=excluded.connection_filter_iv""",
                (self._user.id, enc, iv),
            )

    def get_snippets(self) -> list[dict]:
        """The terminal's command snippets (see src/snippets.py)."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT snippets_enc, snippets_iv FROM app_settings WHERE user_id = ?",
                (self._user.id,),
            ).fetchone()
        if not row or not row["snippets_iv"]:
            return []
        try:
            data = json.loads(self._decrypt_pw(row["snippets_enc"] or "", row["snippets_iv"]))
        except ValueError:
            return []
        return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else []

    def save_snippets(self, snippets: list[dict]) -> None:
        enc, iv = self._encrypt_pw(json.dumps(snippets, separators=(",", ":")))
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO app_settings (user_id, snippets_enc, snippets_iv)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     snippets_enc=excluded.snippets_enc,
                     snippets_iv=excluded.snippets_iv""",
                (self._user.id, enc, iv),
            )

    def save_sftp_browser_settings(self, data: dict) -> None:
        enc, iv = self._encrypt_pw(json.dumps(data, separators=(",", ":")))
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO app_settings (user_id, sftp_browser_enc, sftp_browser_iv)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     sftp_browser_enc=excluded.sftp_browser_enc,
                     sftp_browser_iv=excluded.sftp_browser_iv""",
                (self._user.id, enc, iv),
            )

    # ------------------------------------------------------------------
    # Active Mounts Tracking (für Auto-Reconnect)
    # ------------------------------------------------------------------

    def add_active_mount(self, conn_id: str, drive_letter: str = "") -> None:
        """Markiert eine Verbindung als aktiv gemountet – auf *drive_letter*,
        dem tatsächlich genutzten Buchstaben (kann vom eingestellten abweichen)."""
        with get_connection() as conn:
            conn.execute(
                """INSERT INTO active_mounts (user_id, conn_id, drive_letter)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id, conn_id) DO UPDATE SET
                   drive_letter = excluded.drive_letter,
                   mounted_at = datetime('now')""",
                (self._user.id, conn_id, drive_letter or "")
            )

    def remove_active_mount(self, conn_id: str) -> None:
        """Entfernt eine Verbindung aus den aktiven Mounts."""
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM active_mounts WHERE user_id = ? AND conn_id = ?",
                (self._user.id, conn_id)
            )

    def get_active_mounts(self) -> Dict[str, str]:
        """Aktive Mounts: {conn_id: tatsächlich genutzter Buchstabe} ('' bei
        Einträgen aus Versionen, die den Buchstaben noch nicht speicherten)."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT conn_id, drive_letter FROM active_mounts WHERE user_id = ?",
                (self._user.id,)
            ).fetchall()
        return {r["conn_id"]: (r["drive_letter"] or "") for r in rows}

    def clear_all_active_mounts(self) -> None:
        """Löscht alle aktiven Mounts (beim Logout)."""
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM active_mounts WHERE user_id = ?",
                (self._user.id,)
            )


def _terminal_display(value) -> str:
    """"window" or "panel" (the default, also for anything unknown)."""
    return "window" if value == "window" else "panel"


def clamp_font_size(value) -> int:
    """The terminal font size within 8..32; 13 when it cannot be read."""
    try:
        return max(8, min(32, int(value)))
    except (TypeError, ValueError):
        return 13
