"""
autostart.py – "Start with Windows" through the user's Run key.

The installer's autostart task writes HKCU\\...\\Run\\NeoSSHWinManager with the
quoted path of the exe; the setting in the app reads and writes that same
value, so both stay in step. The Run key is the truth: the checkbox shows
what Windows will actually do at the next sign-in.

Only the installed (frozen) app writes the value: a development run would
otherwise register python.exe.
"""

from __future__ import annotations

import sys
from typing import Optional

from src.app_logger import logger

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "NeoSSHWinManager"     # #define MyAppName in installer/NeoSSHWinManager.iss


def _command() -> Optional[str]:
    if not getattr(sys, "frozen", False):
        return None
    return f'"{sys.executable}"'


def is_enabled() -> Optional[bool]:
    """
    True/False from the Run key; None for a development run, off Windows or
    when the key cannot be read (the stored setting applies then).
    """
    if not _command():
        return None
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(str(value).strip())
    except FileNotFoundError:
        return False
    except OSError as e:
        logger.warning(f"Autostart: Run-Schlüssel nicht lesbar: {e}")
        return None


def set_enabled(enabled: bool) -> bool:
    """Add or remove the Run value. False when it could not be changed."""
    try:
        import winreg
    except ImportError:
        return False
    command = _command()
    if enabled and not command:
        logger.info("Autostart: nur die installierte App trägt sich in den Autostart ein")
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as e:
        logger.warning(f"Autostart: Run-Schlüssel nicht änderbar: {e}")
        return False
