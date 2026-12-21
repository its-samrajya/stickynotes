"""Application lifecycle: single instance, window registry, clean shutdown.

``Gtk.Application`` gives us the single-instance rule for free: it owns a
D-Bus name derived from ``APP_ID``, so a second launch hands its request to
the running process (which shows every note, including hidden ones) and
exits immediately.

Quit policy: notes are only ever hidden, never destroyed, so closing a note
or quitting the app cannot lose data.  The one deliberate exception is
Delete in a note's header: a blank note is removed immediately, while a note
with text asks first.  When no note is visible
anymore the process exits instead of lingering invisibly; the next launch
reads everything back from disk.
"""

from __future__ import annotations

import signal
import sys

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .note_window import NoteWindow  # noqa: E402
from .storage import (  # noqa: E402
    CASCADE_STEP,
    DEFAULT_WIDTH,
    DEFAULT_X,
    DEFAULT_Y,
    Note,
    Store,
)

# Deliberately unique: the snap "stickynotes-dabobroto" is already installed
# on this machine, and a distinct id keeps D-Bus single-instance handling and
# desktop integration from ever mixing the two apps up.
APP_ID = "io.github.samrajya.StickyNotes"


class StickyNotesApp(Gtk.Application):
    def __init__(self, store: Store) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.store = store
        self._windows: dict[str, NoteWindow] = {}
        self._warned = False
        self._quitting = False

    # ------------------------------------------------------------- vfuncs

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self._install_signal_handlers()

    def do_activate(self) -> None:
        if not self._windows:
            self._create_windows()
        self._show_all_notes()

    def do_shutdown(self) -> None:
        self.persist_all()
        Gtk.Application.do_shutdown(self)

    # ------------------------------------------------------------- signals

    def _install_signal_handlers(self) -> None:
        """Flush pending text and geometry when the process is asked to die.

        Logout and shutdown on GNOME do not close windows politely: the
        session sends SIGTERM (and SIGHUP to session children).  A plain
        SIGTERM would kill Python between the 500 ms debounce ticks and
        lose the last keystrokes or drag, so route the usual termination
        signals through the GLib main loop and save there.
        """
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signum, self._on_terminate, signum)

    def _on_terminate(self, signum: int) -> bool:
        # Persist first; a second signal should kill at once.
        signal.signal(signum, signal.SIG_DFL)
        self._quitting = True
        self.persist_all()
        self.quit()
        return GLib.SOURCE_REMOVE

    def persist_all(self) -> None:
        """Flush every window (text + live geometry) and write notes.json."""
        for window in list(self._windows.values()):
            window.flush()
        self.store.save()

    # ------------------------------------------------------------ windows

    def _create_windows(self) -> None:
        if not self.store.notes:
            self.store.new_note()  # first run: exactly one blank note
        for note in list(self.store.notes):
            self._open(note)
        self.store.save()
        if self.store.warning and not self._warned:
            self._warned = True
            GLib.idle_add(self._show_load_warning, self.store.warning)

    def _open(self, note: Note) -> NoteWindow:
        window = NoteWindow(
            note,
            self.store,
            application=self,
            on_hide=self._on_note_hidden,
            on_quit=self.quit_application,
            on_new=self._on_new_requested,
            on_delete=self._on_delete_requested,
        )
        window.connect("destroy", self._on_window_destroyed, note.id)
        self._windows[note.id] = window
        return window

    def _show_window(self, window: NoteWindow) -> None:
        window.show_all()
        window.present()

    def _show_all_notes(self) -> None:
        # Also brings back notes hidden with Ctrl+W / the close button.
        for window in self._windows.values():
            self._show_window(window)

    def _on_window_destroyed(self, _window, note_id: str) -> None:
        self._windows.pop(note_id, None)

    # -------------------------------------------------------- new / delete

    def _on_new_requested(self, window: NoteWindow) -> None:
        self.new_note(window)

    def new_note(self, from_window: NoteWindow | None = None) -> NoteWindow:
        base = from_window.note if from_window is not None else None
        x, y = self._cascade_position(base)
        note = self.store.new_note(x=x, y=y)
        window = self._open(note)
        self._show_window(window)
        self.store.save()
        return window

    def _cascade_position(self, base: Note | None) -> tuple[int, int]:
        """Slightly down-right of the note that asked for it, wrapped on-screen."""
        if base is None:
            return DEFAULT_X, DEFAULT_Y
        x = base.x + CASCADE_STEP
        y = base.y + CASCADE_STEP
        display = Gdk.Display.get_default()
        if display is None or display.get_n_monitors() == 0:
            return x, y
        monitor = display.get_monitor_at_point(base.x + DEFAULT_WIDTH // 2, base.y + 20)
        if monitor is None:
            monitor = display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        if (
            x < area.x
            or y < area.y
            or x + 80 > area.x + area.width
            or y + 40 > area.y + area.height
        ):
            # Wrap back to the top-left of the same monitor instead of
            # spawning the new note off-screen or on another display.
            x = area.x + 64
            y = area.y + 64
        return x, y

    def _on_delete_requested(self, window: NoteWindow) -> None:
        self._delete_note(window)

    def _delete_note(self, window: NoteWindow) -> None:
        note = window.note
        self._windows.pop(note.id, None)
        self.store.remove(note.id)
        if not self.store.notes:
            # Deleting the last note leaves one fresh blank note, created
            # before the old window goes away so the app never has zero windows.
            replacement = self.store.new_note(x=note.x, y=note.y)
            self._show_window(self._open(replacement))
        window.destroy()
        self.store.save()
        self._quit_if_nothing_visible()

    # --------------------------------------------------------- lifecycle

    def _on_note_hidden(self, _window: NoteWindow) -> None:
        self._quit_if_nothing_visible()

    def _quit_if_nothing_visible(self) -> None:
        if self._quitting:
            return
        if any(window.get_visible() for window in self._windows.values()):
            return
        self._quitting = True
        GLib.idle_add(self._quit_idle)

    def _quit_idle(self) -> bool:
        self.persist_all()
        self.quit()
        return False

    def quit_application(self) -> None:
        self._quitting = True
        self.persist_all()
        self.quit()

    # ------------------------------------------------------------ dialogs

    def _show_load_warning(self, message: str) -> bool:
        parent = next(iter(self._windows.values()), None)
        dialog = Gtk.MessageDialog(
            transient_for=parent,
            modal=False,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK,
            text="Your notes file could not be read",
        )
        dialog.format_secondary_text(message)
        dialog.connect("response", lambda dlg, _resp: dlg.destroy())
        dialog.show()
        return False


def main(argv: list[str] | None = None) -> int:
    GLib.set_prgname("stickynotes")
    GLib.set_application_name("Sticky Notes")
    store = Store()
    store.load()
    app = StickyNotesApp(store)
    return app.run(argv if argv is not None else sys.argv)
