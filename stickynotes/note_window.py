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

import sys
import uuid
from typing import Callable

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import autostart  # noqa: E402
from .storage import (  # noqa: E402
    COLORS,
    DEFAULT_COLOR,
    MAX_DIMENSION,
    MIN_HEIGHT,
    MIN_WIDTH,
    Note,
    Store,
)

GRIP = 6                # thickness of the resize ring, in pixels
HEADER_HEIGHT = 28      # slim drag bar
BUTTON_SIZE = 24        # header buttons
SAVE_DELAY_MS = 500     # debounce for text and geometry writes
SETTLE_TRIES = 6        # frames to wait for the WM to honour our position

# Palette: every colour is defined here once and reused for the note body,
# the header, text, button states and the picker swatches.
SCHEMES: dict[str, dict[str, str]] = {
    "yellow": {
        "label": "Light yellow",
        "bg": "#FBF3A8", "header": "#EFE18A", "fg": "#241F06",
        "hover": "rgba(0,0,0,0.10)", "active": "rgba(0,0,0,0.20)", "border": "#D6C65C",
    },
    "green": {
        "label": "Light green",
        "bg": "#D9F2C0", "header": "#C3E5A3", "fg": "#15260B",
        "hover": "rgba(0,0,0,0.10)", "active": "rgba(0,0,0,0.20)", "border": "#96C273",
    },
    "blue": {
        "label": "Light blue",
        "bg": "#CFE5FB", "header": "#B4D3F3", "fg": "#0C1F36",
        "hover": "rgba(0,0,0,0.10)", "active": "rgba(0,0,0,0.20)", "border": "#88B4E3",
    },
    "pink": {
        "label": "Light pink",
        "bg": "#FBD3E1", "header": "#F3B5CB", "fg": "#33101E",
        "hover": "rgba(0,0,0,0.10)", "active": "rgba(0,0,0,0.20)", "border": "#E08BAC",
    },
    "white": {
        "label": "White",
        "bg": "#FDFDFD", "header": "#ECECEC", "fg": "#1E1E1E",
        "hover": "rgba(0,0,0,0.08)", "active": "rgba(0,0,0,0.16)", "border": "#C4C4C4",
    },
    "dark": {
        "label": "Dark",
        "bg": "#2C2C2E", "header": "#3C3C40", "fg": "#F2F2F4",
        "hover": "rgba(255,255,255,0.12)", "active": "rgba(255,255,255,0.24)", "border": "#74747A",
    },
}
# Selection colours; light notes use a blue that works on all pastels, the
# dark note needs an explicit foreground so selected text stays readable.
SELECTION = {"bg": "#3B82F6", "fg": "#FFFFFF"}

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


def _rgba(hex_color: str, alpha: float) -> str:
    value = hex_color.lstrip("#")
    red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgba({red},{green},{blue},{alpha})"


def _themed_widget(icon_name: str, fallback: str) -> Gtk.Widget:
    """Symbolic icon if the theme has it, otherwise a plain text fallback."""
    theme = Gtk.IconTheme.get_default()
    if theme is not None and theme.has_icon(icon_name):
        return Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
    return Gtk.Label(label=fallback)


