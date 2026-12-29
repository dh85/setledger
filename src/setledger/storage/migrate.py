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
from sqlalchemy.exc import DatabaseError, NoSuchTableError

from setledger.storage.backups import back_up
from setledger.storage.database import StorageError, engine_without_foreign_keys

_MIGRATIONS = Path(__file__).parents[1] / "migrations"


def migrate(path: Path, *, existed: bool) -> None:
    """Bring the archive at the path to the latest schema, backing it up first if it existed."""
    _migrate(path, f"the archive {path}", back_up_first=existed)


def check_restorable(backup: Path) -> None:
    """Refuse a backup that couldn't be opened once it was put back, with a StorageError saying why.

    It's tried on a copy, which is migrated as opening the archive would, so the backup itself never changes.
    """
    called = f"the backup {backup}"
    try:
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(shutil.copyfile(backup, Path(folder) / "archive.db"))
            with contextlib.closing(sqlite3.connect(copy)) as connection:
                if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise StorageError(f"{called} is damaged")
                if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'").fetchall():
                    raise StorageError(f"{called} isn't an archive")
            _migrate(copy, called, back_up_first=False)
    except (OSError, sqlite3.Error) as error:
        raise StorageError(f"could not read {called}: {error}") from error
    except NoSuchTableError as error:
        raise StorageError(f"could not migrate {called}: it has no table {error}") from error
    except DatabaseError as error:
        raise StorageError(f"could not migrate {called}: {error.orig}") from error


def _migrate(path: Path, called: str, *, back_up_first: bool) -> None:
    """Bring the archive at the path to the latest schema. An error calls it what the DJ knows it as."""
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    script = ScriptDirectory.from_config(config)
    known = {revision.revision for revision in script.walk_revisions()}
    # A migration may rebuild a table that others refer to, which drops it. As SQLite advises, foreign keys are off
    # while it runs, on an engine of its own that never turns them on, and checked by hand before it's committed.
    engine = engine_without_foreign_keys(path)
    try:
        with engine.begin() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            if current == script.get_current_head():
                return
            if current is not None and current not in known:
                raise StorageError(f"{called} is from a newer version of SetLedger: update SetLedger")
            if back_up_first:
                back_up(path)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise StorageError(f"could not migrate {called}: it refers to something it doesn't hold")
    finally:
        engine.dispose()
