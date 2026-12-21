# Sticky Notes

A lightweight sticky-notes app for Ubuntu/GNOME. Python 3 + GTK 3 only (PyGObject),
no Electron, no pip, no virtualenv.

Each note is a small borderless window: drag the slim header to move, drag the
edge to resize, type in the body. Text, bold/underline formatting, position,
size, color and always-on-top state are saved automatically.

## Requirements

- `python3`
- `python3-gi` (PyGObject)
- `gir1.2-gtk-3.0` (GTK 3)

On Ubuntu these are usually preinstalled. `install.sh` checks them and asks
before installing anything with `sudo apt-get`.

## Install

```bash
./install.sh
```

The script:

1. checks the apt dependencies and asks before using `sudo` to install any
   that are missing (default answer is No),
2. copies the app to `~/.local/share/stickynotes-app`,
3. adds a **Sticky Notes** menu entry to your app grid,
4. enables autostart via `~/.config/autostart/stickynotes.desktop`.

Your notes live in `~/.local/share/stickynotes/notes.json` and are never
touched by install or uninstall.

Launch it from your app grid or with:

```bash
~/.local/share/stickynotes-app/bin/stickynotes
```

You can also run straight from the source tree without installing:

```bash
./bin/stickynotes
```

## Using notes

| Action | How |
| --- | --- |
| Move / resize | Drag the header (anywhere except a button) / drag any edge |
| New note | `+` button or `Ctrl+N` |
| Change color | Rounded-square color button in the header opens a single inline row of 6 round swatches; the tick marks the current color. The row closes after picking a color, clicking anywhere else in the note, pressing `Esc`, or switching to another window |
| Bold | `Ctrl+B` toggles bold on the selected text, or on what you type next when nothing is selected |
| Underline | `Ctrl+U` toggles underline on the selected text, or on what you type next when nothing is selected |
| Always on top | Pin button |
| Delete note | Trash button deletes an empty note (or one containing only spaces/newlines) immediately; if it has text, shows an inline `Delete?` bar at the bottom — click `Delete` to remove, or `Cancel` / `Esc` to keep it |
| Open menu | Right-click the header |
| Hide this note | `Ctrl+W` or close (`Alt+F4`) — the note is kept, not deleted |
| Hide all notes | `Ctrl+W` on each; when none are visible the app exits |
| Show hidden notes again | Run it again from the app grid or launcher |
| Quit everything | `Ctrl+Q` |

Notes have rounded corners and sit on the desktop with transparent corners.
Notes use the normal-size arrow, hand/pointer, I-beam and edge-resize cursors
from your desktop theme (no cursor theme changes, no oversized cursors). The
pointer shows a hand over header buttons, color swatches and the delete-bar
buttons, while the text, resize and empty-header areas keep their own cursors.
The text insertion caret is dark on light notes and light on the dark note.

Notes reappear on the next launch — including any you hid with `Ctrl+W`.
Deleting the last note leaves a fresh blank one in its place.

### Start on login

Right-click the header and tick **Start on login**. This writes
`~/.config/autostart/stickynotes.desktop`; unticking removes it. Nothing else
in `~/.config/autostart/` is touched. If the app is installed, the entry runs
the installed copy; from the source tree it runs `./bin/stickynotes`.

Autostart takes effect at the next login. `uninstall.sh` removes the entry too.

## Where your data lives

| What | Where |
| --- | --- |
| Notes | `~/.local/share/stickynotes/notes.json` |
| Pre-upgrade backup | `notes.json.bak` next to it (created once before the first formatting-aware save; a timestamped name is used if a backup already exists) |
| Corrupt-file backup | `notes.json.corrupt-<timestamp>` next to it |
| Installed app | `~/.local/share/stickynotes-app` |
| Menu entry | `~/.local/share/applications/stickynotes.desktop` |
| Autostart toggled from the menu | `~/.config/autostart/stickynotes.desktop` |
| Autostart created by `install.sh` | same file |

Saves are atomic (temp file + rename), so a crash leaves either the old or
the new file, never a torn one. A corrupt file is moved aside, never
overwritten. Each note keeps its plain `text` field unchanged and stores
bold/underline as separate character ranges (`formatting`: `start`, `end`,
`bold`, `underline`). Older files without `formatting` load unchanged, and the
original file is backed up before the first save in the new format. Text,
formatting and geometry are written 500 ms after you stop typing or moving;
color and pin state are written immediately.

Set `STICKYNOTES_DATA_DIR=/some/temp/dir` to run against a throw-away data
directory (handy for tests; never touches your real notes). `XDG_DATA_HOME`
and `XDG_CONFIG_HOME` are honoured as usual.

## Logout and shutdown

On GNOME logout/shutdown the session kills the app with `SIGTERM` (the user
session's `app-gnome-*.scope` units have `KillSignal=15`), not by closing
windows. The app handles `SIGTERM`, `SIGINT` and `SIGHUP` through the GLib main
loop: it flushes the text buffer and live window geometry to disk, exits
cleanly, and writes the same `notes.json` it would on `Ctrl+Q`.

This was verified on this machine by checking `journalctl` for the logout
events (systemd stopped the `app-gnome-*.scopes` at logout) and by reproducing
the mechanism: running the app inside a `systemd-run --user --scope` unit and
stopping the scope 150 ms after typing/moving still saved the pending keystrokes
and position. See `stickynotes/app.py` (`_install_signal_handlers`).

## Uninstall

```bash
./uninstall.sh
```

Removes `~/.local/share/stickynotes-app`, the menu entry, the icon and the
autostart entry. **Your notes in `~/.local/share/stickynotes/` are kept.**
Quit a running instance with `Ctrl+Q` before uninstalling so the old copy is
not left in memory. Delete the notes directory by hand if you want them gone too.

## Source layout

```
bin/stickynotes       launcher (forces the X11 backend for position restore)
stickynotes/
  app.py              Gtk.Application: single instance, signals, new/delete, quit policy
  note_window.py      one borderless rounded note window, formatting, colors, bars
  cursors.py          normal-size theme arrow / pointer / I-beam / resize cursors
  storage.py          Note model + atomic JSON store, formatting ranges, backups
  autostart.py        ~/.config/autostart/stickynotes.desktop enable/disable
  paths.py            XDG paths and STICKYNOTES_DATA_DIR override
data/                 app icon
install.sh            per-user installer
uninstall.sh          per-user uninstaller (keeps notes)
```
