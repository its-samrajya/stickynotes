"""The "Start on login" toggle, backed by ~/.config/autostart/stickynotes.desktop.

GNOME (and any XDG-compliant desktop) starts every ``*.desktop`` file in
``$XDG_CONFIG_HOME/autostart`` at login, so the toggle simply creates or
deletes one file.  Nothing else in the autostart directory is touched, and
the file is written atomically like notes.json.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import paths

AUTOSTART_DELAY_SECONDS = 2
ICON_NAME = "io.github.samrajya.StickyNotes"
FALLBACK_ICON = "accessories-text-editor"


def launcher_path() -> Path:
    """Which launcher autostart should run.

    Prefer the installed copy (``~/.local/share/stickynotes-app``) so the
    entry keeps working if the source tree moves; when the app is only
    being run from its source tree, point at that tree's launcher.
    """
    installed = paths.install_dir() / "bin" / "stickynotes"
    if installed.is_file() and os.access(installed, os.X_OK):
        return installed
    return Path(__file__).resolve().parent.parent / "bin" / "stickynotes"


def icon_reference() -> str:
    """Absolute icon file (installed copy first), or a themed fallback name."""
    candidates = (
        paths._data_home() / "icons" / "hicolor" / "scalable" / "apps" / f"{ICON_NAME}.svg",
        paths.install_dir() / "data" / f"{ICON_NAME}.svg",
        Path(__file__).resolve().parent.parent / "data" / f"{ICON_NAME}.svg",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return FALLBACK_ICON


def _quote_exec(path: str) -> str:
    """Quote one Exec argument per the Desktop Entry spec when needed."""
    specials = ' \t\n"\'\\><~|&;$*?#()`'
    if not any(ch in specials for ch in path):
        return path
    escaped = path.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return f'"{escaped}"'


def render_entry(autostart: bool) -> str:
    """Text of the .desktop file (autostart entries add the GNOME keys)."""
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=Sticky Notes",
        "Comment=Lightweight sticky notes for the desktop",
        f"Exec={_quote_exec(str(launcher_path()))}",
        f"Icon={icon_reference()}",
        "Terminal=false",
        "Categories=Utility;",
        "StartupNotify=false",
        "StartupWMClass=stickynotes",
    ]
    if autostart:
        lines += [
            "X-GNOME-Autostart-enabled=true",
            # A tiny delay lets the session settle so notes are placed
            # after the panel, dock and background are up.
            f"X-GNOME-Autostart-Delay={AUTOSTART_DELAY_SECONDS}",
        ]
    return "\n".join(lines) + "\n"


def is_enabled() -> bool:
    """True when the autostart file exists and has not been disabled."""
    path = paths.autostart_file()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip().lower() == "x-gnome-autostart-enabled" and value.strip().lower() == "false":
            return False
    return True


def enable() -> Path:
    """Create the autostart file atomically and return its path."""
    path = paths.autostart_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temp.write_text(render_entry(autostart=True), encoding="utf-8")
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except OSError:
            pass
    return path


def disable() -> None:
    """Remove the autostart file if it is there."""
    try:
        paths.autostart_file().unlink()
    except FileNotFoundError:
        pass
