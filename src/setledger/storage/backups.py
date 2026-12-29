"""Backing the archive up."""

import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from setledger.storage.database import StorageError


def back_up(path: Path) -> Path:
    """Copy the archive at the path into the backups folder beside it, as Archive.backup says."""
    folder = path.parent / "backups"
    copy = folder / f"{path.stem}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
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