class NoteWindow(Gtk.Window):
    """One note = one top-level window."""

    def __init__(
        self,
        note: Note,
        store: Store,
        application: Gtk.Application,
        on_hide: Callable[["NoteWindow"], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        on_new: Callable[["NoteWindow"], None] | None = None,
        on_delete: Callable[["NoteWindow"], None] | None = None,
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        # A plain Gtk.Window is not tracked by Gtk.Application automatically;
        # without this the app has no windows keeping it alive and exits at once.
        self.set_application(application)
        self.note = note
        self.store = store
        self._on_hide = on_hide
        self._on_quit = on_quit
        self._on_new = on_new
        self._on_delete = on_delete

        self._save_timeout = 0
        self._delete_dialog: Gtk.MessageDialog | None = None
        self._header_menu: Gtk.Menu | None = None
        self._autostart_item: Gtk.CheckMenuItem | None = None
        self._menu_syncing = False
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

        # Every selector in this note's stylesheet is prefixed with a class
        # unique to this window.  GTK 3 only cascades a provider added to a
        # widget's style context to that widget itself (not its children),
        # so the provider lives on the screen and is kept from leaking into
        # other notes or apps by this scope class.
        self._scope_class = f"note-scope-{uuid.uuid4().hex[:10]}"
        self.get_style_context().add_class(self._scope_class)
        self._css = Gtk.CssProvider()
        self._css_installed = False

        self._build_ui()
        self._apply_style()
        if self.note.on_top:
            self.set_keep_above(True)

        self.connect("delete-event", self._on_delete_event)
        self.connect("configure-event", self._on_configure)
        self.connect("map-event", self._on_map)
        self.connect("key-press-event", self._on_key)
        self.connect("destroy", self._on_destroy)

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

        frame.pack_start(self._build_header(), False, False, 0)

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

    def _build_header(self) -> Gtk.EventBox:
        header = Gtk.EventBox()
        header.set_visible_window(True)
        header.set_size_request(-1, HEADER_HEIGHT)
        header.get_style_context().add_class("note-header")
        header.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        header.connect("button-press-event", self._on_header_press)
        self._header = header

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        box.set_margin_start(8)
        box.set_margin_end(2)
        header.add(box)
        self._header_box = box

        grip = Gtk.Label(label="\u00b7\u00b7\u00b7")
        grip.get_style_context().add_class("note-grip")
        grip.set_valign(Gtk.Align.CENTER)
        box.pack_start(grip, False, False, 0)

        # Empty, expanding drag area between the grip and the buttons.
        box.pack_start(Gtk.Box(), True, True, 0)

        self._new_btn = self._header_button(
            "list-add-symbolic", "+", "New note (Ctrl+N)", self._on_new_clicked
        )
        box.pack_start(self._new_btn, False, False, 0)

        self._color_btn = self._header_button(
            None, None, "Color", self._on_color_clicked
        )
        self._color_swatch = Gtk.Box()
        self._color_swatch.get_style_context().add_class("swatch")
        self._color_swatch.get_style_context().add_class("btn-swatch")
        self._sync_swatch_class()
        self._color_btn.add(self._color_swatch)
        box.pack_start(self._color_btn, False, False, 0)

        self._color_popover = self._build_color_popover()

        self._pin_btn = Gtk.ToggleButton()
        self._pin_btn.set_relief(Gtk.ReliefStyle.NONE)
        self._pin_btn.set_can_focus(False)
        self._pin_btn.set_size_request(BUTTON_SIZE, BUTTON_SIZE)
        self._pin_btn.set_tooltip_text("Always on top")
        self._pin_btn.get_style_context().add_class("note-btn")
        self._pin_btn.add(_themed_widget("view-pin-symbolic", "Pin"))
        self._pin_btn.set_active(self.note.on_top)  # before connecting, no save
        self._pin_btn.connect("toggled", self._on_pin_toggled)
        box.pack_start(self._pin_btn, False, False, 0)

        self._delete_btn = self._header_button(
            "user-trash-symbolic", "\u2715", "Delete note", self._on_delete_clicked
        )
        box.pack_start(self._delete_btn, False, False, 0)

        return header

    def _header_button(self, icon_name, fallback, tooltip, callback) -> Gtk.Button:
        button = Gtk.Button()
        button.set_relief(Gtk.ReliefStyle.NONE)
        # Never steal keyboard focus from the text view: typing must continue
        # to work right after clicking a header button.
        button.set_can_focus(False)
        button.set_size_request(BUTTON_SIZE, BUTTON_SIZE)
        button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("note-btn")
        if icon_name is not None:
            button.add(_themed_widget(icon_name, fallback))
        button.connect("clicked", callback)
        return button

    def _build_color_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.get_style_context().add_class("note-popover")

        grid = Gtk.Grid()
        grid.set_row_spacing(4)
        grid.set_column_spacing(4)
        grid.set_margin_start(6)
        grid.set_margin_end(6)
        grid.set_margin_top(6)
        grid.set_margin_bottom(6)
        self._swatch_buttons: dict[str, Gtk.Button] = {}
        for index, name in enumerate(COLORS):
            swatch = Gtk.Box()
            swatch.set_size_request(22, 22)
            style = swatch.get_style_context()
            style.add_class("swatch")
            style.add_class("pop-swatch")
            style.add_class(f"swatch-{name}")

            cell = Gtk.Button()
            cell.set_relief(Gtk.ReliefStyle.NONE)
            cell.set_can_focus(False)
            cell.set_tooltip_text(SCHEMES[name]["label"])
            cell.get_style_context().add_class("swatch-btn")
            cell.add(swatch)
            cell.connect("clicked", self._on_swatch_clicked, name)
            self._swatch_buttons[name] = cell
            grid.attach(cell, index % 3, index // 3, 1, 1)

        popover.add(grid)
        return popover

    def _sync_swatch_class(self) -> None:
        context = self._color_swatch.get_style_context()
        for name in COLORS:
            if name != self.note.color:
                context.remove_class(f"swatch-{name}")
        context.add_class(f"swatch-{self.note.color}")

    # --------------------------------------------------------------- style

    def _build_css(self) -> str:
        scheme = SCHEMES.get(self.note.color, SCHEMES[DEFAULT_COLOR])
        fg = scheme["fg"]
        scope = f".{self._scope_class}"
        swatch_rules = "\n".join(
            f"{scope} .swatch-{name} {{ background-color: {spec['bg']}; border: 1px solid {spec['border']}; }}"
            for name, spec in SCHEMES.items()
        )
        return f"""
        window{scope} {{ background-color: {scheme['bg']}; }}
        {scope} .note-frame {{ background-color: {scheme['bg']}; }}
        {scope} .note-header {{ background-color: {scheme['header']}; }}
        {scope} .note-grip {{ color: {fg}; opacity: 0.35; }}

        {scope} .note-btn {{
            color: {fg};
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
            padding: 0;
            min-width: {BUTTON_SIZE}px;
            min-height: {BUTTON_SIZE}px;
            -gtk-icon-shadow: none;
        }}
        {scope} .note-btn:hover {{ background-color: {scheme['hover']}; }}
        {scope} .note-btn:active, {scope} .note-btn:checked {{ background-color: {scheme['active']}; }}

        {scope} .note-scroll, {scope} viewport {{ background-color: transparent; border: none; }}
        {scope} .note-scroll {{
            background-image: none;
            border: none;
            box-shadow: none;
        }}
        {scope} .note-text, {scope} .note-text text {{
            background-color: transparent;
            background-image: none;
            color: {fg};
            border: none;
        }}
        {scope} .note-text text selection {{ background-color: {SELECTION['bg']}; color: {SELECTION['fg']}; }}

        {scope} .swatch {{ border-radius: 99px; }}
        {scope} .btn-swatch {{ min-width: 14px; min-height: 14px; }}
        {scope} .swatch.btn-swatch {{ border: 1px solid {_rgba(fg, 0.6)}; }}
        {scope} .pop-swatch {{ min-width: 22px; min-height: 22px; }}
        {scope} .swatch-btn {{
            padding: 3px;
            min-width: 0;
            min-height: 0;
            background-image: none;
            background-color: transparent;
            border: none;
            box-shadow: none;
        }}
        {scope} .swatch-btn:hover {{ background-color: rgba(128,128,128,0.28); }}
        {swatch_rules}
        """

    def _apply_style(self) -> None:
        """(Re)load this note's scoped stylesheet."""
        self._css.load_from_data(self._build_css().encode("utf-8"))
        if not self._css_installed:
            screen = Gdk.Screen.get_default()
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._css, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )
            self._css_installed = True
            # The popover lives in its own GdkWindow; if it is not a widget
            # descendant of the note it needs the provider on its context too.
            self._color_popover.get_style_context().add_provider(
                self._css, Gtk.STYLE_PROVIDER_PRIORITY_USER
            )

    # ------------------------------------------------------------ dragging

    def _on_header_press(self, _widget, event: Gdk.EventButton) -> bool:
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        if event.button == 1:
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        if event.button == 3:
            self._show_header_menu(event)
            return True
        return False

    # ---------------------------------------------------- header context menu

    def _build_header_menu(self) -> Gtk.Menu:
        """Right-click menu on the header: currently just the autostart toggle."""
        self._menu_syncing = True
        try:
            menu = Gtk.Menu()
            item = Gtk.CheckMenuItem(label="Start on login")
            item.set_active(autostart.is_enabled())
            item.connect("toggled", self._on_autostart_toggled)
            menu.append(item)
            menu.show_all()
            self._header_menu = menu
            self._autostart_item = item
            return menu
        finally:
            self._menu_syncing = False

    def _show_header_menu(self, event: Gdk.EventButton) -> None:
        # Built fresh each time so the check mark reflects the file on disk
        # even if the entry was changed outside the app.
        menu = self._build_header_menu()
        if hasattr(menu, "popup_at_pointer"):
            menu.popup_at_pointer(event)
        else:  # very old GTK 3
            menu.popup(None, None, None, None, event.button, event.time)

    def _on_autostart_toggled(self, item: Gtk.CheckMenuItem) -> None:
        if getattr(self, "_menu_syncing", False):
            return
        wanted = item.get_active()
        try:
            if wanted:
                autostart.enable()
            else:
                autostart.disable()
        except OSError as exc:
            print(f"stickynotes: could not update autostart: {exc}", file=sys.stderr)
            # Put the check mark back without re-entering this handler.
            self._menu_syncing = True
            try:
                item.set_active(not wanted)
            finally:
                self._menu_syncing = False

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

    # -------------------------------------------------------- header actions

    def _on_new_clicked(self, _button) -> None:
        if self._on_new is not None:
            self._on_new(self)

    def _on_color_clicked(self, button) -> None:
        if self._color_popover.get_visible():
            self._color_popover.popdown()
            return
        self._color_popover.set_relative_to(button)
        self._color_popover.show_all()
        self._color_popover.popup()

    def _on_swatch_clicked(self, _button, name: str) -> None:
        self.set_color(name)
        self._color_popover.popdown()

    def set_color(self, color: str) -> None:
        if color not in SCHEMES or color == self.note.color:
            return
        self.note.color = color
        self._sync_swatch_class()
        self._apply_style()
        self.store.save()

    def _on_pin_toggled(self, button: Gtk.ToggleButton) -> None:
        on_top = button.get_active()
        if on_top == self.note.on_top:
            return
        self.note.on_top = on_top
        self.set_keep_above(on_top)
        self.store.save()

    def _on_delete_clicked(self, _button) -> None:
        self.confirm_delete()

    def confirm_delete(self) -> None:
        """Ask before deleting; the actual removal is the app's job."""
        if self._delete_dialog is not None:
            self._delete_dialog.present()
            return
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="Delete this note?",
        )
        dialog.format_secondary_text(
            "Its text will be removed permanently. This cannot be undone."
        )
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        delete_button = dialog.add_button("Delete", Gtk.ResponseType.YES)
        delete_button.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        dialog.connect("response", self._on_delete_response)
        self._delete_dialog = dialog
        dialog.show_all()

    def _on_delete_response(self, dialog: Gtk.MessageDialog, response: int) -> None:
        self._delete_dialog = None
        dialog.destroy()
        if response == Gtk.ResponseType.YES and self._on_delete is not None:
            self._on_delete(self)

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
        if keyval == Gdk.KEY_n and self._on_new is not None:
            self._on_new(self)
            return True
        if keyval == Gdk.KEY_w:
            self.request_hide()
            return True
        if keyval == Gdk.KEY_q and self._on_quit is not None:
            self._on_quit()
            return True
        return False

    def _on_destroy(self, _widget) -> None:
        if self._save_timeout:
            GLib.source_remove(self._save_timeout)
            self._save_timeout = 0
        if self._css_installed:
            screen = Gdk.Screen.get_default()
            if screen is not None:
                Gtk.StyleContext.remove_provider_for_screen(screen, self._css)
            self._css_installed = False

    def _on_delete_event(self, _widget, _event) -> bool:
        # Closing hides; it never deletes the note.
        self.request_hide()
        return True

    def request_hide(self) -> None:
        self.flush()
        self.hide()
        if self._on_hide is not None:
            self._on_hide(self)
