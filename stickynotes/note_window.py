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
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import autostart, cursors  # noqa: E402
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
CORNER_RADIUS = 10      # rounded outer corners of the note
HEADER_HEIGHT = 28      # slim drag bar
BUTTON_SIZE = 24        # header buttons
PALETTE_BUTTON = 20     # one colour swatch button in the inline row
PALETTE_DOT = 16        # the round colour dot inside that button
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
        self._header_menu: Gtk.Menu | None = None
        self._autostart_item: Gtk.CheckMenuItem | None = None
        self._menu_syncing = False
        self._cursor_set: cursors.CursorSet | None = None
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

        # Rounded corners need a real alpha channel.  On a composited screen
        # (GNOME/Wayland with XWayland) the toplevel gets an RGBA visual and
        # its CSS background is transparent, so only the rounded paper shape
        # is painted and the desktop shows through the corners -- no black or
        # square backdrop.  Without a compositor we fall back to an opaque
        # square window so there is never a black hole behind the note.
        self._rgba = False
        screen = self.get_screen() or Gdk.Screen.get_default()
        if screen is not None and screen.is_composited():
            visual = screen.get_rgba_visual()
            if visual is not None:
                self.set_visual(visual)
                self._rgba = True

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
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("destroy", self._on_destroy)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        self.add_events(
            Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        # Outer event box owns the window's own Gdk window, which gives us
        # the 6 px ring around the content for resize hit-testing.
        ring = Gtk.EventBox()
        ring.set_visible_window(True)
        ring.get_style_context().add_class("note-frame")
        ring.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        ring.connect("button-press-event", self._on_ring_press)
        ring.connect("motion-notify-event", self._on_ring_motion)
        ring.connect("enter-notify-event", self._on_pointer_motion)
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
        frame.pack_start(self._build_color_bar(), False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_shadow_type(Gtk.ShadowType.NONE)
        scroller.get_style_context().add_class("note-scroll")
        scroller.add_events(
            Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        scroller.connect("motion-notify-event", self._on_pointer_motion)
        scroller.connect("enter-notify-event", self._on_pointer_motion)
        scroller.connect("leave-notify-event", self._on_pointer_leave)
        self._scroller = scroller
        frame.pack_start(scroller, True, True, 0)

        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_left_margin(10)
        view.set_right_margin(10)
        view.set_top_margin(8)
        view.set_bottom_margin(10)
        view.set_accepts_tab(False)
        view.get_style_context().add_class("note-text")
        view.add_events(
            Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        view.connect("motion-notify-event", self._on_pointer_motion)
        view.connect("enter-notify-event", self._on_pointer_motion)
        view.connect("leave-notify-event", self._on_pointer_leave)
        view.connect("key-press-event", self._on_key)
        scroller.add(view)
        self.textview = view

        buffer = view.get_buffer()
        self.buffer = buffer
        self._bold_tag = buffer.create_tag("bold", weight=Pango.Weight.BOLD)
        self._underline_tag = buffer.create_tag(
            "underline", underline=Pango.Underline.SINGLE
        )
        self._typing_bold = False
        self._typing_underline = False
        buffer.set_text(self.note.text)
        self._apply_loaded_formatting()
        buffer.place_cursor(buffer.get_end_iter())
        self._sync_typing_state()
        buffer.connect("changed", self._on_text_changed)
        buffer.connect_after("insert-text", self._on_insert_text_after)
        buffer.connect("apply-tag", self._on_format_changed)
        buffer.connect("remove-tag", self._on_format_changed)
        buffer.connect("mark-set", self._on_mark_set)

        # The delete confirmation lives inside the note as a compact bottom
        # bar instead of a modal dialog.  It stays hidden until needed and
        # never consumes space (or the minimum size) while hidden.
        frame.pack_start(self._build_delete_bar(), False, False, 0)
        self._install_palette_click_close()
        self._install_pointer_tracking()

    def _build_header(self) -> Gtk.EventBox:
        header = Gtk.EventBox()
        header.set_visible_window(True)
        header.set_size_request(-1, HEADER_HEIGHT)
        header.get_style_context().add_class("note-header")
        header.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        header.connect("button-press-event", self._on_header_press)
        header.connect("motion-notify-event", self._on_pointer_motion)
        header.connect("enter-notify-event", self._on_pointer_motion)
        header.connect("leave-notify-event", self._on_pointer_leave)
        self._header = header

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        box.set_margin_start(6)
        box.set_margin_end(2)
        header.add(box)
        self._header_box = box

        # The three dots are a real button that opens the header menu;
        # everything else on the header still starts a window move.
        self._menu_btn = self._header_button(
            "view-more-symbolic", "\u22ef", "Menu", self._on_menu_clicked
        )
        self._menu_btn.get_style_context().add_class("note-menu-btn")
        box.pack_start(self._menu_btn, False, False, 0)

        # Empty, expanding drag area between the menu button and the others.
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

    def _build_color_bar(self) -> Gtk.Box:
        """Inline row of six round swatches; hidden until the color button."""
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        bar.set_halign(Gtk.Align.CENTER)
        bar.set_margin_top(4)
        bar.set_margin_bottom(2)
        bar.get_style_context().add_class("color-bar")
        self._color_bar = bar
        self._swatch_buttons: dict[str, Gtk.Button] = {}
        self._swatch_checks: dict[str, Gtk.Image] = {}

        for name in COLORS:
            button = Gtk.Button()
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_size_request(PALETTE_BUTTON, PALETTE_BUTTON)
            button.set_tooltip_text(SCHEMES[name]["label"])
            button.get_style_context().add_class("pal-btn")

            overlay = Gtk.Overlay()
            dot = Gtk.Box()
            dot.set_size_request(PALETTE_DOT, PALETTE_DOT)
            dot.set_halign(Gtk.Align.CENTER)
            dot.set_valign(Gtk.Align.CENTER)
            style = dot.get_style_context()
            style.add_class("swatch")
            style.add_class("pal-swatch")
            style.add_class(f"swatch-{name}")
            overlay.add(dot)

            check = Gtk.Image.new_from_icon_name(
                "object-select-symbolic", Gtk.IconSize.MENU
            )
            check.set_pixel_size(11)
            check.set_halign(Gtk.Align.CENTER)
            check.set_valign(Gtk.Align.CENTER)
            check.get_style_context().add_class("pal-check")
            check.get_style_context().add_class(f"check-{name}")
            check.set_no_show_all(True)
            overlay.add_overlay(check)

            button.add(overlay)
            button.connect("clicked", self._on_swatch_clicked, name)
            bar.pack_start(button, False, False, 0)
            self._swatch_buttons[name] = button
            self._swatch_checks[name] = check

        # Show the children once while the bar itself is still allowed to be
        # shown, then hide the bar and opt it out of the parent's show_all().
        # Opening it later is just bar.show(): a plain show_all() would skip
        # the bar itself because of no_show_all and also re-reveal all ticks.
        bar.show_all()
        bar.hide()
        bar.set_no_show_all(True)
        self._sync_swatch_checks()
        return bar

    def _sync_swatch_checks(self) -> None:
        """Show the tick only on the note's current colour swatch."""
        for name, check in self._swatch_checks.items():
            check.set_visible(name == self.note.color)

    def _build_delete_bar(self) -> Gtk.Box:
        """Compact in-note confirmation bar: 'Delete?  Cancel  Delete'."""
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        bar.set_margin_start(4)
        bar.set_margin_end(4)
        bar.set_margin_top(2)
        bar.set_margin_bottom(4)
        bar.get_style_context().add_class("confirm-bar")
        self._delete_bar = bar

        label = Gtk.Label(label="Delete?")
        label.set_xalign(0.0)
        label.set_hexpand(True)
        label.set_valign(Gtk.Align.CENTER)
        label.get_style_context().add_class("confirm-label")
        bar.pack_start(label, True, True, 0)

        cancel = Gtk.Button(label="Cancel")
        cancel.set_relief(Gtk.ReliefStyle.NONE)
        cancel.set_can_focus(False)
        cancel.set_valign(Gtk.Align.CENTER)
        cancel.get_style_context().add_class("confirm-btn")
        cancel.connect("clicked", self._on_cancel_delete_clicked)
        bar.pack_start(cancel, False, False, 0)
        self._cancel_delete_btn = cancel

        confirm = Gtk.Button(label="Delete")
        confirm.set_relief(Gtk.ReliefStyle.NONE)
        confirm.set_can_focus(False)
        confirm.set_valign(Gtk.Align.CENTER)
        style = confirm.get_style_context()
        style.add_class("confirm-btn")
        style.add_class("confirm-delete")
        confirm.connect("clicked", self._on_confirm_delete_clicked)
        bar.pack_start(confirm, False, False, 0)
        self._confirm_delete_btn = confirm

        # Prime children once, hide the bar, and keep window.show_all() from
        # bringing it back; confirm_delete() shows it with bar.show().
        bar.show_all()
        bar.hide()
        bar.set_no_show_all(True)
        return bar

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
        check_rules = "\n".join(
            f"{scope} .pal-check.check-{name} {{ color: {spec['fg']}; }}"
            for name, spec in SCHEMES.items()
        )
        inner_radius = max(0, CORNER_RADIUS - GRIP)
        window_bg = "transparent" if self._rgba else scheme["bg"]
        return f"""
        window{scope} {{
            background-color: {window_bg};
            background-image: none;
            border: none;
            box-shadow: none;
        }}
        {scope} .note-frame {{
            background-color: {scheme['bg']};
            background-image: none;
            border: none;
            box-shadow: none;
            border-radius: {CORNER_RADIUS}px;
        }}
        {scope} .note-header {{
            background-color: {scheme['header']};
            background-image: none;
            border: none;
            box-shadow: none;
            border-top-left-radius: {inner_radius}px;
            border-top-right-radius: {inner_radius}px;
        }}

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
            caret-color: {fg};
            border: none;
        }}
        {scope} .note-text text selection {{ background-color: {SELECTION['bg']}; color: {SELECTION['fg']}; }}

        {scope} .swatch {{ border-radius: 99px; }}
        {scope} .btn-swatch {{ min-width: 14px; min-height: 14px; border-radius: 3px; }}
        {scope} .swatch.btn-swatch {{ border: 1px solid {_rgba(fg, 0.6)}; }}
        {swatch_rules}

        {scope} .color-bar {{ background-color: transparent; }}
        {scope} .pal-btn {{
            padding: 2px;
            min-width: 0;
            min-height: 0;
            background-image: none;
            background-color: transparent;
            border: none;
            border-radius: 99px;
            box-shadow: none;
            -gtk-icon-shadow: none;
        }}
        {scope} .pal-btn:hover {{ background-color: rgba(128,128,128,0.30); }}
        {scope} .pal-swatch {{ min-width: {PALETTE_DOT}px; min-height: {PALETTE_DOT}px; }}
        {scope} .pal-check {{ -gtk-icon-shadow: none; }}
        {check_rules}

        {scope} .confirm-bar {{ background-color: transparent; }}
        {scope} .confirm-label {{ color: {fg}; font-size: 11px; font-weight: 600; }}
        {scope} .confirm-btn {{
            color: {fg};
            background-image: none;
            background-color: {scheme['header']};
            border: 1px solid {scheme['border']};
            border-radius: 6px;
            box-shadow: none;
            padding: 2px 5px;
            min-width: 0;
            min-height: 0;
            font-size: 11px;
            -gtk-icon-shadow: none;
        }}
        {scope} .confirm-btn label {{ font-size: 11px; }}
        {scope} .confirm-btn:hover {{ background-color: {scheme['hover']}; }}
        {scope} .confirm-delete {{
            color: #FFFFFF;
            background-color: #C01C28;
            border-color: #A51D2D;
        }}
        {scope} .confirm-delete:hover {{ background-color: #D6273A; }}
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

    # ------------------------------------------------------------ dragging

    def _on_header_press(self, _widget, event: Gdk.EventButton) -> bool:
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        self._hide_color_bar()
        if event.button == 1:
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
            return True
        return False

    # ---------------------------------------------------------- header menu

    def _build_header_menu(self) -> Gtk.Menu:
        """Header menu: currently the 'Start on login' autostart toggle."""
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

    def _on_menu_clicked(self, button: Gtk.Button) -> None:
        # Built fresh each time so the check mark reflects the file on disk
        # even if the entry was changed outside the app.
        menu = self._build_header_menu()
        if hasattr(menu, "popup_at_widget"):
            menu.popup_at_widget(
                button, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST, None
            )
        else:  # very old GTK 3
            menu.popup(None, None, None, None, 0, Gtk.get_current_event_time())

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
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        self._hide_color_bar()
        if event.button != 1:
            return False
        edge = self._edge_at(event.x, event.y)
        if edge is None:
            return False
        self.begin_resize_drag(
            edge[0], event.button, int(event.x_root), int(event.y_root), event.time
        )
        return True

    def _on_pointer_motion(self, _widget, event) -> bool:
        self._refresh_cursor_for_event(event)
        return False

    def _on_pointer_leave(self, _widget, event) -> bool:
        self._refresh_cursor_for_event(event)
        return False

    def _on_ring_motion(self, _widget, event: Gdk.EventMotion) -> bool:
        self._refresh_cursor_for_event(event)
        return False

    def _on_ring_leave(self, _widget, event) -> bool:
        self._refresh_cursor_for_event(event)
        return False

    def _refresh_cursor_for_event(self, event) -> None:
        rx = getattr(event, "x_root", None) if event is not None else None
        ry = getattr(event, "y_root", None) if event is not None else None
        self._refresh_cursor(rx, ry)

    def _set_pointer_cursor(self, name: str | None) -> None:
        gdk_window = self._ring.get_window()
        if gdk_window is None:
            return
        try:
            cs = self._cursor_set or cursors.cursor_set()
            gdk_window.set_cursor(cs.resize.get(name, cs.arrow) if name else cs.arrow)
        except Exception:
            pass

    # ------------------------------------------------------------ cursors

    def _install_cursors(self) -> bool:
        self._apply_cursors()
        return False

    def _install_pointer_tracking(self) -> None:
        """Update the cursor as the pointer moves over any clickable control."""
        widgets = [
            self,
            self._menu_btn,
            self._new_btn,
            self._color_btn,
            self._pin_btn,
            self._delete_btn,
            *self._swatch_buttons.values(),
            self._cancel_delete_btn,
            self._confirm_delete_btn,
        ]
        for widget in widgets:
            if widget is None:
                continue
            widget.connect("motion-notify-event", self._on_pointer_motion)
            widget.connect("enter-notify-event", self._on_pointer_motion)
            widget.connect("leave-notify-event", self._on_pointer_leave)

    def _pointer_root_position(self):
        try:
            display = self.get_display() or Gdk.Display.get_default()
            if display is None:
                return None
            seat = display.get_default_seat()
            if seat is None:
                return None
            pointer = seat.get_pointer()
            if pointer is None:
                return None
            _screen, x, y = pointer.get_position()
            return float(x), float(y)
        except Exception:
            return None

    def _local_from_root(self, root_x: float, root_y: float):
        gw = self.get_window()
        if gw is None:
            return None
        try:
            ox, oy = gw.get_root_coords(0, 0)
        except Exception:
            try:
                _ok, ox, oy = gw.get_origin()
            except Exception:
                return None
        return root_x - ox, root_y - oy

    def _clickable_controls(self):
        controls = [
            self._menu_btn,
            self._new_btn,
            self._color_btn,
            self._pin_btn,
            self._delete_btn,
        ]
        if self._color_bar.get_visible():
            controls.extend(self._swatch_buttons.values())
        if self._delete_bar.get_visible():
            controls.extend((self._cancel_delete_btn, self._confirm_delete_btn))
        return controls

    def _clickable_at(self, x: float, y: float):
        for control in self._clickable_controls():
            if control is None or not control.get_mapped():
                continue
            coords = control.translate_coordinates(self, 0, 0)
            if not coords:
                continue
            cx, cy = coords[-2], coords[-1]
            alloc = control.get_allocation()
            if cx <= x < cx + alloc.width and cy <= y < cy + alloc.height:
                return control
        return None

    def _refresh_cursor(self, root_x=None, root_y=None) -> None:
        """Pick the theme cursor for the window under the given root point.

        Buttons live in shared GdkWindows (the header and the note frame), so
        the cursor is chosen by hit-testing the controls and applied to the
        owning window; the text view and resize ring keep their own cursors.
        """
        if not self.get_realized():
            return
        try:
            cs = self._cursor_set or cursors.cursor_set()
        except Exception:
            return
        self._cursor_set = cs

        if root_x is None or root_y is None:
            pos = self._pointer_root_position()
            if pos is not None:
                root_x, root_y = pos
        header_cursor = cs.arrow
        ring_cursor = cs.arrow
        if root_x is not None and root_y is not None:
            local = self._local_from_root(float(root_x), float(root_y))
            if local is not None:
                lx, ly = local
                width, height = self.get_size()
                if 0 <= lx < width and 0 <= ly < height:
                    edge = self._edge_at(lx, ly)
                    if edge is not None:
                        ring_cursor = cs.resize.get(edge[1], cs.arrow)
                    else:
                        control = self._clickable_at(lx, ly)
                        if control is not None:
                            if control.get_window() is self._header.get_window():
                                header_cursor = cs.pointer
                            else:
                                ring_cursor = cs.pointer
        for widget, cursor in (
            (self._header, header_cursor),
            (self._ring, ring_cursor),
        ):
            gw = widget.get_window()
            if gw is not None:
                try:
                    gw.set_cursor(cursor)
                except Exception:
                    pass

    def _apply_cursors(self) -> None:
        """Give this note the theme's normal pointer, I-beam and resize cursors.

        The desktop cursor theme is not touched; these standard theme cursors
        are set only on this note's own GdkWindows.
        """
        if not self.get_realized():
            return
        try:
            cs = cursors.cursor_set()
        except Exception:
            return
        self._cursor_set = cs
        win = self.get_window()
        if win is not None:
            win.set_cursor(cs.arrow)
        for widget in (self._ring, self._header, getattr(self, "_scroller", None)):
            if widget is None:
                continue
            gw = widget.get_window()
            if gw is not None:
                gw.set_cursor(cs.arrow)
        text_window = self.textview.get_window(Gtk.TextWindowType.TEXT)
        if text_window is not None:
            text_window.set_cursor(cs.ibeam)

    # -------------------------------------------------------- placement

    def _on_map(self, _widget, _event) -> bool:
        if not self._placed:
            self._placed = True
            GLib.idle_add(self._place_window, 0)
        GLib.idle_add(self._install_cursors)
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

    def _hide_color_bar(self) -> None:
        if self._color_bar.get_visible():
            self._color_bar.hide()
            self._refresh_cursor()

    def _on_color_clicked(self, _button) -> None:
        if self._color_bar.get_visible():
            self._hide_color_bar()
            return
        self._hide_delete_bar()
        self._sync_swatch_checks()
        self._color_bar.show()
        self._refresh_cursor()

    def _on_swatch_clicked(self, _button, name: str) -> None:
        self.set_color(name)
        self._hide_color_bar()

    def _inside_color_control(self, widget) -> bool:
        node = widget
        while node is not None:
            if node is self._color_bar or node is self._color_btn:
                return True
            node = node.get_parent()
        return False

    def _install_palette_click_close(self) -> None:
        """Close the inline color row on any click outside the color controls."""

        def visit(widget):
            yield widget
            if isinstance(widget, Gtk.Container):
                for child in widget.get_children():
                    yield from visit(child)

        for widget in visit(self):
            if self._inside_color_control(widget):
                continue
            widget.connect("button-press-event", self._on_outside_color_press)

    def _on_outside_color_press(self, _widget, _event) -> bool:
        self._hide_color_bar()
        return False

    def _on_focus_out(self, _widget, _event) -> bool:
        self._hide_color_bar()
        return False

    def _on_active_changed(self, *_args) -> None:
        if not self.is_active():
            self._hide_color_bar()

    def set_color(self, color: str) -> None:
        if color not in SCHEMES or color == self.note.color:
            return
        self.note.color = color
        self._sync_swatch_class()
        self._sync_swatch_checks()
        self._apply_style()
        self._apply_cursors()
        self._refresh_cursor()
        self.store.save()

    def _on_pin_toggled(self, button: Gtk.ToggleButton) -> None:
        on_top = button.get_active()
        if on_top == self.note.on_top:
            return
        self.note.on_top = on_top
        self.set_keep_above(on_top)
        self.store.save()

    def _live_text(self) -> str:
        return self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), False
        )

    def _apply_loaded_formatting(self) -> None:
        """Apply saved bold/underline ranges to the freshly loaded buffer."""
        text_length = self.buffer.get_char_count()
        for span in getattr(self.note, "formatting", None) or []:
            if not isinstance(span, dict):
                continue
            try:
                start = int(span.get("start", 0))
                end = int(span.get("end", 0))
            except (TypeError, ValueError):
                continue
            start = max(0, min(start, text_length))
            end = max(start, min(end, text_length))
            if end <= start:
                continue
            if span.get("bold") is True:
                self.buffer.apply_tag(
                    self._bold_tag,
                    self.buffer.get_iter_at_offset(start),
                    self.buffer.get_iter_at_offset(end),
                )
            if span.get("underline") is True:
                self.buffer.apply_tag(
                    self._underline_tag,
                    self.buffer.get_iter_at_offset(start),
                    self.buffer.get_iter_at_offset(end),
                )

    def _formatting_from_buffer(self) -> list[dict[str, object]]:
        """Convert the live buffer tags into non-overlapping persisted ranges."""
        total = self.buffer.get_char_count()
        if total <= 0:
            return []
        ranges: list[dict[str, object]] = []
        run_start = 0
        previous: tuple[bool, bool] | None = None
        for offset in range(total):
            probe = self.buffer.get_iter_at_offset(offset)
            attrs = (
                probe.has_tag(self._bold_tag),
                probe.has_tag(self._underline_tag),
            )
            if attrs == previous:
                continue
            if previous is not None and (previous[0] or previous[1]):
                ranges.append(
                    {
                        "start": run_start,
                        "end": offset,
                        "bold": previous[0],
                        "underline": previous[1],
                    }
                )
            previous = attrs
            run_start = offset
        if previous is not None and (previous[0] or previous[1]):
            ranges.append(
                {
                    "start": run_start,
                    "end": total,
                    "bold": previous[0],
                    "underline": previous[1],
                }
            )
        return ranges

    def _sync_typing_state(self) -> None:
        """Continue the formatting next to the caret for selection-less typing."""
        if not hasattr(self, "_bold_tag"):
            return
        bounds = self.buffer.get_selection_bounds()
        if bounds:
            probe = bounds[0].copy()
        else:
            insert = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            position = insert.get_offset()
            if position > 0:
                probe = self.buffer.get_iter_at_offset(position - 1)
            elif self.buffer.get_char_count() > 0:
                probe = self.buffer.get_iter_at_offset(0)
            else:
                self._typing_bold = False
                self._typing_underline = False
                return
        self._typing_bold = probe.has_tag(self._bold_tag)
        self._typing_underline = probe.has_tag(self._underline_tag)

    def _on_mark_set(self, _buffer, _location, mark) -> None:
        if mark.props.name == "insert":
            self._sync_typing_state()

    def _on_insert_text_after(self, _buffer, location, text, _length) -> None:
        """Apply the pending bold/underline state to newly typed or pasted text."""
        char_count = len(text)
        if char_count <= 0:
            return
        end_offset = location.get_offset()
        start_offset = max(0, end_offset - char_count)
        start = self.buffer.get_iter_at_offset(start_offset)
        end = self.buffer.get_iter_at_offset(end_offset)
        if self._typing_bold:
            self.buffer.apply_tag(self._bold_tag, start, end)
        else:
            self.buffer.remove_tag(self._bold_tag, start, end)
        if self._typing_underline:
            self.buffer.apply_tag(self._underline_tag, start, end)
        else:
            self.buffer.remove_tag(self._underline_tag, start, end)

    def _on_format_changed(self, _buffer, _tag, _start, _end) -> None:
        # Formatting-only edits do not emit TextBuffer::changed.
        self._schedule_save()

    def _toggle_format_tag(self, tag, attr: str) -> None:
        bounds = self.buffer.get_selection_bounds()
        if bounds:
            start, end = bounds
            all_tagged = True
            probe = start.copy()
            while probe.compare(end) < 0:
                if not probe.has_tag(tag):
                    all_tagged = False
                    break
                probe.forward_char()
            if all_tagged:
                self.buffer.remove_tag(tag, start, end)
                new_state = False
            else:
                self.buffer.apply_tag(tag, start, end)
                new_state = True
            if attr == "bold":
                self._typing_bold = new_state
            else:
                self._typing_underline = new_state
            self._schedule_save()
            return
        if attr == "bold":
            self._typing_bold = not self._typing_bold
        else:
            self._typing_underline = not self._typing_underline

    def _toggle_bold(self) -> None:
        self._toggle_format_tag(self._bold_tag, "bold")

    def _toggle_underline(self) -> None:
        self._toggle_format_tag(self._underline_tag, "underline")

    def _delete_now(self) -> None:
        self._hide_delete_bar()
        self._hide_color_bar()
        if self._on_delete is not None:
            self._on_delete(self)

    def _on_delete_clicked(self, _button) -> None:
        # Check the live text, not the debounced/saved copy: a blank note
        # (empty or only whitespace) is removed immediately, no confirm bar.
        if not self._live_text().strip():
            self._delete_now()
            return
        self.confirm_delete()

    def _hide_delete_bar(self) -> None:
        if self._delete_bar.get_visible():
            self._delete_bar.hide()
            self._refresh_cursor()

    def confirm_delete(self) -> None:
        """Show the small in-note 'Delete? Cancel Delete' bar.

        The actual removal stays the app's job and only happens if the
        Delete button is clicked; Cancel or Escape just hides the bar.
        """
        self._hide_color_bar()
        self._delete_bar.show()
        self._refresh_cursor()

    def _on_cancel_delete_clicked(self, _button) -> None:
        self._hide_delete_bar()

    def _on_confirm_delete_clicked(self, _button) -> None:
        self._delete_now()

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
        self.note.text = self._live_text()
        self.note.formatting = self._formatting_from_buffer()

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
        keyval = Gdk.keyval_to_lower(event.keyval)
        if state == 0 and keyval == Gdk.KEY_Escape:
            if self._delete_bar.get_visible():
                self._hide_delete_bar()
                return True
            if self._color_bar.get_visible():
                self._hide_color_bar()
                return True
            return False
        if state != Gdk.ModifierType.CONTROL_MASK:
            return False
        if keyval == Gdk.KEY_b:
            self._toggle_bold()
            return True
        if keyval == Gdk.KEY_u:
            self._toggle_underline()
            return True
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
