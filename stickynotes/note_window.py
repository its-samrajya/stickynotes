"""A single borderless sticky-note window.

Geometry notes (X11 / XWayland only -- see ``__main__.py``):

* The window is undecorated, so there is nothing for a window manager to
  grab.  The slim header calls ``begin_move_drag`` and a 6 px coloured
  ring around the content calls ``begin_resize_drag``; both hand the drag
  to the window manager, which is what gives smooth native moves/resizes.
* ``move()`` only works on X11, which is why the app forces that backend.
  On map we re-apply the saved position and verify it for a few frames so
  a slow window manager cannot leave the note at the default spot.
* Styling is loaded into this window's own style context, so a dark note
  can never bleed colours into other GTK apps.
"""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .storage import DEFAULT_COLOR, MAX_DIMENSION, MIN_HEIGHT, MIN_WIDTH, Note, Store  # noqa: E402

GRIP = 6                # thickness of the resize ring, in pixels
HEADER_HEIGHT = 28      # slim drag bar
SAVE_DELAY_MS = 500     # debounce for text and geometry writes
SETTLE_TRIES = 6        # frames to wait for the WM to honour our position

# Palette.  Phase 1 only uses the default; more entries arrive with colors.
SCHEMES = {
    "yellow": {"bg": "#FBF3A8", "header": "#EDDF85", "fg": "#241F06"},
}

_RESIZE_EDGES = {
    ("l", "t"): (Gdk.WindowEdge.NORTH_WEST, "nw-resize"),
    ("", "t"): (Gdk.WindowEdge.NORTH, "n-resize"),
    ("r", "t"): (Gdk.WindowEdge.NORTH_EAST, "ne-resize"),
    ("l", ""): (Gdk.WindowEdge.WEST, "w-resize"),
    ("r", ""): (Gdk.WindowEdge.EAST, "e-resize"),
    ("l", "b"): (Gdk.WindowEdge.SOUTH_WEST, "sw-resize"),
    ("", "b"): (Gdk.WindowEdge.SOUTH, "s-resize"),
    ("r", "b"): (Gdk.WindowEdge.SOUTH_EAST, "se-resize"),
}

_cursors: dict[str, Gdk.Cursor] = {}


def _cursor(name: str) -> Gdk.Cursor | None:
    cursor = _cursors.get(name)
    if cursor is None:
        cursor = Gdk.Cursor.new_from_name(Gdk.Display.get_default(), name)
        _cursors[name] = cursor
    return cursor


