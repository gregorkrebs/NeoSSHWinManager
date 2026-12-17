# ssh_launcher.py – Starts an SSH terminal session.
#
# Supports two backends:
#   1. Windows native ssh.exe (default) – opens cmd.exe with ssh
#      Password auth: SSH_ASKPASS + SSH_ASKPASS_REQUIRE=force mechanism
#      The app itself is called with --pass-helper to print the password.
#   2. PuTTY (optional) – opens putty.exe directly, auto-login with password
#
# PuTTY notes:
#   - Password auth: putty -pw <password> user@host -P <port>
#   - Key auth:      putty -i <keyfile.ppk> user@host -P <port>

import os
import re
import datetime
import subprocess
import shutil
from src.config import Connection, AppSettings
from src.app_logger import logger
from src.utils.secure_memory import SecureBytes
from src.sshfs_controller import _is_safe_label
from src.ssh_args import is_valid_host


# ------------------------------------------------------------------
# CLI-Verlauf: Best-effort-Mitschnitt für den externen CLI-Zugriff
# (NeoSSHWinManager-cli.exe). Der CLI-Prozess besitzt nie den enc_key
# der GUI-Session, daher wird Klartext an die GUI-Instanz gesendet, die
# den Eintrag verschlüsselt ablegt (siehe cli_log-Handler in
# src/ui/main_window.py::_ipc_listener). Jeder Fehler hier wird
# verschluckt — Logging darf die eigentliche SSH-Session nie stören.
# ------------------------------------------------------------------

_CLI_LOG_MAX_BYTES = 256 * 1024  # Cap pro Verlaufseintrag

# CSI-, OSC- und einfache Zweizeichen-Escapes — reicht für normale
# Shell-Ein-/Ausgabe; Vollbild-TUI-Programme (vim, htop, less) bleiben
# nach dem Stripping unübersichtlich, das ist ein akzeptierter Kompromiss
# für ein Audit-Log, kein Terminal-Replay.
_ANSI_ESCAPE_RE = re.compile(
    r'\x1b(?:'
    r'\[[0-?]*[ -/]*[@-~]'
    r'|\][^\x07\x1b]*(?:\x07|\x1b\\)'
    r'|[@-Z\\-_]'
    r')'
)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _strip_ansi(text: str) -> str:
    """Entfernt nur die VT100/ANSI-Escape-Sequenzen selbst (CSI/OSC/2-Byte).
    Lässt Steuerzeichen wie Backspace oder \\r unangetastet — dafür ist
    _render_terminal_text zuständig, das sie tatsächlich auswertet statt sie
    blind als Zeilenumbruch zu behandeln."""
    return _ANSI_ESCAPE_RE.sub('', text)


def _render_terminal_text(raw: bytes) -> str:
    """Baut aus rohen Terminal-Bytes ein lesbares Klartext-Transkript, das dem
    entspricht, was tatsächlich auf dem Bildschirm stand — nicht dem rohen
    Byte-Strom.

    Der bisherige Ansatz (nur ANSI-Escapes entfernen, jedes \\r als \\n
    behandeln) ließ zwei Klassen von Störungen im Log stehen, die genau wie
    "falsch geloggte" Befehle aussahen:
      - Backspace/DEL (0x08/0x7f) beim Tippfehler-Korrigieren blieben als
        rohe Steuerzeichen im Text stehen, statt das korrigierte Zeichen
        tatsächlich zu entfernen — "lz" + Backspace + "s" landete als
        "lz\\x08 \\x08s" im Log statt als "ls".
      - Ein einzelnes \\r (ohne \\n) wird von praktisch jedem
        Fortschrittsbalken (pip, apt, curl, docker pull, npm …) benutzt, um
        dieselbe Zeile neu zu zeichnen — das wurde bisher als Zeilenumbruch
        interpretiert und produzierte pro Update eine neue Zeile statt den
        Endzustand zu zeigen.

    Diese Funktion bildet stattdessen nach, was ein echtes Terminal tut:
    pro Zeile wird eine Zeichenliste mit Cursorposition geführt; Backspace/
    DEL löschen das Zeichen links vom Cursor, \\r setzt den Cursor an den
    Zeilenanfang (nachfolgende Zeichen überschreiben statt einzufügen), \\n
    schließt die Zeile ab. Kein vollständiger VT100-Emulator — Cursor-
    Bewegung/Lösch-Sequenzen innerhalb einer Zeile (z.B. von aufwendigen
    Prompt-Themes) werden weiterhin nur entfernt, nicht ausgewertet; das ist
    ein bewusster Kompromiss, der den weitaus häufigeren Fall (Tippfehler,
    Fortschrittsanzeigen) korrekt abdeckt, ohne einen echten Terminal-
    Emulator nachzubauen.
    """
    text = _strip_ansi(raw.decode("utf-8", errors="replace"))

    lines: list[list[str]] = [[]]
    col = 0
    for ch in text:
        if ch == '\n':
            lines.append([])
            col = 0
        elif ch == '\r':
            col = 0
        elif ch in ('\x08', '\x7f'):  # Backspace / DEL
            if col > 0:
                col -= 1
                del lines[-1][col]
        elif ch == '\x07':  # BEL — hörbar, kein sichtbarer Effekt
            continue
        elif ch == '\t':
            lines[-1][col:col] = [' ']
            col += 1
        else:
            if col < len(lines[-1]):
                lines[-1][col] = ch
            else:
                lines[-1].append(ch)
            col += 1

    return "\n".join("".join(line) for line in lines)


