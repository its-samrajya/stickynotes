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
INSTALL_DIR_NAME = "stickynotes-app"  # the app itself; notes live in APP_NAME


def _data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base)


def _config_home() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
    return Path(base)


def data_dir() -> Path:
    """Directory holding notes.json and its corruption backups."""
    override = os.environ.get("STICKYNOTES_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return _data_home() / APP_NAME


def notes_file() -> Path:
    """Absolute path of the notes database."""
    return data_dir() / "notes.json"


def install_dir() -> Path:
    """Where install.sh copies the application (never contains user notes)."""
    return _data_home() / INSTALL_DIR_NAME


def autostart_file() -> Path:
    """Autostart entry written when "Start on login" is enabled."""
    return _config_home() / "autostart" / f"{APP_NAME}.desktop"
