"""Bringing an archive to the latest schema, with the Alembic scripts in setledger/migrations."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from setledger.storage.backups import back_up
from setledger.storage.database import StorageError, engine_without_foreign_keys

_MIGRATIONS = Path(__file__).parents[1] / "migrations"


def migrate(path: Path, *, existed: bool) -> None:
    """Bring the archive at the path to the latest schema, backing it up first if it existed."""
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
                raise StorageError(f"the archive {path} is from a newer version of SetLedger: update SetLedger")
            if existed:
                back_up(path)
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise StorageError(f"could not migrate the archive {path}: it refers to something it doesn't hold")
    finally:
        engine.dispose()
