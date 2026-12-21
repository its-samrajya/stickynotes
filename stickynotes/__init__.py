"""Sticky Notes: a tiny GTK3 note app for Ubuntu.

This package is imported by ``python3 -m stickynotes``.  Nothing in here
touches GTK, so the entry point can still set ``GDK_BACKEND`` before the
first GTK import.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
