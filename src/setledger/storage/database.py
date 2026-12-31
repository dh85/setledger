"""Where the archive is, connecting to it, and what can go wrong with it."""

import sqlite3
from pathlib import Path

import platformdirs
from sqlalchemy import URL, Connection, Engine, create_engine, event


def default_path() -> Path:
    """The archive in the user's data folder."""
    return platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"


class StorageError(Exception):
    """The archive can't be opened, for example because the file isn't an archive."""


class ArchiveInUse(StorageError):
    """Something else is changing the archive, so this change, or opening an archive that needs migrating, is refused."""


class RecordingNotFound(LookupError):
    """The archive holds no recording with that identity."""


class SongNotFound(LookupError):
    """The archive holds no song with that identity."""


def archive_engine(path: Path) -> Engine:
    """An engine on the archive at the path, enforcing foreign keys."""
    engine = engine_without_foreign_keys(path)
    event.listen(engine, "connect", _enforce_foreign_keys)
    return engine


def engine_without_foreign_keys(path: Path) -> Engine:
    """An engine on the archive at the path that doesn't enforce foreign keys, as only a migration needs."""
    # Built as a URL object, not as text, so a "?", "#" or "%" in the path stays part of the path.
    engine = create_engine(URL.create("sqlite", database=str(path)))
    event.listen(engine, "begin", _begin)
    return engine


def _enforce_foreign_keys(connection: sqlite3.Connection, _: object) -> None:
    # Run as each connection opens, before any transaction: SQLite ignores this pragma inside one.
    connection.execute("PRAGMA foreign_keys = ON")


def _begin(connection: Connection) -> None:
    """Begin each transaction explicitly.

    Python's sqlite3 only begins a transaction before inserts, updates and deletes, not before a schema change. Without
    this, a migration stopped part way would leave the tables it had made, and the archive couldn't be opened again.
    """
    connection.exec_driver_sql("BEGIN")
