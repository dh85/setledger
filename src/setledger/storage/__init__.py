"""The archive's storage: SQLite through SQLAlchemy's typed ORM, with Alembic migrations run whenever it's opened.

Songs, recordings and artists have SetLedger's own identity. Each provider's IDs for them are kept in their own tables, so a
new provider needs no change to the schema.

Archive, with the ArchiveReader it inherits from, is the whole interface: nothing outside this package imports its modules,
except that Alembic and the schema's test need the tables. They open every session and transaction, and pass the session to
the functions that do the work, grouped by subject. Migrations and backups use connections of their own. There's no
repository for each table, because storing one set can match, merge and group recordings across most of them, and that must
all happen in one transaction or not at all.

ArchiveReader is the part that only reads. An operation that only reads takes an ArchiveReader, so the type checker refuses
one that changes the archive.
"""

from setledger.storage.archive import Archive, open_archive
from setledger.storage.backups import Backup
from setledger.storage.catalogue import GroupedRecording, MergedRecording, SongChange
from setledger.storage.database import ArchiveInUse, RecordingNotFound, SongNotFound, StorageError, default_path
from setledger.storage.reader import ArchiveReader
from setledger.storage.sets import StoredSet

__all__ = [
    "Archive",
    "ArchiveInUse",
    "ArchiveReader",
    "Backup",
    "GroupedRecording",
    "MergedRecording",
    "RecordingNotFound",
    "SongChange",
    "SongNotFound",
    "StorageError",
    "StoredSet",
    "default_path",
    "open_archive",
]
