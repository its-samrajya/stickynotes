# Sticky Notes

Lightweight sticky notes for Debian-based Linux that reopen right where you left them. Python 3 + GTK 3 only (PyGObject), no Electron, no pip, no virtualenv.

Tested on Ubuntu with GNOME. Other Debian-based distros are untested.

Each note is a small borderless window: drag the slim header to move, drag the
edge to resize, type in the body. Text, bold/underline formatting, position,
size, color and always-on-top state are saved automatically.

## Requirements

- `python3`
- `python3-gi` (PyGObject)
- `gir1.2-gtk-3.0` (GTK 3)
- XWayland on Wayland sessions (needed for window-position restore)

On Ubuntu these are usually preinstalled. `install.sh` checks them and asks
before installing anything with `sudo apt-get`.

## Install

```bash
git clone https://github.com/its-samrajya/stickynotes.git
cd stickynotes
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

| Action                  | How                                                                                                |
| ----------------------- | -------------------------------------------------------------------------------------------------- |
| Move / resize           | Drag the header (anywhere except a button) / drag any edge                                         |
| New note                | `Ctrl+N`                                                                                           |
| Change color            | Rounded-square color button in the header opens a single inline row of 6 round swatches            |
| Bold                    | `Ctrl+B` toggles bold on the selected text, or on what you type next when nothing is selected      |
| Underline               | `Ctrl+U` toggles underline on the selected text, or on what you type next when nothing is selected |
| Always on top           | Pin button                                                                                         |
| Open menu               | Three-dot button at the left of the header                                                         |
| Hide this note          | `Ctrl+W` — the note is kept, not deleted                                                           |
| Show hidden notes again | Run it again from the app grid or launcher                                                         |
| Quit everything         | `Ctrl+Q`                                                                                           |

### Start on login

Open the three-dot menu in the header and tick **Start on login**. This writes
`~/.config/autostart/stickynotes.desktop`; unticking removes it. Nothing else
in `~/.config/autostart/` is touched. If the app is installed, the entry runs
the installed copy; from the source tree it runs `./bin/stickynotes`.

Autostart takes effect at the next login. `uninstall.sh` removes the entry too.

## Where your data lives

| What                                    | Where                                                                                                                                    |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| Notes                                   | `~/.local/share/stickynotes/notes.json`                                                                                                  |
| Pre-upgrade backup                      | `notes.json.bak` next to it (created once before the first formatting-aware save; a timestamped name is used if a backup already exists) |
| Corrupt-file backup                     | `notes.json.corrupt-<timestamp>` next to it                                                                                              |
| Installed app                           | `~/.local/share/stickynotes-app`                                                                                                         |
| Menu entry                              | `~/.local/share/applications/stickynotes.desktop`                                                                                        |
| Autostart (menu toggle or `install.sh`) | `~/.config/autostart/stickynotes.desktop`                                                                                                |

Saves are atomic (temp file + rename), so a crash leaves either the old or
the new file, never a torn one. A corrupt file is moved aside, never
overwritten. Each note keeps its plain `text` field unchanged and stores
bold/underline as separate character ranges (`formatting`: `start`, `end`,
`bold`, `underline`). Older files without `formatting` load unchanged, and the
original file is backed up before the first save in the new format. Text,
formatting and geometry are written 500 ms after you stop typing or moving;
color and pin state are written immediately.

## Logout and shutdown

On logout or shutdown, pending text and geometry are saved before the app
exits. The app handles `SIGTERM`, `SIGINT` and `SIGHUP` so recent edits are not
lost.

## Uninstall

```bash
./uninstall.sh
```

Removes `~/.local/share/stickynotes-app`, the menu entry, the icon and the
autostart entry. **Your notes in `~/.local/share/stickynotes/` are kept.**
Quit a running instance with `Ctrl+Q` before uninstalling so the old copy is
not left in memory. Delete the notes directory by hand if you want them gone too.
