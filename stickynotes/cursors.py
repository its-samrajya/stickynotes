"""Standard pointer cursors for note windows.

The desktop cursor theme is deliberately left alone.  Notes use the theme's
regular arrow, hand/pointer, text I-beam and edge-resize cursors (normal size,
scaled by GTK for HiDPI), set only on the note's own GdkWindows.  The text
insertion caret is styled separately in CSS so it stays readable on every
note color.
"""

from __future__ import annotations

from dataclasses import dataclass

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk  # noqa: E402


@dataclass(frozen=True)
class CursorSet:
    arrow: Gdk.Cursor
    ibeam: Gdk.Cursor
    pointer: Gdk.Cursor
    resize: dict[str, Gdk.Cursor]


_RESIZE_NAMES = (
    "e-resize",
    "w-resize",
    "n-resize",
    "s-resize",
    "se-resize",
    "nw-resize",
    "ne-resize",
    "sw-resize",
)

_FALLBACKS = {
    "default": Gdk.CursorType.LEFT_PTR,
    "text": Gdk.CursorType.XTERM,
}


def _named(display: Gdk.Display, name: str) -> Gdk.Cursor | None:
    cursor = Gdk.Cursor.new_from_name(display, name)
    if cursor is not None:
        return cursor
    fallback = _FALLBACKS.get(name)
    if fallback is not None:
        return Gdk.Cursor.new_for_display(display, fallback)
    arrow = Gdk.Cursor.new_from_name(display, "default")
    if arrow is not None:
        return arrow
    return Gdk.Cursor.new_for_display(display, Gdk.CursorType.LEFT_PTR)


def _pointer(display: Gdk.Display) -> Gdk.Cursor:
    """The desktop theme's hand/pointer cursor (for clickable controls)."""
    for name in ("pointer", "hand2", "hand"):
        cursor = Gdk.Cursor.new_from_name(display, name)
        if cursor is not None:
            return cursor
    return Gdk.Cursor.new_for_display(display, Gdk.CursorType.HAND2)


_cache: dict[str, CursorSet] = {}


def cursor_set() -> CursorSet:
    """Cached normal-size theme arrow, pointer, I-beam and resize cursors."""
    display = Gdk.Display.get_default()
    key = display.get_name() or f"display-{id(display)}"
    cached = _cache.get(key)
    if cached is not None:
        return cached
    arrow = _named(display, "default")
    ibeam = _named(display, "text")
    pointer = _pointer(display)
    resize = {name: _named(display, name) for name in _RESIZE_NAMES}
    created = CursorSet(arrow=arrow, ibeam=ibeam, pointer=pointer, resize=resize)
    _cache[key] = created
    return created


def reset_cache() -> None:
    """Forget cached cursors (used by tests when the display changes)."""
    _cache.clear()
