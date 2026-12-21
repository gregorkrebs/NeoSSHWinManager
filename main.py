"""
main.py - Entry point for NEO SSH-Win Manager.
"""

import sys
import os
import threading
import traceback
from pathlib import Path

# ── 0. SSH askpass helper (MUST BE FIRST, before anything else) ───────────
# OpenSSH SSH_ASKPASS helper for non-interactive password input.
# Reads SSH_ASKPASS_TOKEN env var and fetches password via Secure IPC.
# Used by system_info_panel.py for password-based SSH connections.
if len(sys.argv) > 1 and sys.argv[1] == "--pass-helper":
    # Hardened SSH_ASKPASS helper: Fetch password from main instance via Secure IPC.
    token = os.environ.get("SSH_ASKPASS_TOKEN", "")
    if not token:
        sys.exit(1)
    
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from src.ipc_security import IpcError, request
    try:
        # The token goes only to a pipe served by this account
        # (src/ipc_security.py), never to a process of another user.
        resp = request({"action": "get_askpass", "token": token}, timeout_ms=5000)
    except IpcError:
        sys.exit(1)
    if resp.get("success"):
        # The SSH_ASKPASS protocol: OpenSSH reads the password from this
        # program's standard output, a pipe that ssh.exe opened for it.
        # Nothing is logged, written to a file or shown. (CodeQL counts any
        # print of a password as logging: code scanning alert #2.)
        print(resp.get("password", ""), end="")
    sys.exit(0)

# ── 0.2 Elevated Rechte-Reparatur-Helfer (via UAC-Relaunch, siehe
# src/permission_repair.py) ─────────────────────────────────────────────────
# Headless: repairs owner and permissions only, then exits — no GUI, no
# single-instance check, no second tray entry.
# Usage: --repair-permissions "<path>[;<path>...]" ["<target-sid>"]
# The target SID names the user the folder should belong to. It is required
# because the UAC prompt can be answered with the credentials of a *different*
# administrator — without it, the repair would hand the data folder to that
# administrator instead of the actual user.
if len(sys.argv) > 2 and sys.argv[1] == "--repair-permissions":
    sys.path.insert(0, os.path.dirname(__file__))
    from src.permission_repair import repair_owner
    _paths = [Path(p) for p in sys.argv[2].split(";") if p]
    _target_sid = sys.argv[3] if len(sys.argv) > 3 else None
    sys.exit(0 if repair_owner(_paths, _target_sid) else 1)

# ── 0.5 CLI-Modus ist nicht Sache der GUI-EXE ───────────────────────────────
# Eine --windowed EXE hat keine nutzbare stdin/stdout im Parent-Terminal.
# Für CLI-Zugriff existiert NeoSSHWinManager-cli.exe (console-subsystem).
if any(arg in sys.argv for arg in ("--connect-cli", "-connectssh")):
    import ctypes
    sys.path.insert(0, os.path.dirname(__file__))
    from src.config import read_install_prefs
    from src.i18n import set_language, tr as _tr
    # No user is signed in yet: use the language chosen in the installer.
    set_language(read_install_prefs().get("language", "en"))
    ctypes.windll.user32.MessageBoxW(
        None,
        _tr("cli.wrong_entry.body"),
        _tr("cli.wrong_entry.title"),
        0x30,  # MB_ICONWARNING
    )
    sys.exit(2)

# ── 1. Single-instance check (before QApplication and all others) ─────────────
from src.single_instance import ensure_single_instance
ensure_single_instance()

# ── 2. Now import everything else ────────────────────────────────
import ctypes
import json

# Ensure src/ is importable from project root
sys.path.insert(0, os.path.dirname(__file__))

