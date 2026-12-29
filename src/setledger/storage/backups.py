"""Backing the archive up, and putting a backup back."""

import contextlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from setledger.storage.database import StorageError

_MADE = "%Y%m%dT%H%M%S%fZ"
"""How a backup's name says when it was made, in UTC."""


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
    be. One that's being read can't be changed: SQLite waits a few seconds for it, and then it's refused.
    """

    def refuse_if_busy(status: int, _remaining: int, _total: int) -> None:
        # Without this, SQLite's copy would be tried again for ever, and Ctrl-C wouldn't stop it.
        if status == sqlite3.SQLITE_BUSY:
            raise StorageError(f"could not restore the backup {backup}: the archive {path} is in use")

    try:
        with (
            contextlib.closing(sqlite3.connect(backup)) as source,
            contextlib.closing(sqlite3.connect(path)) as target,
        ):
            source.backup(target, progress=refuse_if_busy)
    except sqlite3.Error as error:
        raise StorageError(f"could not restore the backup {backup} to the archive {path}: {error}") from error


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
