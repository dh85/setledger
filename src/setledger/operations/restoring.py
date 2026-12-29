"""Putting a backup of the archive back."""

from setledger.storage import Archive, ArchiveReader, Backup


def backups(archive: ArchiveReader) -> list[Backup]:
    """The archive's backups, newest first, for the DJ to choose one to restore."""
    return archive.backups()


def restore(archive: Archive, backup: Backup) -> None:
    """Put a backup back as the archive, undoing everything since it was made.

    The archive as it was is backed up first, so a restore can be undone too. A backup that can't be restored is refused
    with a StorageError, and the archive is unchanged. While an import, an ungrouping or another restore runs on the
    archive, it's refused with ArchiveInUse.
    """
    with archive.hold():
        archive.restore(backup)
