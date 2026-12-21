#!/usr/bin/env bash
# Remove the Sticky Notes application, its menu entry and its autostart entry.
# Your notes are deliberately kept.
set -euo pipefail

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
INSTALL_DIR="$DATA_HOME/stickynotes-app"
DESKTOP_FILE="$DATA_HOME/applications/stickynotes.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/io.github.samrajya.StickyNotes.svg"
AUTOSTART_FILE="$CONFIG_HOME/autostart/stickynotes.desktop"
NOTES_DIR="${STICKYNOTES_DATA_DIR:-$DATA_HOME/stickynotes}"

say() { printf '%s\n' "$*"; }

removed=0
remove_path() {
    local path="$1" label="$2"
    if [[ -e "$path" || -L "$path" ]]; then
        rm -rf -- "$path"
        say "Removed $label: $path"
        removed=$((removed + 1))
    fi
}

say "Uninstalling Sticky Notes for $HOME ..."
# Autostart first, so a running/uninstalled mix-up cannot bring it back.
remove_path "$AUTOSTART_FILE" "autostart entry"
remove_path "$DESKTOP_FILE" "menu entry"
remove_path "$ICON_FILE" "icon"
remove_path "$INSTALL_DIR" "application"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi

if ((removed == 0)); then
    say "Nothing was installed in the standard locations (already removed?)."
fi
say ""
say "Your notes were kept: $NOTES_DIR"
say "Delete that directory by hand if you also want to remove the notes."
if pgrep -f 'stickynotes-app/bin/stickynotes' >/dev/null 2>&1; then
    say "Note: Sticky Notes is still running; quit it with Ctrl+Q and relaunch to finish."
fi
