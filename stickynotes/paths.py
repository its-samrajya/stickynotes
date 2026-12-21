"""Filesystem locations used by Sticky Notes.

Follows the XDG base directory spec, so the data file lives in
``$XDG_DATA_HOME/stickynotes/notes.json`` (``~/.local/share`` by default).

``STICKYNOTES_DATA_DIR`` is honoured for testing: it lets the app run
against a throw-away directory instead of the real one.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "stickynotes"


def data_dir() -> Path:
    """Directory holding notes.json and its corruption backups."""
    override = os.environ.get("STICKYNOTES_DATA_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / APP_NAME


def notes_file() -> Path:
    """Absolute path of the notes database."""
    return data_dir() / "notes.json"


def autostart_file() -> Path:
    """Autostart entry written when "start on login" is enabled."""
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(config) / "autostart" / f"{APP_NAME}.desktop"
