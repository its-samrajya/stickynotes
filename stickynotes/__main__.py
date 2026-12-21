"""Entry point for ``python3 -m stickynotes``.

The X11 backend must be selected *before* GTK is imported: GTK picks its
backend once, at first import/initialisation.  Under Wayland an application
is not allowed to know or set its own window position, so notes could not be
restored where you left them.  XWayland is always available on GNOME/Wayland
sessions, so forcing ``x11`` keeps position restore working there too.
"""

import os
import sys

os.environ["GDK_BACKEND"] = "x11"

from .app import main  # noqa: E402  (import must come after the env change)

if __name__ == "__main__":
    sys.exit(main(sys.argv))
