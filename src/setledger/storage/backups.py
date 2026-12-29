"""Backing the archive up, and putting a backup back."""

import contextlib
import signal
import sqlite3
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from setledger.storage.database import StorageError

_MADE = "%Y%m%dT%H%M%S%fZ"
"""How a backup's name says when it was made, in UTC."""
_WAIT_SECONDS = 5
"""How long a restore waits for others to finish reading the archive."""


@dataclass(frozen=True)
class Backup:
    """A copy of the archive as it was."""

    path: Path
    made: datetime


def back_up(path: Path) -> Path:
    """Copy the archive at the path into the backups folder beside it, as Archive.backup says."""
    folder = _folder(path)
    copy = folder / f"{path.stem}-{datetime.now(UTC):{_MADE}}.db"
    partial = copy.with_name(f"{copy.name}.partial")
    try:
        folder.mkdir(exist_ok=True)
        try:
            with (
                contextlib.closing(sqlite3.connect(path)) as source,
                contextlib.closing(sqlite3.connect(partial)) as target,
            ):
                source.backup(target)
            partial.rename(copy)
        except BaseException:
            # Ctrl-C too: the partial copy goes whatever stopped it.
            partial.unlink(missing_ok=True)
            raise
    except (OSError, sqlite3.Error) as error:
        raise StorageError(f"could not back up the archive {path}: {error}") from error
    return copy


def backups(path: Path) -> list[Backup]:
    """The backups of the archive at the path, newest first."""
    folder = _folder(path)
    try:
        copies = list(folder.iterdir())
    except FileNotFoundError:
        return []
    except OSError as error:
        raise StorageError(f"could not read the backups in {folder}: {error}") from error
    found = [Backup(copy, made) for copy in copies if (made := _made(path, copy)) is not None]
    return sorted(found, key=lambda backup: backup.made, reverse=True)


def put_back(path: Path, backup: Path) -> None:
    """Copy the backup over the archive at the path, whole or not at all.

    SQLite copies it in one transaction, so an archive that others have open is safe, as a file swapped for it wouldn't
    be. One that's being read can't be changed: it waits a few seconds for that to end, and then it's refused.

    Ctrl-C stops the wait. Python can't notice it during the copy itself, only once SQLite has put the backup back, so by
    then it's ignored: stopping would look as if nothing had changed. Only the main thread may call this, as only it can
    hold Ctrl-C back.
    """
    ctrl_c = threading.Event()
    give_up = time.monotonic() + _WAIT_SECONDS

    def stop_waiting(status: int, _remaining: int, _total: int) -> None:
        # Called after each try. Until it raises an error, a copy that found the archive busy is tried again.
        if status != sqlite3.SQLITE_BUSY:
            return
        if ctrl_c.is_set():
            raise KeyboardInterrupt
        if time.monotonic() > give_up:
            raise StorageError(f"could not restore the backup {backup}: the archive {path} is in use")

    try:
        with (
            _ctrl_c_held_back(ctrl_c),
            contextlib.closing(sqlite3.connect(backup)) as source,
            # With no timeout, each try returns at once, so Ctrl-C is noticed between them.
            contextlib.closing(sqlite3.connect(path, timeout=0)) as target,
        ):
            source.backup(target, progress=stop_waiting, sleep=0.1)
    except sqlite3.Error as error:
        raise StorageError(f"could not restore the backup {backup} to the archive {path}: {error}") from error


@contextlib.contextmanager
def _ctrl_c_held_back(pressed: threading.Event) -> Generator[None]:
    """Meanwhile, Ctrl-C only sets the event."""
    before = signal.signal(signal.SIGINT, lambda *_: pressed.set())
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, before)


def _folder(path: Path) -> Path:
    return path.parent / "backups"


def _made(path: Path, copy: Path) -> datetime | None:
    """When the backup was made, by its name, or None if the file isn't a backup of the archive at the path."""
    prefix = f"{path.stem}-"
    if not copy.name.startswith(prefix):
        return None
    try:
        return datetime.strptime(copy.name.removeprefix(prefix), f"{_MADE}.db").replace(tzinfo=UTC)
    except ValueError:
        return None
