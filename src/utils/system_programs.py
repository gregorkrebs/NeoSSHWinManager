"""
Full paths of the Windows programs the app starts.

A bare name such as "taskkill" is looked up by CreateProcess in the folder of
the app's own exe and in the current folder before System32. The portable exe
started from a folder others can write to (Downloads, a share) would then run
a taskkill.exe or explorer.exe placed next to it.
"""

from __future__ import annotations

import os

# In the Windows folder itself, not in System32.
_IN_WINDOWS_FOLDER = frozenset({"explorer.exe"})


def windows_folder() -> str:
    return os.environ.get("SystemRoot") or r"C:\Windows"


def system_program(name: str) -> str:
    """Full path of a Windows program: system_program("taskkill.exe")."""
    if name.lower() in _IN_WINDOWS_FOLDER:
        return os.path.join(windows_folder(), name)
    return os.path.join(windows_folder(), "System32", name)


def current_session_id() -> int | None:
    """Windows session of this process (Remote Desktop users each have one)."""
    try:
        import ctypes
        from ctypes import wintypes
        session = wintypes.DWORD()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            return session.value
    except Exception:
        pass
    return None