class NoteWindow(Gtk.Window):
    """One note = one top-level window."""

    def __init__(
        self,
        note: Note,
        store: Store,
        application: Gtk.Application,
        on_hide: Callable[["NoteWindow"], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        # A plain Gtk.Window is not tracked by Gtk.Application automatically;
        # without this the app has no windows keeping it alive and exits at once.
        self.set_application(application)
        self.note = note
        self.store = store
        self._on_hide = on_hide
        self._on_quit = on_quit

        self._save_timeout = 0
        self._placed = False   # position has been applied after mapping
        self._settling = True  # ignore geometry events until placement settles

        self.set_title("Sticky Note")
        self.set_decorated(False)
        self.set_resizable(True)
        self.set_position(Gtk.WindowPosition.NONE)
        self.set_size_request(MIN_WIDTH, MIN_HEIGHT)
        self.set_default_size(note.width, note.height)
        try:
            # X11-only, but makes the note identifiable to docks and Alt-Tab.
            self.set_wmclass("stickynotes", "StickyNotes")
        except Exception:
            pass

        self._css = Gtk.CssProvider()
        self._css_installed = False

        self._build_ui()
        self._apply_style()

        self.connect("delete-event", self._on_delete)
        self.connect("configure-event", self._on_configure)
        self.connect("map-event", self._on_map)
        self.connect("key-press-event", self._on_key)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        # Outer event box owns the window's own Gdk window, which gives us
        # the 6 px ring around the content for resize hit-testing.
        ring = Gtk.EventBox()
        ring.set_visible_window(True)
        ring.get_style_context().add_class("note-frame")
        ring.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        ring.connect("button-press-event", self._on_ring_press)
        ring.connect("motion-notify-event", self._on_ring_motion)
        ring.connect("leave-notify-event", self._on_ring_leave)
        self.add(ring)
        self._ring = ring

        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.set_margin_start(GRIP)
        frame.set_margin_end(GRIP)
        frame.set_margin_top(GRIP)
        frame.set_margin_bottom(GRIP)
        ring.add(frame)

        header = Gtk.EventBox()
        header.set_visible_window(True)
        header.set_size_request(-1, HEADER_HEIGHT)
        header.get_style_context().add_class("note-header")
        header.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        header.connect("button-press-event", self._on_header_press)
        self._header = header

        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        header_box.set_margin_start(8)
        header_box.set_margin_end(4)
        header.add(header_box)
        self._header_box = header_box

        grip = Gtk.Label(label="\u00b7\u00b7\u00b7")
        grip.get_style_context().add_class("note-grip")
        grip.set_valign(Gtk.Align.CENTER)
        header_box.pack_start(grip, False, False, 0)

        frame.pack_start(header, False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_shadow_type(Gtk.ShadowType.NONE)
        scroller.get_style_context().add_class("note-scroll")
        frame.pack_start(scroller, True, True, 0)

        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_left_margin(10)
        view.set_right_margin(10)
        view.set_top_margin(8)
        view.set_bottom_margin(10)
        view.set_accepts_tab(False)
        view.get_style_context().add_class("note-text")
        scroller.add(view)
        self.textview = view

        buffer = view.get_buffer()
        buffer.set_text(self.note.text)
        buffer.place_cursor(buffer.get_end_iter())
        buffer.connect("changed", self._on_text_changed)
        self.buffer = buffer

    def _apply_style(self) -> None:
        """Install the palette for this note into the window's own context."""
        scheme = SCHEMES.get(self.note.color, SCHEMES[DEFAULT_COLOR])
        css = f"""
        window {{ background-color: {scheme['bg']}; }}
        .note-frame {{ background-color: {scheme['bg']}; }}
        .note-header {{ background-color: {scheme['header']}; }}
        .note-grip {{ color: {scheme['fg']}; opacity: 0.35; }}
        .note-scroll, .note-scroll viewport {{ background-color: transparent; border: none; }}
        .note-text, .note-text text {{
            background-color: transparent;
            color: {scheme['fg']};
            border: none;
        }}
        """
        self._css.load_from_data(css.encode("utf-8"))
        if not self._css_installed:
            self.get_style_context().add_provider(
                self._css, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )
            self._css_installed = True

    # ------------------------------------------------------------ dragging

    def _on_header_press(self, _widget, event: Gdk.EventButton) -> bool:
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        return False

    def _edge_at(self, x: float, y: float):
        width, height = self.get_size()
        horiz = "l" if x < GRIP else ("r" if x >= width - GRIP else "")
        vert = "t" if y < GRIP else ("b" if y >= height - GRIP else "")
        return _RESIZE_EDGES.get((horiz, vert))

    def _on_ring_press(self, _widget, event: Gdk.EventButton) -> bool:
        if event.button != 1 or event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        edge = self._edge_at(event.x, event.y)
        if edge is None:
            return False
        self.begin_resize_drag(
            edge[0], event.button, int(event.x_root), int(event.y_root), event.time
        )
        return True

    def _on_ring_motion(self, _widget, event: Gdk.EventMotion) -> bool:
        edge = self._edge_at(event.x, event.y)
        self._set_pointer_cursor(edge[1] if edge else None)
        return False

    def _on_ring_leave(self, _widget, _event) -> bool:
        self._set_pointer_cursor(None)
        return False

    def _set_pointer_cursor(self, name: str | None) -> None:
        gdk_window = self._ring.get_window()
        if gdk_window is None:
            return
        try:
            gdk_window.set_cursor(_cursor(name) if name else None)
        except Exception:
            pass

    # -------------------------------------------------------- placement

    def _on_map(self, _widget, _event) -> bool:
        if not self._placed:
            self._placed = True
            GLib.idle_add(self._place_window, 0)
        return False

    def _place_window(self, attempt: int) -> bool:
        if not self.get_mapped():
            return False
        x, y = self._initial_position()
        self.resize(self.note.width, self.note.height)
        self.move(x, y)
        GLib.timeout_add(60, self._verify_position, attempt + 1, x, y, 0)
        return False

    def _verify_position(self, step: int, x: int, y: int, tries: int) -> bool:
        if not self.get_mapped():
            self._settling = False
            return False
        if self.get_position() == (x, y) or tries >= SETTLE_TRIES:
            self._settling = False
            return False
        self.move(x, y)
        GLib.timeout_add(60, self._verify_position, step, x, y, tries + 1)
        return False

    def _initial_position(self) -> tuple[int, int]:
        """Saved position, or a sensible on-screen spot if that is off-screen."""
        x, y = self.note.x, self.note.y
        display = self.get_display() or Gdk.Display.get_default()
        if display is None or display.get_n_monitors() == 0:
            return x, y
        width, height = self.note.width, self.note.height
        keep = 48  # how many pixels must stay visible on a monitor
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index).get_geometry()
            if (
                x + width - keep > monitor.x
                and x + keep < monitor.x + monitor.width
                and y + height - keep > monitor.y
                and y + HEADER_HEIGHT < monitor.y + monitor.height
            ):
                return x, y
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        geometry = monitor.get_geometry()
        return (
            geometry.x + max(0, (geometry.width - width) // 2),
            geometry.y + max(0, (geometry.height - height) // 3),
        )

    # ----------------------------------------------------------- auto-save

    def _on_text_changed(self, _buffer) -> None:
        self._schedule_save()

    def _on_configure(self, _widget, _event) -> bool:
        if self._settling:
            return False
        x, y = self.get_position()
        width, height = self.get_size()
        if not (MIN_WIDTH <= width <= MAX_DIMENSION and MIN_HEIGHT <= height <= MAX_DIMENSION):
            return False
        changed = (x, y) != (self.note.x, self.note.y)
        if changed:
            self.note.x, self.note.y = x, y
        if (width, height) != (self.note.width, self.note.height):
            self.note.width, self.note.height = width, height
            changed = True
        if changed:
            self._schedule_save()
        return False

    def _schedule_save(self) -> None:
        if self._save_timeout:
            GLib.source_remove(self._save_timeout)
        self._save_timeout = GLib.timeout_add(SAVE_DELAY_MS, self._save_timeout_fired)

    def _save_timeout_fired(self) -> bool:
        self._save_timeout = 0
        self._sync_from_ui()
        self.store.save()
        return False

    def _sync_from_ui(self) -> None:
        self.note.text = self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), False
        )

    def flush(self) -> None:
        """Write pending changes right now.

        Called on hide, quit, shutdown and termination signals, so it must
        not depend on the debounce timer having fired: text comes straight
        from the buffer and geometry straight from the live window.
        """
        if self._save_timeout:
            GLib.source_remove(self._save_timeout)
            self._save_timeout = 0
        self._sync_from_ui()
        self._sync_geometry_from_ui()
        self.store.save()

    def _sync_geometry_from_ui(self) -> None:
        # Skip while the saved position is still being applied after map,
        # and while unmapped (geometry is meaningless then; the model was
        # already kept current by configure-event while visible).
        if self._settling or not self.get_mapped():
            return
        x, y = self.get_position()
        width, height = self.get_size()
        if MIN_WIDTH <= width <= MAX_DIMENSION and MIN_HEIGHT <= height <= MAX_DIMENSION:
            self.note.x, self.note.y = x, y
            self.note.width, self.note.height = width, height

    # --------------------------------------------------------- lifecycle

    def _on_key(self, _widget, event: Gdk.EventKey) -> bool:
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        if state != Gdk.ModifierType.CONTROL_MASK:
            return False
        keyval = Gdk.keyval_to_lower(event.keyval)
        if keyval == Gdk.KEY_w:
            self.request_hide()
            return True
        if keyval == Gdk.KEY_q and self._on_quit is not None:
            self._on_quit()
            return True
        return False

    def _on_delete(self, _widget, _event) -> bool:
        # Closing hides; it never deletes the note.
        self.request_hide()
        return True

    def request_hide(self) -> None:
        self.flush()
        self.hide()
        if self._on_hide is not None:
            self._on_hide(self)
