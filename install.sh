#!/usr/bin/env bash
# Install Sticky Notes for the current user.
#
#   * checks the two apt dependencies (python3-gi and gir1.2-gtk-3.0, plus
#     python3 itself) and asks before running sudo to install anything
#   * copies the app to ~/.local/share/stickynotes-app
#   * adds a menu entry in ~/.local/share/applications
#   * enables autostart in ~/.config/autostart
#
# It never touches your notes (~/.local/share/stickynotes).
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
INSTALL_DIR="$DATA_HOME/stickynotes-app"
APPLICATIONS_DIR="$DATA_HOME/applications"
DESKTOP_FILE="$APPLICATIONS_DIR/stickynotes.desktop"
ICON_ID="io.github.samrajya.StickyNotes"
ICON_SOURCE="$ROOT/data/$ICON_ID.svg"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
ICON_DEST="$ICON_DIR/$ICON_ID.svg"
AUTOSTART_FILE="$CONFIG_HOME/autostart/stickynotes.desktop"

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------- dependencies
REQUIRED_PACKAGES=(python3 python3-gi gir1.2-gtk-3.0)
missing=()
if command -v dpkg-query >/dev/null 2>&1; then
    for pkg in "${REQUIRED_PACKAGES[@]}"; do
        status="$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)"
        [[ "$status" == "install ok installed" ]] || missing+=("$pkg")
    done
else
    # Not a dpkg system: probe the imports directly instead.
    if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' >/dev/null 2>&1; then
        missing+=("${REQUIRED_PACKAGES[@]}")
    fi
fi

if ((${#missing[@]} > 0)); then
    say "Missing required packages: ${missing[*]}"
    say "On Ubuntu these come from apt: python3, python3-gi, gir1.2-gtk-3.0."
    if ! command -v apt-get >/dev/null 2>&1; then
        die "apt-get was not found; install ${missing[*]} with your package manager and re-run."
    fi
    read -r -p "Install the missing packages now with sudo apt-get? [y/N] " reply || reply=""
    case "${reply,,}" in
        y | yes)
            if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
                apt-get install -y "${missing[@]}"
            else
                sudo apt-get install -y "${missing[@]}"
            fi
            ;;
        *)
            die "Aborted. Install ${missing[*]} and re-run ./install.sh."
            ;;
    esac
fi

python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk, Gdk' \
    || die "PyGObject / GTK 3 is still not importable; install python3-gi and gir1.2-gtk-3.0."

# ------------------------------------------------------------ install files
[[ -f "$ROOT/bin/stickynotes" && -d "$ROOT/stickynotes" ]] \
    || die "run this script from the Sticky Notes source directory."
[[ -f "$ICON_SOURCE" ]] || die "missing icon file: $ICON_SOURCE"

say "Installing application to $INSTALL_DIR ..."
mkdir -p "$DATA_HOME"
STAGE="$(mktemp -d "$DATA_HOME/.stickynotes-app.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/bin" "$STAGE/stickynotes" "$STAGE/data"
install -m 0755 "$ROOT/bin/stickynotes" "$STAGE/bin/stickynotes"
install -m 0644 "$ROOT"/stickynotes/*.py "$STAGE/stickynotes/"
install -m 0644 "$ICON_SOURCE" "$STAGE/data/$ICON_ID.svg"
if [[ -f "$ROOT/README.md" ]]; then
    install -m 0644 "$ROOT/README.md" "$STAGE/README.md"
fi
# Swap the finished copy into place (same filesystem, so rename is atomic).
rm -rf "$INSTALL_DIR"
mv "$STAGE" "$INSTALL_DIR"
trap - EXIT

say "Adding menu entry $DESKTOP_FILE ..."
mkdir -p "$APPLICATIONS_DIR" "$ICON_DIR"
install -m 0644 "$ICON_SOURCE" "$ICON_DEST"
DESKTOP_TMP="$(mktemp "$APPLICATIONS_DIR/.stickynotes.desktop.XXXXXX")"
cat >"$DESKTOP_TMP" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Sticky Notes
Comment=Lightweight sticky notes for the desktop
Exec="$INSTALL_DIR/bin/stickynotes"
Icon=$ICON_DEST
Terminal=false
Categories=Utility;
Keywords=notes;sticky;post-it;memo;
StartupNotify=false
StartupWMClass=stickynotes
EOF
chmod 0644 "$DESKTOP_TMP"
mv -f "$DESKTOP_TMP" "$DESKTOP_FILE"
if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DESKTOP_FILE" || say "warning: desktop-file-validate reported an issue with $DESKTOP_FILE"
fi

say "Enabling autostart in $AUTOSTART_FILE ..."
XDG_DATA_HOME="$DATA_HOME" XDG_CONFIG_HOME="$CONFIG_HOME" PYTHONPATH="$INSTALL_DIR" \
    python3 -c 'from stickynotes import autostart; print("Autostart entry:", autostart.enable())'

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

say ""
say "Sticky Notes is installed."
say "  Application : $INSTALL_DIR"
say "  Menu entry  : Sticky Notes (in your app grid)"
say "  Autostart   : enabled for the next login"
say "  Notes       : $DATA_HOME/stickynotes/notes.json (left untouched)"
say ""
say "Launch it from your app grid or run: $INSTALL_DIR/bin/stickynotes"
say "To remove it again, run: $ROOT/uninstall.sh (your notes are kept)."
