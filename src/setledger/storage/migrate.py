"""Bringing an archive to the latest schema, with the Alembic scripts in setledger/migrations."""

import contextlib
import shutil
import sqlite3
import tempfile
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DatabaseError, NoSuchTableError

from setledger.storage.backups import back_up
from setledger.storage.database import StorageError, engine_without_foreign_keys
from setledger.storage.hold import hold

_MIGRATIONS = Path(__file__).parents[1] / "migrations"
_WAIT_SECONDS = 5
"""How long opening an archive that needs migrating waits for something else to finish changing it."""


def at_latest_schema(engine: Engine) -> bool:
    """Whether the archive is at the latest schema this version of SetLedger knows."""
    with engine.begin() as connection:
        return _revision(connection) == _scripts().get_current_head()


def migrate(path: Path) -> None:
    """Bring the archive at the path to the latest schema, backing it up first if it existed.

    It's held meanwhile, but only if it needs migrating, so one at the latest schema can be opened while something else
    changes it. If something else goes on holding one that needs migrating, it's refused with ArchiveInUse.
    """
    called = f"the archive {path}"
    # Looking inside a file that isn't there would make it, and another process would take it for an archive to back up.
    if path.exists():
        engine = engine_without_foreign_keys(path)
        try:
            with engine.begin() as connection:
                if not _needs_migrating(connection, called):
                    return
        finally:
            engine.dispose()
    # Two processes opening it at once both need it migrated, so the second waits for the first.
    refusal = (
        "the archive needs updating for this version of SetLedger, but something else is changing it, "
        "so nothing was changed: try again when it has finished"
    )
    with hold(path, wait_seconds=_WAIT_SECONDS, refusal=refusal):
        # This looks at the version again, as another process may have migrated the archive since.
        _migrate(path, called, back_up_first=path.exists())


def check_restorable(backup: Path) -> None:
    """Refuse a backup that couldn't be opened once it was put back, with a StorageError saying why.

    It's tried on a copy, which is migrated as opening the archive would, so the backup itself never changes.
    """
    called = f"the backup {backup}"
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(shutil.copyfile(backup, Path(folder) / backup.name))
            with contextlib.closing(sqlite3.connect(copy)) as connection:
                if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise StorageError(f"{called} is damaged")
                if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'").fetchall():
                    raise StorageError(f"{called} isn't an archive")
            _migrate(copy, called)
    except (OSError, sqlite3.Error) as error:
        raise StorageError(f"could not read {called}: {error}") from error
    except NoSuchTableError as error:
        raise StorageError(f"could not migrate {called}: it has no table {error}") from error
    except DatabaseError as error:
        raise StorageError(f"could not migrate {called}: {error.orig}") from error


def _scripts() -> ScriptDirectory:
    return ScriptDirectory(str(_MIGRATIONS))


def _revision(connection: Connection) -> str | None:
    """The revision of the schema an archive is at, or None if it was never migrated."""
    return MigrationContext.configure(connection).get_current_revision()


def _needs_migrating(connection: Connection, called: str) -> bool:
    """Whether the archive isn't at the latest schema. One from a newer version of SetLedger is refused."""
    scripts = _scripts()
    current = _revision(connection)
    if current == scripts.get_current_head():
        return False
    if current is not None and current not in {revision.revision for revision in scripts.walk_revisions()}:
        raise StorageError(f"{called} is from a newer version of SetLedger: update SetLedger")
    return True


def _migrate(path: Path, called: str, *, back_up_first: bool = False) -> None:
    """Bring the archive at the path to the latest schema. An error calls it what the DJ knows it as."""
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    # A migration may rebuild a table that others refer to, which drops it. As SQLite advises, foreign keys are off
    # while it runs, on an engine of its own that never turns them on, and checked by hand before it's committed.
    engine = engine_without_foreign_keys(path)
    try:
        with engine.begin() as connection:
            if not _needs_migrating(connection, called):
                return
            if back_up_first:
                back_up(path)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise StorageError(f"could not migrate {called}: it refers to something it doesn't hold")
    finally:
        engine.dispose()