def _console_size() -> tuple[int, int]:
    """
    Columns and rows of the console window, 80 x 24 if there is none. Up to
    1.8.0 the CLI session always told the server 220 x 50: vim, less and htop
    drew past the window, and resizing it had no effect.
    """
    size = shutil.get_terminal_size(fallback=(80, 24))
    return max(size.columns, 1), max(size.lines, 1)


class _ConsoleSizeWatch:
    """Passes a changed console size on to the remote PTY, at most every 0.25 s."""

    def __init__(self, channel, size: tuple[int, int], read_size=_console_size, clock=None):
        import time
        self._channel, self._size, self._read = channel, size, read_size
        self._clock = clock or time.monotonic
        self._checked = self._clock()

    def poll(self) -> None:
        now = self._clock()
        if now - self._checked < 0.25:
            return
        self._checked = now
        size = self._read()
        if size != self._size:
            self._size = size
            try:
                self._channel.resize_pty(width=size[0], height=size[1])
            except Exception as e:
                logger.debug(f"CLI: resize_pty failed: {e}")


def _cap_for_log(text: str) -> tuple[str, bool]:
    """Kappt Text auf _CLI_LOG_MAX_BYTES (UTF-8). Gibt (text, truncated) zurück."""
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= _CLI_LOG_MAX_BYTES:
        return text, False
    return encoded[:_CLI_LOG_MAX_BYTES].decode("utf-8", errors="ignore") + "\n[... gekürzt ...]", True


def _send_cli_log(cli_key: str, entry: dict) -> None:
    """Sendet einen CLI-Verlaufseintrag an die laufende GUI-Instanz.

    Eigenständige, kurze IPC-Verbindung (eigener Connect/Write/Read/Close) —
    unabhängig vom cli_connect-Handshake in cli_main.py, damit dieser Pfad
    unverändert bleibt. Kurzer Timeout und vollständig verschluckte Fehler,
    da Logging den Exit-Code/die Laufzeit des CLI-Tools nie beeinflussen darf.
    """
    if not cli_key:
        return
    try:
        # Refuses a pipe served by another account (src/ipc_security.py).
        from src.ipc_security import request
        request({"action": "cli_log", "key": cli_key, "entry": entry}, timeout_ms=2000)
    except Exception:
        pass


def launch_ssh_terminal(conn: Connection, settings: AppSettings) -> tuple[bool, str]:
    """
    Start an SSH terminal for the given connection.
    Returns (success, error_message).
    """
    # Audit Log für Sicherheits-Tracking
    logger.info(f"Auth-Versuch: SSH-Terminal für {conn.name} (Methode: {conn.auth_method})")
    
    use_putty = bool(getattr(settings, 'use_putty', False) and getattr(settings, 'putty_path', ''))
    if conn.auth_method == "key" and not conn.key_path and not (use_putty and conn.putty_key_path):
        if conn.putty_key_path:
            from src.i18n import tr
            return False, tr("ssh.ppk_needs_putty")
        return False, "Fehler: Passwortloser Login erfordert einen gültigen SSH-Key-Pfad."

    if use_putty:
        return _launch_putty(conn, settings.putty_path, settings)
    else:
        return _launch_native_ssh(conn, settings)


