"""Holding the archive while an operation changes it, so only one does at a time, whichever process starts it."""

import contextlib
import os
import sqlite3
from collections.abc import Generator
from pathlib import Path

from setledger.storage.database import ArchiveInUse, StorageError


@contextlib.contextmanager
def hold(path: Path) -> Generator[None]:
    """Hold the archive at the path, as Archive.hold says.

    The hold is SQLite's own lock on an empty database beside the archive. It works alike on every system, and the system
    releases it when the process ends, however that happens. The archive itself isn't locked, so it can still be read.
    The file is left there afterwards: if it were deleted, two processes could each lock a file of their own.
    """
    with contextlib.closing(_locked(path.with_name(f"{path.name}.lock"))):
        yield


def _locked(lock: Path) -> sqlite3.Connection:
    """A connection that holds the lock file until it's closed."""
    try:
        # With no timeout, an archive in use is refused at once.
        connection = sqlite3.connect(lock, timeout=0)
        try:
            # Not EXCLUSIVE, which another process only starting to lock the file would stop, so both would be refused.
            connection.execute("BEGIN IMMEDIATE")
            # On a file it can't write to, SQLite only takes a lock that others can share, and doesn't say so.
            if not os.access(lock, os.W_OK):
                raise StorageError(f"could not lock the archive: {lock} can't be written to")
        except BaseException:
            connection.close()
            raise
    except sqlite3.Error as error:
        if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
            raise ArchiveInUse(
                "another import, ungrouping or restore is changing the archive, so nothing was changed: "
                "try again when it has finished"
            ) from error
        raise StorageError(f"could not lock the archive with {lock}: {error}") from error
    return connection
