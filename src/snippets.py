"""
snippets.py – Command snippets of the integrated terminal.

A snippet is a dict {"id", "name", "command", "conn_id", "enter"}: conn_id is
None for every connection, else the one it belongs to; "enter" sends Enter
after the command. They are stored per user as one encrypted JSON document
(UserConnectionManager.get_snippets / save_snippets).
"""

from __future__ import annotations

import uuid
from typing import Optional


def new_snippet(name: str = "", command: str = "", conn_id: Optional[str] = None,
                enter: bool = False) -> dict:
    return {"id": uuid.uuid4().hex, "name": name, "command": command,
            "conn_id": conn_id, "enter": bool(enter)}


def cleaned(data) -> list[dict]:
    """The valid snippets of *data* (from storage or a backup), others left out."""
    result = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        command = item.get("command")
        if not isinstance(command, str) or not command.strip():
            continue
        name = item.get("name") if isinstance(item.get("name"), str) else ""
        conn_id = item.get("conn_id") if isinstance(item.get("conn_id"), str) else None
        result.append({
            "id": item.get("id") if isinstance(item.get("id"), str) and item.get("id")
            else uuid.uuid4().hex,
            "name": name.strip() or display_name({"command": command}),
            "command": command,
            "conn_id": conn_id,
            "enter": bool(item.get("enter")),
        })
    return result


def display_name(snippet: dict) -> str:
    """The name, or the first line of the command when there is none."""
    name = (snippet.get("name") or "").strip()
    if name:
        return name
    first = (snippet.get("command") or "").strip().splitlines()
    text = first[0] if first else ""
    return text if len(text) <= 40 else text[:39] + "…"


def snippets_for(snippets: list[dict], conn_id: Optional[str]) -> list[dict]:
    """The snippets for every connection and those of *conn_id*, by name."""
    shown = [s for s in snippets if s.get("conn_id") in (None, conn_id)]
    return sorted(shown, key=lambda s: display_name(s).casefold())