# ------------------------------------------------------------------
# Native ssh.exe (default)
# ------------------------------------------------------------------

def _launch_native_ssh(conn: Connection, settings: AppSettings | None = None) -> tuple[bool, str]:
    """
    Open cmd.exe with ssh.

    SECURITY: All inputs are validated to prevent command injection.
    Command arguments are properly escaped using subprocess.list2cmdline.
    Passwort-Auth: SSH_ASKPASS + SSH_ASKPASS_REQUIRE=force
    SSH ruft das askpass-Programm auf statt nach Terminal-Eingabe zu fragen.
    """
    ssh_exe = _find_native_ssh()
    if not ssh_exe:
        return False, "ssh.exe nicht gefunden. Prüfe ob OpenSSH unter Windows installiert ist."

    # SECURITY: Validate host, user and name to prevent command injection
    if not (is_valid_host(conn.host) and _is_safe_ssh_identifier(conn.host)):
        return False, f"Ungültiger Hostname: {conn.host}"
    if not _is_safe_ssh_identifier(conn.user):
        return False, f"Ungültiger Username: {conn.user}"
    if not _is_safe_label(conn.name):
        return False, f"Ungültiger Verbindungsname: {conn.name}"

    from src.ui.host_key_utils import default_known_hosts, openssh_config_path
    known_hosts_path = default_known_hosts()
    sec_level = getattr(settings, 'security_level', 0) if settings else 0
    use_askpass = sec_level >= 1 and conn.auth_method == "password" and bool(conn.password)

    if use_askpass:
        # SSH_ASKPASS_REQUIRE=force would route OpenSSH's own host-key
        # question to the password helper, so check the key here: the user
        # sees the fingerprint of the key the server presents, and only that
        # key is saved. ssh.exe then accepts nothing else.
        from src.sftp_client import HostKeyChanged, HostKeyRejected, SftpClientError
        from src.ui.host_key_utils import confirm_host_key
        try:
            confirm_host_key(conn.host, conn.port, known_hosts=known_hosts_path, timeout=8)
        except HostKeyChanged as e:
            from src.i18n import tr
            return False, tr("fb.hostkey.changed", host=e.host, fingerprint=e.fingerprint,
                             path=e.known_hosts)
        except HostKeyRejected as e:
            from src.i18n import tr
            return False, tr("fb.hostkey.rejected", host=e.host, fingerprint=e.fingerprint)
        except SftpClientError as e:
            return False, str(e)
        host_key_check = "StrictHostKeyChecking=yes"
    else:
        # Interactive console: OpenSSH itself shows the fingerprint of an
        # unknown key and asks; a changed key is refused.
        host_key_check = "StrictHostKeyChecking=ask"

    ssh_cmd_list = [ssh_exe, "-o", host_key_check]
    # The default of ssh is the same file; it is named so that a different
    # setting in the user's ssh config cannot make ssh check another list
    # than the one confirm_host_key() used. A path cmd.exe would interpret
    # (see _cmd_line) is left to that default.
    if not any(c in _CMD_SPECIAL for c in known_hosts_path):
        ssh_cmd_list += ["-o", "UserKnownHostsFile=" + openssh_config_path(known_hosts_path)]
    ssh_cmd_list += ["-p", str(int(conn.port))]

    if conn.auth_method == "key" and conn.key_path:
        # SECURITY FIX: Validate key path
        if not _is_safe_file_path(conn.key_path) or not os.path.isfile(conn.key_path):
            return False, f"Ungültiger Key-Pfad: {conn.key_path}"
        ssh_cmd_list.extend(["-i", conn.key_path])

    ssh_cmd_list.append(f"{conn.user}@{conn.host}")

    env = os.environ.copy()
    if use_askpass:
        import sys as _sys
        import os.path as _osp
        from src.askpass_manager import create_token
        if getattr(_sys, "frozen", False):
            askpass_cmd = f'"{_sys.executable}" --pass-helper'
        else:
            _main_py = _osp.abspath(_osp.join(_osp.dirname(__file__), "..", "main.py"))
            askpass_cmd = f'"{_sys.executable}" "{_main_py}" --pass-helper'
        token = create_token(conn.password)
        env["SSH_ASKPASS_TOKEN"] = token
        env["SSH_ASKPASS"] = askpass_cmd
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env["DISPLAY"] = "dummy:0"

    logger.debug(f"Native SSH cmd: {ssh_cmd_list}")
    try:
        # CREATE_NEW_CONSOLE opens a new window; /k keeps it open after SSH
        # ends, so its last message stays readable. title sets the window
        # title (conn.name is checked by _is_safe_label()).
        subprocess.Popen(
            _cmd_line(f"title {conn.name} SSH", ssh_cmd_list),
            env=env,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            close_fds=True,
        )
        return True, ""
    except Exception as e:
        return False, str(e)