def _is_admin() -> bool:
    """Check if the process is running with administrator rights."""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def _request_elevation() -> bool:
    """
    Restart the app with admin rights (UAC dialog).
    Returns True if the app was restarted (caller should exit).
    """
    if _is_admin():
        return False
    if "--no-elevate" in sys.argv:
        return False
    
    try:
        from src.config import get_config_path, AppSettings
        config_file = get_config_path()
        if config_file.exists():
            with open(config_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                settings = AppSettings.from_dict(data.get('settings', {}))
                if not settings.require_admin:
                    return False
    except Exception:
        pass
    
    try:
        params = " ".join(f'"{a}"' if " " in a else a for a in sys.argv[1:] if a != "--no-elevate")
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params, None, 1  # SW_SHOWNORMAL
        )
        if ret > 32:
            return True
    except Exception:
        pass
    return False


from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QIcon

from src.ui.theme import STYLESHEET, get_stylesheet
from src.database import init_db
from src.i18n import tr
from src.channel import display_name


def _write_crash_report(text: str) -> None:
    """
    Append to %APPDATA%\\SSHWinManager\\crash_report.txt. Only the owner may
    read it: a stack trace can hold host and user names.
    """
    try:
        folder = Path(os.environ.get("APPDATA", str(Path.home()))) / "SSHWinManager"
        folder.mkdir(parents=True, exist_ok=True)
        report_path = folder / "crash_report.txt"
        with open(report_path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 80 + "\n")
            f.write(text)
        from src.database import _set_secure_permissions
        _set_secure_permissions(report_path)
    except Exception:
        pass


