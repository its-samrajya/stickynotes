"""Persistence for Sticky Notes.

* One JSON document: ``{"version": 1, "notes": [...]}`` (the top-level keys
  and ``version`` stay unchanged).  Each note keeps its plain ``text``
  unchanged and stores inline formatting separately as character ranges in
  ``formatting``: ``[{"start", "end", "bold", "underline"}, ...]``.  Old
  files without any ``formatting`` field load unchanged with no formatting.
* Before the first save in the new note format, an existing old-format
  ``notes.json`` is copied to ``notes.json.bak`` (or ``notes.json.bak-<time>``
  if a backup already exists) so the pre-upgrade file is never lost.
* Writes are atomic: serialise to a temp file in the same directory,
  fsync it, then ``os.replace()`` over notes.json.  A crash at any point
  leaves either the old complete file or the new complete file.
* A corrupt file is never overwritten or discarded.  It is renamed to
  ``notes.json.corrupt-<timestamp>`` (the original bytes stay untouched)
  and the app starts with an empty list.  If even renaming fails, the
  store becomes read-only so nothing can clobber the damaged file.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .paths import notes_file

SCHEMA_VERSION = 1

COLORS = ("yellow", "green", "blue", "pink", "white", "dark")
DEFAULT_COLOR = "yellow"

DEFAULT_X = 120
DEFAULT_Y = 120
DEFAULT_WIDTH = 280
DEFAULT_HEIGHT = 240
CASCADE_STEP = 30
MIN_WIDTH = 160
MIN_HEIGHT = 120
MAX_DIMENSION = 10000


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):  # bool is an int subclass; not wanted here
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _as_text(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_formatting(value: Any, text_length: int) -> list[dict[str, Any]]:
    """Validate persisted formatting ranges against the note's text length."""
    if not isinstance(value, list):
        return []
    ranges: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        start = _as_int(item.get("start"), 0, 0, text_length)
        end = _as_int(item.get("end"), 0, 0, text_length)
        bold = item.get("bold") is True
        underline = item.get("underline") is True
        if end <= start or not (bold or underline):
            continue
        ranges.append(
            {"start": start, "end": end, "bold": bold, "underline": underline}
        )
    return ranges


@dataclass
class Note:
    """One sticky note.  Plain data; windows read and write it in place."""

    id: str
    text: str = ""
    color: str = DEFAULT_COLOR
    x: int = DEFAULT_X
    y: int = DEFAULT_Y
    width: int = DEFAULT_WIDTH
    height: int = DEFAULT_HEIGHT
    on_top: bool = False
    formatting: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Note":
        """Build a note from untrusted JSON, falling back per field."""
        color = raw.get("color")
        text = _as_text(raw.get("text"))
        note = cls(
            id=_as_text(raw.get("id")).strip() or uuid.uuid4().hex[:12],
            text=text,
            color=color if color in COLORS else DEFAULT_COLOR,
            x=_as_int(raw.get("x"), DEFAULT_X, -32000, 32000),
            y=_as_int(raw.get("y"), DEFAULT_Y, -32000, 32000),
            width=_as_int(raw.get("width"), DEFAULT_WIDTH, MIN_WIDTH, MAX_DIMENSION),
            height=_as_int(raw.get("height"), DEFAULT_HEIGHT, MIN_HEIGHT, MAX_DIMENSION),
            on_top=raw.get("on_top") is True,
            formatting=_as_formatting(raw.get("formatting"), len(text)),
        )
        return note


class Store:
    """In-memory note list backed by notes.json."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else notes_file()
        self.notes: list[Note] = []
        self.warning: str | None = None
        self.readonly = False
        self._needs_format_backup = False

    # -- loading -----------------------------------------------------------

    def load(self) -> None:
        """Read notes.json if it exists.  Never raises on bad content."""
        self._needs_format_backup = False
        if not self.path.exists():
            return
        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            self.readonly = True
            self._report(f"could not read {self.path}: {exc}. Notes will not be saved.")
            return

        try:
            payload = json.loads(raw_text)
            if not isinstance(payload, dict):
                raise ValueError("top-level value is not an object")
            items = payload.get("notes", [])
            if not isinstance(items, list):
                raise ValueError("'notes' is not a list")
        except ValueError as exc:
            self._quarantine(exc)
            return

        seen: set[str] = set()
        notes: list[Note] = []
        for item in items:
            if not isinstance(item, dict):
                continue  # skip junk entries instead of failing the whole file
            note = Note.from_dict(item)
            if note.id in seen:
                note.id = uuid.uuid4().hex[:12]
            seen.add(note.id)
            notes.append(note)
        self.notes = notes
        note_items = [item for item in items if isinstance(item, dict)]
        self._needs_format_backup = not note_items or any(
            "formatting" not in item for item in note_items
        )

    def _quarantine(self, exc: Exception) -> None:
        """Move a corrupt notes.json aside without destroying its bytes."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        counter = 1
        while backup.exists():
            backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}-{counter}")
            counter += 1
        try:
            os.replace(self.path, backup)
        except OSError as err:
            self.readonly = True
            self._report(
                f"{self.path} is corrupt ({exc}) and could not be moved aside ({err}). "
                "It was left untouched and will not be overwritten."
            )
            return
        self._report(
            f"{self.path} was corrupt ({exc}). The damaged file was kept as "
            f"{backup}; starting with an empty note list."
        )

    def _report(self, message: str) -> None:
        self.warning = message
        print(f"stickynotes: {message}", file=sys.stderr)

    # -- saving ------------------------------------------------------------

    def _backup_before_upgrade(self) -> bool:
        """Copy the old-format notes.json aside before the first v2 write."""
        if not self.path.exists():
            return True
        backup = self.path.with_name(f"{self.path.name}.bak")
        if backup.exists():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = self.path.with_name(f"{self.path.name}.bak-{stamp}")
            counter = 1
            while backup.exists():
                backup = self.path.with_name(f"{self.path.name}.bak-{stamp}-{counter}")
                counter += 1
        directory = self.path.parent
        tmp_path: str | None = None
        try:
            data = self.path.read_bytes()
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp_path = tempfile.mkstemp(
                prefix=".notes-bak-", suffix=".tmp", dir=directory
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, backup)
            tmp_path = None
            self._fsync_dir(directory)
        except OSError as exc:
            print(
                f"stickynotes: could not back up notes.json before upgrading: {exc}",
                file=sys.stderr,
            )
            return False
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        return True

    def save(self) -> bool:
        """Atomically write all notes.  Returns False if the write failed."""
        if self.readonly:
            return False
        if self._needs_format_backup:
            if not self._backup_before_upgrade():
                return False
            self._needs_format_backup = False
        payload = {
            "version": SCHEMA_VERSION,
            "notes": [note.to_dict() for note in self.notes],
        }
        data = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        directory = self.path.parent
        tmp_path: str | None = None
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp_path = tempfile.mkstemp(prefix=".notes-", suffix=".tmp", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
            self._fsync_dir(directory)
        except OSError as exc:
            print(f"stickynotes: could not save notes: {exc}", file=sys.stderr)
            return False
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        return True

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        """Make the rename itself durable (best effort; not all FS support it)."""
        try:
            fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    # -- mutation helpers --------------------------------------------------

    def new_note(self, **fields: Any) -> Note:
        note = Note(id=uuid.uuid4().hex[:12], **fields)
        self.notes.append(note)
        return note

    def get(self, note_id: str) -> Note | None:
        return next((n for n in self.notes if n.id == note_id), None)

    def remove(self, note_id: str) -> None:
        self.notes = [n for n in self.notes if n.id != note_id]