# Characters cmd.exe interprets, also inside quotes (%) or outside them.
_CMD_SPECIAL = set('"%&|<>^!()') | {chr(c) for c in range(32)}


def _cmd_line(prefix: str, args: list[str]) -> str:
    """
    The command line for "cmd.exe /k <prefix> & <args>", with every argument
    reaching the program exactly as given.

    cmd.exe reads the line itself before the program does: subprocess's own
    quoting (backslash-escaped quotes) is not understood by it, so an
    argument with a space was split into several, and a key path could add
    options to ssh. Here every argument is put in quotes, which cmd leaves
    alone; one containing a quote or % (expanded by cmd even inside quotes)
    is refused. Arguments that need quotes of their own (an OpenSSH config
    value, see openssh_config_path) may contain only characters that are
    harmless to cmd outside quotes.
    """
    parts = []
    for arg in args:
        inner = arg.count('"')
        if "%" in arg or any(ord(c) < 32 for c in arg) or arg.endswith("\\") \
                or (inner and (inner % 2 or any(c in _CMD_SPECIAL - {'"'} for c in arg))):
            raise ValueError(f"Argument not allowed on the cmd.exe command line: {arg!r}")
        parts.append('"' + arg.replace('"', '\\"') + '"')
    cmd = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
    return f'"{cmd}" /d /v:off /s /k "{prefix} & {" ".join(parts)}"'


