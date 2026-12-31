"""Holding the archive while an operation changes it, so only one does at a time, whichever process starts it."""

import contextlib
import os
import sqlite3
import time
from collections.abc import Generator
from pathlib import Path

from setledger.storage.database import ArchiveInUse, StorageError

CHANGING = "something else is changing the archive, so nothing was changed: try again when it has finished"
"""Why an operation that changes the archive is refused while something else holds it."""

_RETRY_SECONDS = 0.1
"""How long to leave between tries while waiting for the hold."""


@contextlib.contextmanager
def hold(path: Path, *, wait_seconds: float = 0, refusal: str = CHANGING) -> Generator[None]:
    """Hold the archive at the path, as Archive.hold says. If something else holds it for longer than the wait, it's
    refused with ArchiveInUse, saying the refusal.

    The hold is SQLite's own lock on an empty database beside the archive. It works alike on every system, and the system
    releases it when the process ends, however that happens. The archive itself isn't locked, so it can still be read.
    The file is left there afterwards: if it were deleted, two processes could each lock a file of their own.
    """
    with contextlib.closing(_locked_within(path.with_name(f"{path.name}.lock"), wait_seconds, refusal)):
        yield


def _locked_within(lock: Path, wait_seconds: float, refusal: str) -> sqlite3.Connection:
    """A connection that holds the lock file until it's closed, once nothing else does."""
    give_up = time.monotonic() + wait_seconds
    while True:
        try:
            return _locked(lock)
        except ArchiveInUse as error:
            if time.monotonic() >= give_up:
                raise ArchiveInUse(refusal) from error
        # Not SQLite's own timeout, which Ctrl-C can't stop.
        time.sleep(_RETRY_SECONDS)


def _locked(lock: Path) -> sqlite3.Connection:
    """A connection that holds the lock file until it's closed, or ArchiveInUse at once if something else does."""
    try:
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
            raise ArchiveInUse from error
        raise StorageError(f"could not lock the archive with {lock}: {error}") from error
    return connection
