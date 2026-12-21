"""Application lifecycle: single instance, window registry, clean shutdown.

``Gtk.Application`` gives us the single-instance rule for free: it owns a
D-Bus name derived from ``APP_ID``, so a second launch hands its request to
the running process (which shows every note) and exits immediately.

Quit policy: notes are only ever hidden, never destroyed, so closing a note
or quitting the app cannot lose data.  When the last visible note is hidden
the process exits instead of lingering invisibly; the next launch reads
everything back from disk.
"""

from __future__ import annotations

import signal
import sys

import gi

gi.require_version("Gtk", "3.0")

from gi.repository import Gio, GLib, Gtk  # noqa: E402

from .note_window import NoteWindow  # noqa: E402
from .storage import Store  # noqa: E402

APP_ID = "io.github.stickynotes.StickyNotes"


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
        # Notes are already flushed; a second signal should kill at once.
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

    def _open(self, note) -> NoteWindow:
        window = NoteWindow(
            note,
            self.store,
            application=self,
            on_hide=self._on_note_hidden,
            on_quit=self.quit_application,
        )
        window.connect("destroy", self._on_window_destroyed, note.id)
        self._windows[note.id] = window
        return window

    def _on_window_destroyed(self, _window, note_id: str) -> None:
        self._windows.pop(note_id, None)

    def _show_all_notes(self) -> None:
        for window in self._windows.values():
            window.show_all()
            window.present()

    # --------------------------------------------------------- lifecycle

    def _on_note_hidden(self, _window: NoteWindow) -> None:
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