def launch_ssh_in_current_terminal(conn_data: dict, exec_command: str = None, cli_key: str = None) -> int:
    """
    Starts an interactive SSH shell directly in this terminal via Paramiko.
    No extra window, no ssh.exe subprocess, no SSH_ASKPASS issues.
    Used for CLI mode.

    Returns an exit code so the caller can propagate failures:
        0   erfolgreich
        1   Verbindung, Authentifizierung oder Ausführung fehlgeschlagen
        n   im --exec-Modus der Exit-Code des entfernten Kommandos

    Vorher gab die Funktion nichts zurück und cli_main meldete pauschal 0 —
    ein vollständig gescheiterter Verbindungsaufbau sah für Aufrufer wie ein
    Erfolg aus.

    cli_key: der Access-Key, mit dem sich cli_main.py bereits per cli_connect
    authentifiziert hat. Wird — falls gesetzt — wiederverwendet, um am Ende
    einen CLI-Verlaufseintrag (Befehl/Session + Ausgabe + Zeitstempel) an die
    GUI-Instanz zu senden (siehe _send_cli_log). None/leer = kein Logging
    (z.B. wenn cli_main.py künftig ohne Key aufgerufen werden könnte).
    """
    try:
        import paramiko
    except ImportError:
        print("Error: paramiko is not installed. Please run 'pip install paramiko'.")
        return 1

    import sys
    import msvcrt
    import threading
    import ctypes
    import ctypes.wintypes

    # Windows Console Handles direkt über CONOUT$/CONIN$ öffnen –
    # GetStdHandle liefert bei GUI-EXE nach AttachConsole INVALID_HANDLE_VALUE.
    GENERIC_READ  = 0x80000000
    GENERIC_WRITE = 0x40000000
    FILE_SHARE_RW = 0x00000003
    OPEN_EXISTING = 3
    _hOut = ctypes.windll.kernel32.CreateFileW("CONOUT$", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
    _hErr = _hOut
    _hIn  = ctypes.windll.kernel32.CreateFileW("CONIN$",  GENERIC_READ | GENERIC_WRITE,  FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)

    # ANSI/VT-Sequenzen aktivieren, damit Farben/Escape-Codes vom Remote korrekt
    # gerendert werden (statt als ←[32m sichtbar zu bleiben).
    ENABLE_PROCESSED_OUTPUT            = 0x0001
    ENABLE_WRAP_AT_EOL_OUTPUT          = 0x0002
    ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
    ENABLE_PROCESSED_INPUT             = 0x0001
    ENABLE_VIRTUAL_TERMINAL_INPUT      = 0x0200
    _old_out_mode = ctypes.wintypes.DWORD(0)
    _old_in_mode  = ctypes.wintypes.DWORD(0)
    ctypes.windll.kernel32.GetConsoleMode(_hOut, ctypes.byref(_old_out_mode))
    ctypes.windll.kernel32.GetConsoleMode(_hIn,  ctypes.byref(_old_in_mode))
    ctypes.windll.kernel32.SetConsoleMode(
        _hOut,
        _old_out_mode.value | ENABLE_PROCESSED_OUTPUT | ENABLE_WRAP_AT_EOL_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING,
    )
    ctypes.windll.kernel32.SetConsoleMode(
        _hIn,
        (_old_in_mode.value & ~ENABLE_PROCESSED_INPUT) | ENABLE_VIRTUAL_TERMINAL_INPUT,
    )

    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    # Im --exec-Modus arbeitet die CLI für Skripte: dort wird stdout/stderr fast
    # immer umgeleitet. CONOUT$ ist aber der Konsolenbildschirmpuffer und nicht
    # der stdout des Prozesses — ein WriteFile dorthin meldet Erfolg, landet
    # jedoch niemals in der Umleitung des Aufrufers. Deshalb in diesem Modus
    # ausschließlich über die echten Prozess-Streams schreiben.
    non_interactive = bool(exec_command)

    def _stream_write(stream, data: bytes):
        """Schreibt auf den echten Prozess-Stream; übersteht Umleitung."""
        try:
            buf = getattr(stream, "buffer", None)
            if buf is not None:
                buf.write(data)
                buf.flush()
            else:
                stream.write(data.decode("utf-8", errors="replace"))
                stream.flush()
        except Exception:
            pass

    def _con_write(handle, data: bytes, fallback):
        """
        Writes bytes directly to a Windows console handle using WriteFile.
        Ohne gültiges Konsolenhandle (etwa wenn der Prozess gar keine Konsole
        hat) geht die Ausgabe auf den echten Stream statt ins Leere.
        """
        if handle and handle != INVALID_HANDLE_VALUE:
            written = ctypes.wintypes.DWORD(0)
            ok = ctypes.windll.kernel32.WriteFile(
                handle, data, len(data), ctypes.byref(written), None
            )
            if ok and written.value == len(data):
                return
        _stream_write(fallback, data)

    def _write_stdout(data: bytes):
        if non_interactive:
            _stream_write(sys.stdout, data)
        else:
            _con_write(_hOut, data, sys.stdout)

    def _write_stderr(data: bytes):
        if non_interactive:
            _stream_write(sys.stderr, data)
        else:
            _con_write(_hErr, data, sys.stderr)

    def _write_status(text: str):
        """
        Begleitmeldungen. Im --exec-Modus nach stderr, damit stdout
        ausschließlich die Ausgabe des entfernten Kommandos enthält und sich
        sauber weiterverarbeiten lässt.
        """
        data = text.encode("utf-8", errors="replace")
        if non_interactive:
            _stream_write(sys.stderr, data)
        else:
            _con_write(_hOut, data, sys.stdout)

    host = conn_data.get("host", "")
    port = int(conn_data.get("port", 22))
    user = conn_data.get("user", "")
    auth_method = conn_data.get("auth_method", "password")
    password = conn_data.get("password", "")
    key_path = conn_data.get("key_path", "")

    # SECURITY FIX: Use SecureBytes for password handling
    password_secure = None
    if password:
        password_secure = SecureBytes.from_string(password)

    _write_status(f"Verbinde mit {user}@{host}:{port} ...\r\n")

    client = paramiko.SSHClient()
    # The same check as the terminal and the file browser: every stored key
    # type of the host is preferred, a known host with another key is refused,
    # an unknown host is refused too (the CLI cannot ask). No keys are loaded
    # into the client itself: paramiko's own check prefers only the first
    # stored key type and failed for hosts that negotiate another one.
    from src.sftp_client import HostKeyVerifier
    from src.ui.host_key_utils import default_known_hosts
    verifier = HostKeyVerifier(host, int(port or 22), default_known_hosts(), None)
    client.set_missing_host_key_policy(verifier)
    common = dict(port=port, username=user, timeout=15,
                  transport_factory=verifier.transport_factory)

    try:
        if auth_method == "key" and key_path:
            client.connect(host, key_filename=key_path, **common)
        else:
            # SECURITY FIX: Use SecureBytes for password
            if password_secure:
                client.connect(host, password=password_secure.decode(), **common)
            else:
                client.connect(host, password="", **common)
    except Exception as e:
        _write_stderr(f"Fehler: SSH-Verbindung fehlgeschlagen: {e}\r\n".encode())
        return 1
    finally:
        # SECURITY FIX: Wipe password from memory after connection attempt
        if password_secure:
            password_secure.wipe()

    # ── Non-interaktiver Modus: einzelnen Befehl ausführen und beenden ──
    if exec_command:
        rc = 1
        out = b""
        err = b""
        error_text = ""
        started_at = _now_iso()
        # Kein festes Zeitlimit mehr: 30 s reichten für nichts Ernsthaftes
        # (Testläufe, npm install, Backups) und brachen mitten in der
        # Ausführung ab. ssh selbst kennt hier ebenfalls keine Grenze.
        # Wer eine will, setzt NEOSSH_EXEC_TIMEOUT in Sekunden.
        _t = os.environ.get("NEOSSH_EXEC_TIMEOUT", "").strip()
        try:
            exec_timeout = float(_t) if _t else None
        except ValueError:
            exec_timeout = None
        try:
            stdin_, stdout_, stderr_ = client.exec_command(exec_command, timeout=exec_timeout)
            out, err = _read_exec_output(stdout_.channel, _write_stdout, _write_stderr,
                                         exec_timeout)
            # Exit-Code des entfernten Kommandos durchreichen, damit Skripte
            # darauf prüfen können.
            rc = stdout_.channel.recv_exit_status()
        except Exception as e:
            # socket.timeout & Co. haben oft einen leeren str(e) — dann bliebe
            # nur "Fehler beim Ausführen des Befehls:" ohne jeden Hinweis.
            grund = str(e) or type(e).__name__
            # socket.timeout ist seit Python 3.10 ein Alias von TimeoutError.
            if isinstance(e, TimeoutError):
                grund = f"Zeitlimit überschritten ({grund}); ggf. NEOSSH_EXEC_TIMEOUT erhöhen"
            error_text = f"Fehler beim Ausführen des Befehls: {grund}"
            _write_stderr((error_text + "\r\n").encode())
            rc = 1
        finally:
            client.close()

        if cli_key:
            log_text = _render_terminal_text(out)
            stderr_text = _render_terminal_text(err) or error_text
            if stderr_text:
                log_text = f"{log_text}\n[stderr]\n{stderr_text}" if log_text else stderr_text
            log_text, was_truncated = _cap_for_log(log_text)
            _send_cli_log(cli_key, {
                "kind": "exec",
                "command": exec_command,
                "output": log_text,
                "exit_code": rc,
                "started_at": started_at,
                "ended_at": _now_iso(),
                "truncated": was_truncated,
            })
        return rc

    # Interaktive Shell öffnen
    session_started_at = _now_iso()
    # Mitschnitt für den CLI-Verlauf — die Remote-PTY echot Eingaben bereits
    # über den Output-Kanal zurück, ein separates Abgreifen von stdin ist
    # daher nicht nötig. Nur bis zum Cap gefüllt; überzähliges markiert
    # transcript_truncated, ohne die eigentliche Konsolen-Ausgabe zu kürzen.
    transcript = bytearray()
    transcript_truncated = False

    cols, rows = _console_size()
    channel = client.invoke_shell(term="xterm-256color", width=cols, height=rows)
    channel.settimeout(0.0)
    size_watch = _ConsoleSizeWatch(channel, (cols, rows))

    stop_event = threading.Event()

    def write_all(data: bytes):
        while data:
            written = channel.send(data)
            data = data[written:]

    def stdin_to_channel():
        """Reads characters from the Windows console and writes them to the SSH channel."""
        try:
            while not stop_event.is_set() and not channel.closed:
                try:
                    if msvcrt.kbhit():
                        ch = msvcrt.getwch()
                        if ch in ('\x00', '\xe0'):
                            ch2 = msvcrt.getwch()
                            arrow_map = {
                                'H': b'\x1b[A',  # Up
                                'P': b'\x1b[B',  # Down
                                'M': b'\x1b[C',  # Right
                                'K': b'\x1b[D',  # Left
                            }
                            seq = arrow_map.get(ch2)
                            if seq:
                                write_all(seq)
                            else:
                                write_all(('\x00' + ch2).encode('utf-8', errors='replace'))
                        else:
                            write_all(ch.encode('utf-8', errors='replace'))
                    else:
                        import time
                        time.sleep(0.01)
                except Exception:
                    import time
                    time.sleep(0.01)
        except Exception:
            stop_event.set()

    stdin_thread = threading.Thread(target=stdin_to_channel, daemon=True)
    stdin_thread.start()

    def _record(data: bytes):
        """Hängt an den Verlaufs-Mitschnitt an, bis zum Cap; berührt nie die
        eigentliche Konsolen-Ausgabe (die läuft weiterhin unbegrenzt über
        _write_stdout/_write_stderr)."""
        nonlocal transcript_truncated
        if len(transcript) < _CLI_LOG_MAX_BYTES:
            transcript.extend(data)
        else:
            transcript_truncated = True

    try:
        while not channel.closed:
            size_watch.poll()
            # Read output from the server and write it directly to stdout
            if channel.recv_ready():
                data = channel.recv(4096)
                if not data:
                    break
                _write_stdout(data)
                _record(data)
            elif channel.recv_stderr_ready():
                data = channel.recv_stderr(4096)
                if data:
                    _write_stderr(data)
                    _record(data)
            elif channel.exit_status_ready():
                # Noch verbleibende Daten lesen
                while channel.recv_ready():
                    data = channel.recv(4096)
                    if data:
                        _write_stdout(data)
                        _record(data)
                break
            else:
                import time
                time.sleep(0.01)
    except KeyboardInterrupt:
        channel.send(b'\x03')  # Send Ctrl+C to the remote
    finally:
        stop_event.set()
        channel.close()
        client.close()
        # Restore console mode to prevent the calling shell from staying in VT mode.
        try:
            ctypes.windll.kernel32.SetConsoleMode(_hOut, _old_out_mode.value)
            ctypes.windll.kernel32.SetConsoleMode(_hIn,  _old_in_mode.value)
        except Exception:
            pass

        if cli_key:
            log_text = _render_terminal_text(bytes(transcript))
            log_text, cap_truncated = _cap_for_log(log_text)
            _send_cli_log(cli_key, {
                "kind": "session",
                "command": None,
                "output": log_text,
                "exit_code": None,
                "started_at": session_started_at,
                "ended_at": _now_iso(),
                "truncated": transcript_truncated or cap_truncated,
            })

    return 0


def _read_exec_output(channel, write_out, write_err, timeout=None) -> tuple[bytes, bytes]:
    """
    Read stdout and stderr of a remote command together, passing both on as
    they arrive; returns everything that was read.

    Reading stdout to the end first hung for good once the command wrote more
    than the channel window (2 MB) to stderr: the server waits until stderr
    is read, stdout never ends. timeout: seconds without any output after
    which TimeoutError is raised (None = no limit).
    """
    import time
    out, err = bytearray(), bytearray()
    last = time.monotonic()
    while True:
        got = False
        while channel.recv_ready():
            data = channel.recv(65536)
            if not data:
                break
            out += data
            write_out(data)
            got = True
        while channel.recv_stderr_ready():
            data = channel.recv_stderr(65536)
            if not data:
                break
            err += data
            write_err(data)
            got = True
        if got:
            last = time.monotonic()
            continue
        if channel.exit_status_ready() or channel.closed or channel.eof_received:
            if not channel.recv_ready() and not channel.recv_stderr_ready():
                break
            continue
        if timeout is not None and time.monotonic() - last > timeout:
            raise TimeoutError("no output from the remote command")
        time.sleep(0.01)
    return bytes(out), bytes(err)


def _is_ipv6_literal(value: str) -> bool:
    """
    An IPv6 address (optionally user@address), which contains colons. A
    scope ("%eth0") may only hold plain characters: Python accepts any text
    there, and the value would skip the metacharacter check below.
    """
    from src.ssh_args import is_ipv6_address
    host = value.rsplit("@", 1)[-1]
    user = value[:-len(host) - 1] if "@" in value else ""
    if user and not _is_safe_ssh_identifier(user):
        return False
    return is_ipv6_address(host)


def _is_safe_ssh_identifier(value: str) -> bool:
    """
    Validate that a hostname or username doesn't contain shell metacharacters.
    Prevents command injection attacks.
    """
    if not value or not isinstance(value, str):
        return False
    # A leading "-" would make ssh/PuTTY read the value as an option
    # (e.g. "-oProxyCommand=..." runs a local program).
    if value.startswith("-"):
        return False
    if _is_ipv6_literal(value):
        return True
    # Allow alphanumeric, dots, dashes, underscores, @ for user@host
    allowed = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_@')
    # Reject common shell metacharacters
    dangerous = set(';|&`$(){}[]<>!\\"\'\n\r\t ')
    if any(c in dangerous for c in value):
        return False
    return all(c in allowed for c in value)


def _is_safe_file_path(path: str) -> bool:
    """Validate that a file path is safe and doesn't contain traversal or shell chars."""
    if not path or not isinstance(path, str):
        return False

    # SECURITY FIX: Normalize path first to catch all traversal patterns
    try:
        normalized = os.path.normpath(path)
    except Exception:
        return False

    # Check for path traversal using normalized path
    if '..' in normalized:
        return False

    # Check for dangerous characters (" and % would reach cmd.exe, see _cmd_line)
    dangerous = set(';|&`$(){}[]<>!"%^\n\r\t')
    if any(c in dangerous or ord(c) < 32 for c in path):
        return False

    # Ensure path is within expected directories (e.g., only under user's .ssh)
    # Additional validation could be added here
    return True


def _find_native_ssh() -> str | None:
    candidates = [
        r"C:\Windows\System32\OpenSSH\ssh.exe",
        r"C:\Windows\SysWOW64\OpenSSH\ssh.exe",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return shutil.which("ssh")


# ------------------------------------------------------------------
# PuTTY
# ------------------------------------------------------------------

def _launch_putty(conn: Connection, putty_path: str, settings: AppSettings | None = None) -> tuple[bool, str]:
    """
    Open PuTTY directly with appropriate flags.
    
    SECURITY NOTE: PuTTY -pw flag is not recommended as passwords may be visible
    in process lists. SSH key authentication is preferred.
    """
    if not os.path.exists(putty_path):
        return False, (
            f"PuTTY nicht gefunden unter:\n{putty_path}\n\n"
            "Bitte den Pfad in den Einstellungen korrigieren."
        )

    # SECURITY FIX: Validate inputs to prevent command injection
    if not (is_valid_host(conn.host) and _is_safe_ssh_identifier(conn.host)):
        return False, f"Ungültiger Hostname: {conn.host}"
    if not _is_safe_ssh_identifier(conn.user):
        return False, f"Ungültiger Username: {conn.user}"

    cmd = [putty_path, "-ssh", "-P", str(conn.port)]

    sec_level = getattr(settings, 'security_level', 0) if settings else 0
    if sec_level >= 1 and conn.auth_method == "password" and conn.password:
        logger.warning(f"PuTTY Autologin (Sicherheitsstufe 1) für {conn.name} – Passwort in Prozessliste.")
        cmd += ["-pw", conn.password]

    if conn.auth_method == "key" and (conn.putty_key_path or conn.key_path):
        dangerous = set(';"\'`$()&|<>')
        # Use putty_key_path if available, otherwise fall back to key_path
        key_path = conn.putty_key_path or conn.key_path
        if not _is_safe_file_path(key_path):
            return False, f"Ungültiger Key-Pfad: {key_path}"
        if not key_path.lower().endswith(".ppk"):
            logger.warning(
                f"PuTTY erwartet .ppk Schlüssel, gefunden: {key_path}\n"
                "Konvertiere mit PuTTYgen falls der Login fehlschlägt."
            )
        cmd += ["-i", key_path]

    # SECURITY FIX: Validate the combined user@host
    user_host = f"{conn.user}@{conn.host}"
    if not _is_safe_ssh_identifier(user_host):
        return False, f"Ungültige Verbindung: {user_host}"
    cmd.append(user_host)

    # SECURITY FIX (FINDING-A): Mask -pw argument value in log to prevent credential exposure
    safe_cmd = [
        ("[REDACTED]" if (i > 0 and cmd[i - 1] == "-pw") else a)
        for i, a in enumerate(cmd)
    ]
    logger.debug(f"PuTTY cmd: {' '.join(safe_cmd)}")
    try:
        subprocess.Popen(cmd, creationflags=0x08000000)
        return True, ""
    except Exception as e:
        return False, str(e)
