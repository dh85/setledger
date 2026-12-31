"""The archive: its public interface, and opening it."""

import contextlib
from collections.abc import Generator, Iterable, Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

from sqlalchemy import Engine
from sqlalchemy.exc import DatabaseError

from setledger import domain, music_library
from setledger.domain import NotASet, SetName
from setledger.storage import backups, catalogue, sets
from setledger.storage import names as known_names
from setledger.storage.backups import Backup
from setledger.storage.database import StorageError, default_path
from setledger.storage.hold import hold
from setledger.storage.migrate import at_latest_schema, check_restorable, migrate
from setledger.storage.reader import ArchiveReader
from setledger.storage.sets import StoredSet


def open_archive(path: Path | None = None) -> Archive:
    """The archive at the path, by default in the user's data folder, migrated to the latest schema.

    An existing archive is backed up before it's migrated. While something else is changing the archive, one that needs
    migrating waits a few seconds for that to end, and then it's refused with ArchiveInUse.
    """
    if path is None:
        try:
            path = default_path()
        except OSError as error:
            raise StorageError(f"could not make the archive's folder {error.filename}: {error.strerror}") from error
    archive = Archive(path)
    try:
        migrate(path)
    except DatabaseError as error:
        archive.close()
        raise StorageError(f"could not open the archive {path}: {error.orig}") from error
    except BaseException:
        archive.close()
        raise
    return archive


class Archive(ArchiveReader):
    """The archive's SQLite database. Close it, or use it as a context manager, when done."""

    @property
    def engine(self) -> Engine:
        return self._engine

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: type[BaseException] | BaseException | TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self.engine.dispose()

    @contextlib.contextmanager
    def hold(self) -> Generator[None]:
        """Hold the archive while an operation changes it: until then, a second hold on it, in this process or another,
        is refused at once with ArchiveInUse. Reading the archive needs no hold.

        Every operation that changes the archive holds it throughout, and backs it up before its first change (item 65 of
        docs/setledger-decisions.md). Opening the archive holds it too, if it needs migrating.

        An archive that's no longer at the latest schema is refused with a StorageError. Another process can migrate it,
        or restore an older backup, after it's opened and before it's held, such as while the DJ answers a prompt.
        """
        with hold(self.path):
            try:
                changed = not at_latest_schema(self.engine)
            except DatabaseError as error:
                raise StorageError(f"could not use the archive {self.path}: {error.orig}") from error
            if changed:
                raise StorageError(
                    "the archive was changed to another version of SetLedger's while this was waiting, "
                    "so nothing was changed: run it again"
                )
            yield

    def backup(self) -> Path:
        """Copy the archive, with SQLite's backup function, into the backups folder beside it.

        The copy is written under a temporary name and given its own only when it's complete, so a backup that fails
        or is stopped part way leaves nothing that looks like a backup.
        """
        return backups.back_up(self.path)

    def restore(self, backup: Backup) -> None:
        """Put a backup back as the archive, with SQLite's backup function, after backing up the archive as it is.
        One that couldn't be opened afterwards is refused before anything changes.

        It happens whole or not at all, and other processes may have the archive open. A backup from an older version is
        put back as it is, and migrated when the archive is next opened.
        """
        check_restorable(backup.path)
        self.backup()
        backups.put_back(self.path, backup.path)

    def add_venues(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            known_names.add_venues(session, names)

    def add_venue_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of venues' names, each with the standard name of a venue the archive holds."""
        with self._session() as session, session.begin():
            known_names.add_venue_spellings(session, spellings)

    def add_themes(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            known_names.add_themes(session, names)

    def add_theme_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of themes, each with a theme the DJ has confirmed."""
        with self._session() as session, session.begin():
            known_names.add_theme_spellings(session, spellings)

    def remember_odd_names(
        self, provider: str, answers: Iterable[tuple[music_library.Playlist, SetName | NotASet]]
    ) -> None:
        """Keep the DJ's answers about odd names, each in place of any earlier one about the same playlist."""
        with self._session() as session, session.begin():
            known_names.remember_odd_names(session, provider, answers)

    def add_set(
        self, provider: str, name: SetName, playlist: music_library.Playlist, items: Sequence[music_library.Item]
    ) -> StoredSet:
        """Store a set with its playlist and its items. Its venue must be a standard name.

        Each new recording that's one song automatically with a recording the archive holds is grouped into its song.
        """
        with self._session() as session, session.begin():
            return sets.add_set(session, provider, name, playlist, items)

    def preview_set(
        self, provider: str, name: SetName, items: Sequence[music_library.Item]
    ) -> tuple[domain.Recording | domain.Episode | domain.UnknownTrack, ...]:
        """What each position of a set would hold if it were stored, recordings and artists matched as storing matches
        them, without storing anything. Its venue must be a standard name.
        """
        with self._session() as session:
            session.begin()
            try:
                return sets.preview_set(session, provider, name, items)
            finally:
                session.rollback()

    def group_songs(self) -> list[tuple[domain.Recording, domain.Recording]]:
        """Group every two songs whose recordings are one song automatically, in an archive from before songs: one where
        every recording is its own song and the DJ has kept none apart. In any other, only the DJ can say whether two
        songs left separate are one, and near_misses finds them.

        Each recording grouped into another song, with the recording of that song it was grouped with, by identity.
        """
        with self._session() as session, session.begin():
            return catalogue.group_songs(session)

    def answer_near_misses(self, answers: Iterable[tuple[int, int, bool]]) -> list[tuple[int, int]]:
        """Group the songs of each two recordings the DJ says are one song, and keep apart those they say aren't.

        Each answer is two recordings' identities and whether they're one song. Every "not one song" is kept first, so
        two songs kept apart aren't grouped by way of a third. Each two the DJ says are one song, left as two songs
        because they're kept apart.
        """
        with self._session() as session, session.begin():
            return catalogue.answer_near_misses(session, answers)

    def ungroup(self, recording: int) -> tuple[domain.Recording, bool]:
        """Make a recording its own song, kept apart from every other recording of the song it was in.

        The recording as it is now, and whether it was in a song with others. One that wasn't stays as it is. The
        recording must be one the archive holds, as recordings_of_its_song finds.
        """
        with self._session() as session, session.begin():
            return catalogue.ungroup(session, recording)

    def link_local_file(self, recording: int, song: int) -> None:
        """Make a local file a recording of the song, and no longer kept apart from the song's other recordings.

        The recording must be a local file and the song one the archive holds, as is_linked checks.
        """
        with self._session() as session, session.begin():
            catalogue.link_local_file(session, recording, song)