def _install_global_exception_handlers():
    """
    Install process-wide exception handlers for UI and worker threads.
    Goal: log/notify on unexpected errors and avoid silent hard-crashes.
    """
    _in_handler = {"active": False}

    def _handle(exc_type, exc_value, exc_tb):
        # Keep standard behavior for Ctrl+C.
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return

        if _in_handler["active"]:
            # Avoid recursive exception handling loops.
            return
        _in_handler["active"] = True

        try:
            err_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))

            # Persist for diagnostics.
            _write_crash_report(err_text)

            # App logger (if already initialized).
            try:
                from src.app_logger import logger as _logger
                _logger.error("UNHANDLED EXCEPTION\n%s", err_text)
            except Exception:
                pass

            # User-visible error without aborting process.
            try:
                from PyQt6.QtWidgets import QMessageBox, QPushButton
                from src.ui.icons import icon as svg_icon
                box = QMessageBox(None)
                box.setIcon(QMessageBox.Icon.Critical)
                box.setWindowTitle(tr("app.unexpected_error.title"))
                box.setText(tr("app.unexpected_error.body"))
                copy_btn = box.addButton(tr("app.unexpected_error.copy"), QMessageBox.ButtonRole.ActionRole)
                copy_btn.setIcon(svg_icon("copy", "#ffffff", 14))
                copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(err_text))
                box.addButton(QMessageBox.StandardButton.Ok)
                box.exec()
            except Exception:
                # Last-resort stderr output.
                try:
                    print(err_text, file=sys.stderr)
                except Exception:
                    pass
        finally:
            _in_handler["active"] = False

    def _threading_hook(args: threading.ExceptHookArgs):
        _handle(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _handle
    threading.excepthook = _threading_hook


def main():
    # Admin elevation only if permanently enabled in settings
    if os.name == "nt":
        try:
            from src.config import get_config_path, AppSettings
            config_file = get_config_path()
            if config_file.exists():
                with open(config_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    settings = AppSettings.from_dict(data.get('settings', {}))
                    if settings.require_admin and _request_elevation():
                        sys.exit(0)
        except Exception:
            pass

    # Enable HiDPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    try:
        with open(os.path.join(os.path.dirname(__file__), "src", "version.txt"), "r", encoding="utf-8") as f:
            APP_VERSION = f.read().strip()
    except Exception:
        APP_VERSION = "?"

    # ── Pending update ────────────────────────────────────────────────────
    # If an update installer was downloaded and armed, hand over to it before
    # anything else touches the database or the UI: a helper script waits for
    # this process to exit, runs the installer and starts the app again — also
    # when the installer is cancelled.
    try:
        from src.updater import maybe_install_pending_update
        if maybe_install_pending_update(APP_VERSION):
            sys.exit(0)
    except Exception:
        pass  # never block startup because of the updater

    # Windows taskbar icon fix (AppUserModelID)
    try:
        myappid = f'neo.sshwinmanager.{APP_VERSION}'
        if os.name == 'nt':
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        pass

    # QtWebEngineWidgets MUST be imported before QApplication is created.
    try:
        from PyQt6.QtWebEngineWidgets import QWebEngineView as _QWebEngineView  # noqa: F401
        from PyQt6.QtWebEngineCore import QWebEnginePage as _QWebEnginePage    # noqa: F401
        from PyQt6.QtWebChannel import QWebChannel as _QWebChannel              # noqa: F401
    except ImportError:
        pass  # xterm terminal feature unavailable; app still runs without it

    app = QApplication(sys.argv)
    app_name = display_name()
    app.setApplicationName(app_name)
    app.setApplicationDisplayName(app_name)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("NeoSSHWinManager")

    _install_global_exception_handlers()

    # Kanji in their Japanese form while the UI speaks Japanese (see script_fonts).
    from src.i18n import on_language_change
    from src.ui.script_fonts import apply_for_language
    on_language_change(apply_for_language)

    def get_resource_path(relative_path):
        if hasattr(sys, '_MEIPASS'):
            return os.path.join(sys._MEIPASS, relative_path)
        return os.path.join(os.path.dirname(__file__), relative_path)

    for icon_file in ("app_icon.ico", "app_icon.png"):
        icon_path = get_resource_path(os.path.join("assets", icon_file))
        if os.path.exists(icon_path):
            app.setWindowIcon(QIcon(icon_path))
            break

    # Init logger AFTER QApplication (QObject requires QApplication to exist)
    from src.app_logger import init_logger, logger
    init_logger()
    logger.info("Application started (Standard Mode)")

    # Default font – set BEFORE stylesheet so Qt can correctly convert px→pt
    font = QFont("Segoe UI", 10)
    app.setFont(font)

    # Apply global stylesheet
    from src.ui.theme import THEME_COLORS
    app.setStyleSheet(get_stylesheet("dark"))

    # Setze Palette für native Popups
    from PyQt6.QtGui import QPalette, QColor
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(THEME_COLORS["dark"]["surface"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(THEME_COLORS["dark"]["text"]))
    app.setPalette(palette)

    # ── 3. Database Initialization ────────────────────────────────
    # Repair check first: makes the data folder usable again if an older
    # version locked us out of it or an install/update left it owned by
    # another account (see src/permission_repair.py), before init_db() runs.
    from src.database import data_dir
    from src.permission_repair import is_accessible, run_startup_check
    _data_dir = data_dir()
    run_startup_check(_data_dir)

    # If the folder is still unusable, say so in plain words instead of dying
    # in init_db() with "unable to open database file" and a stack trace the
    # user cannot act on (GitHub issue #22).
    if not is_accessible(_data_dir):
        from src.ui.dialogs.styled_message_box import StyledMessageBox
        StyledMessageBox.critical(
            None,
            tr("permrepair.blocked.title"),
            tr("permrepair.blocked.body", folder=str(_data_dir)),
        )
        sys.exit(1)

    init_db()

    # ── 3.5 Windows Auto-Login (wenn aktiviert) ────────────────────
    windows_user = os.environ.get("USERNAME", "").strip()
    if windows_user:
        from src.auth_manager import AuthManager, Session
        user_data = AuthManager.get_user_by_username(windows_user)
        if user_data:
            # Prüfe ob Auto-Login aktiviert ist für diesen Benutzer
            from src.database import get_connection
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT auto_login FROM app_settings WHERE user_id = ?",
                    (user_data["id"],)
                ).fetchone()
                auto_login_enabled = row and bool(row["auto_login"])
            
            if auto_login_enabled:
                logger.info(f"Windows Auto-Login: Benutzer '{windows_user}' gefunden.")
                # Für Auto-Login ohne Passwort können wir den Encryption Key nicht laden
                # Wir zeigen trotzdem den Login-Dialog, aber mit vorausgefülltem Benutzernamen
                # Der Benutzer muss nur das Passwort eingeben
            else:
                logger.debug(f"Auto-Login deaktiviert für '{windows_user}'")

    # ── 3.8 Language choice after an installation or update ─────
    # Once per version the user picks the language actively, with nothing
    # preselected (src/language_choice.py): in-app updates run the setup
    # silently and the portable version has none, so the app asks itself.
    chosen_language = None
    try:
        from src.language_choice import needs_choice, record_choice
        if needs_choice(APP_VERSION):
            from PyQt6.QtCore import QLocale
            from src.i18n import set_language
            from src.ui.dialogs.language_choice_dialog import LanguageChoiceDialog
            # Until something is picked, the dialog speaks the Windows language.
            ui_langs = QLocale.system().uiLanguages()
            set_language(ui_langs[0] if ui_langs else "en")
            choice_dlg = LanguageChoiceDialog()
            if choice_dlg.exec() != LanguageChoiceDialog.DialogCode.Accepted:
                sys.exit(0)
            chosen_language = record_choice(APP_VERSION, choice_dlg.selected_language())
    except SystemExit:
        raise
    except Exception as e:
        logger.warning(f"Language choice skipped: {e}")

    # ── 4. Login / Registration ──────────────────────────────────
    # AuthManager loads the persisted login attempts on import, so it is
    # imported only now, after the permission repair and init_db().
    from src.auth_manager import AuthManager, Session
    from src.ui.dialogs.login_dialog import LoginDialog

    # Single-user mode keeps the app password in Windows Credential Manager
    # and therefore needs no interactive login. It is also how the app starts
    # the very first time, so nobody has to create an account up front.
    def apply_login_look() -> str:
        # The login screen looks like the app did for whoever signed in last:
        # same theme, accent colour and language.
        look = AuthManager.login_screen_appearance()
        from src.i18n import set_language, is_rtl
        from src.ui.theme import set_current_accent
        set_language(chosen_language or look["language"])
        app.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight
        )
        set_current_accent(look["accent"], look["accent_text"])
        from src.ui.node_network import set_background_enabled
        set_background_enabled(look["background_network"])
        app.setStyleSheet(get_stylesheet(look["theme"]))
        return look["theme"]

    single_user = AuthManager.sign_in_automatically()
    # Single-user mode without its password in Credential Manager: the login
    # dialog cannot help (nobody knows that password), say what happened.
    while single_user is None and AuthManager.single_user_sign_in_failed():
        from src.ui.dialogs.single_user_recovery_dialog import (
            START_OVER, SingleUserRecoveryDialog,
        )
        apply_login_look()
        choice = SingleUserRecoveryDialog.ask(str(_data_dir))
        if choice is None:
            sys.exit(0)
        if choice == START_OVER:
            try:
                AuthManager.start_over()
            except OSError as e:
                from src.ui.dialogs.styled_message_box import StyledMessageBox
                StyledMessageBox.critical(None, tr("single.lost.title"), str(e))
                continue
        single_user = AuthManager.sign_in_automatically()

    if single_user:
        Session.login(single_user)
    else:
        login_dlg = LoginDialog(theme=apply_login_look())
        if login_dlg.exec() != LoginDialog.DialogCode.Accepted:
            sys.exit(0)

    if not Session.is_logged_in():
        sys.exit(0)
    AuthManager.record_login(Session.current().id)

    # Apply user's preferred language
    user_settings = None
    try:
        from src.auth_manager import UserConnectionManager
        from src.i18n import set_language, is_rtl
        ucm = UserConnectionManager(Session.current())
        user_settings = ucm.get_settings()
        # A language picked after an installation or update applies to
        # whoever signs in first afterwards.
        from src.language_choice import take_pending_language
        pending_language = take_pending_language()
        if pending_language and pending_language != user_settings.language:
            user_settings.language = pending_language
            ucm.update_settings(user_settings)
        set_language(user_settings.language)
        # Mirror the whole UI for right-to-left languages (Arabic).
        app.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight
        )
        from src.ui.theme import set_current_accent
        set_current_accent(getattr(user_settings, "accent_color", ""),
                           getattr(user_settings, "accent_text_color", ""))
        app.setStyleSheet(get_stylesheet(user_settings.theme))
        
        # Telemetry Opt-In / Send
        if not getattr(user_settings, 'telemetry_prompt_shown', False):
            from src.ui.dialogs.telemetry_prompt_dialog import TelemetryPromptDialog
            from PyQt6.QtWidgets import QDialog
            prompt = TelemetryPromptDialog()
            if prompt.exec() == QDialog.DialogCode.Accepted:
                user_settings.telemetry_enabled = True
            else:
                user_settings.telemetry_enabled = False
            user_settings.telemetry_prompt_shown = True
            ucm.update_settings(user_settings)
            
            from src.telemetry import send_telemetry_async
            send_telemetry_async('install', user_settings)
        
        from src.telemetry import send_telemetry_async
        send_telemetry_async('login', user_settings)

        # Wurde ein zuvor angestoßenes Update tatsächlich durchgeführt? Das
        # sieht man erst jetzt: läuft die Zielversion, hat der Installer
        # gegriffen, sonst wurde er abgebrochen oder ist gescheitert.
        from src.updater import take_update_attempt
        _attempt = take_update_attempt()
        if _attempt:
            send_telemetry_async(
                'update_result',
                user_settings,
                result='installed' if APP_VERSION == _attempt.get("to_version") else 'not_installed',
                target=_attempt.get("to_version"),
            )

    except Exception as e:
        logger.warning(f"Language/theme/telemetry init failed: {e}")

    # ── Prerequisite check: WinFsp + SSHFS-Win are needed for drives ────
    # Without them the dialog offers the official setups and winget in
    # PowerShell; the app starts once both are there, or quits.
    from src.sshfs_controller import SSHFSController
    _prereq = SSHFSController.get_install_status()
    if not _prereq["winfsp"] or not _prereq["sshfs_win"]:
        from src.ui.dialogs.prereq_dialog import PrereqDialog
        _dlg = PrereqDialog(theme=getattr(user_settings, "theme", None) or "dark")
        if _dlg.exec() != PrereqDialog.DialogCode.Accepted:
            sys.exit(0)

    # Don't quit when the last window is hidden (tray support)
    app.setQuitOnLastWindowClosed(False)

    try:
        # Create and show main window (maximiert mit Titelleiste)
        # The large UI module is imported only after the login, so the
        # login dialog appears sooner.
        from src.ui.main_window import MainWindow
        window = MainWindow()
        window.showMaximized()

        # Start Update Check
        from src.updater import UpdaterManager
        from src.ui.dialogs.update_dialog import run_update_dialog, run_pending_update_dialog
        updater = UpdaterManager(app.applicationVersion())

        # The check reads the signed update policy first (src/update_policy.py).
        # An update window shows its notice itself; the banner follows after.
        def _on_update_available(version: str, changelog: str, download_url: str, obj_type: str):
            run_update_dialog(window, updater, version, changelog, download_url, obj_type)
            window.apply_update_policy()

        def _on_no_update():
            # A leftover installer for a *newer* version can only exist if the
            # user declined it earlier — offer it again instead of hiding it.
            shown = run_pending_update_dialog(window, updater)
            # Without an update window a known security problem is asked about
            # once, so the notice is not only a banner.
            window.apply_update_policy(ask=not shown)

        updater.update_available.connect(_on_update_available)
        updater.check_failed.connect(lambda _msg: _on_no_update())
        updater.no_update_available.connect(_on_no_update)

        # Prüfung beim Programmstart von der manuellen aus den Einstellungen
        # unterscheidbar machen (siehe src/telemetry.py).
        from src.telemetry import attach_update_telemetry
        attach_update_telemetry(updater, 'startup', user_settings)

        updater.check_for_updates_async()

        sys.exit(app.exec())
    except Exception as e:
        err_msg = f"FATAL CRASH during startup/main loop: {e}\n{traceback.format_exc()}"
        _write_crash_report(err_msg)
        if sys.stderr is not None:               # None in the windowed exe
            print(err_msg, file=sys.stderr)
        try:
            from src.app_logger import logger
            logger.error(err_msg)
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
