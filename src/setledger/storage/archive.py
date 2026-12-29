"""The archive: its public interface, and opening it."""

import contextlib
from collections.abc import Generator, Iterable, Sequence
from datetime import date
from pathlib import Path
from types import TracebackType
from typing import Self

from sqlalchemy import Engine
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from setledger import domain, music_library
from setledger.domain import NotASet, SetName
from setledger.storage import backups, catalogue, sets
from setledger.storage import names as known_names
from setledger.storage.database import StorageError, archive_engine, default_path
from setledger.storage.migrate import migrate
from setledger.storage.sets import StoredSet


def open_archive(path: Path | None = None) -> Archive:
    """The archive at the path, by default in the user's data folder, migrated to the latest schema.

    An existing archive is backed up before it's migrated.
    """
    if path is None:
        try:
            path = default_path()
        except OSError as error:
            raise StorageError(f"could not make the archive's folder {error.filename}: {error.strerror}") from error
    existed = path.exists()
    archive = Archive(path)
    try:
        migrate(path, existed=existed)
    except DatabaseError as error:
        archive.close()
        raise StorageError(f"could not open the archive {path}: {error.orig}") from error
    except BaseException:
        archive.close()
        raise
    return archive


class Archive:
    """The archive's SQLite database. Close it, or use it as a context manager, when done."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.engine: Engine = archive_engine(path)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: type[BaseException] | BaseException | TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self.engine.dispose()

    def backup(self) -> Path:
        """Copy the archive, with SQLite's backup function, into the backups folder beside it.

        The copy is written under a temporary name and given its own only when it's complete, so a backup that fails
        or is stopped part way leaves nothing that looks like a backup.
        """
        return backups.back_up(self.path)

    @contextlib.contextmanager
    def _session(self) -> Generator[Session]:
        """A session on the archive, reporting a database error, such as the file being locked, as a storage error."""
        try:
            with Session(self.engine) as session:
                yield session
        except DatabaseError as error:
            raise StorageError(f"could not use the archive {self.path}: {error.orig}") from error

    def venue_names(self) -> set[str]:
        """Every standard venue name."""
        with self._session() as session:
            return known_names.venue_names(session)

    def add_venues(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            known_names.add_venues(session, names)

    def venue_spellings(self) -> dict[str, str]:
        """Each other spelling of a venue's name the DJ has resolved, with the venue's standard name."""
        with self._session() as session:
            return known_names.venue_spellings(session)

    def add_venue_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of venues' names, each with the standard name of a venue the archive holds."""
        with self._session() as session, session.begin():
            known_names.add_venue_spellings(session, spellings)

    def theme_names(self) -> set[str]:
        """Every theme the DJ has confirmed."""
        with self._session() as session:
            return known_names.theme_names(session)

    def add_themes(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            known_names.add_themes(session, names)

    def theme_spellings(self) -> dict[str, str]:
        """Each other spelling of a theme the DJ has resolved, with the theme."""
        with self._session() as session:
            return known_names.theme_spellings(session)

    def add_theme_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of themes, each with a theme the DJ has confirmed."""
        with self._session() as session, session.begin():
            known_names.add_theme_spellings(session, spellings)

    def has_set(self, name: SetName) -> bool:
        """Whether the archive already holds a set for the venue and set date."""
        with self._session() as session:
            return sets.has_set(session, name)

    def odd_name_answers(self, provider: str) -> dict[str, tuple[str, SetName | NotASet]]:
        """The DJ's answers about odd names, by the provider's ID for the playlist, with the name each was given for."""
        with self._session() as session:
            return known_names.odd_name_answers(session, provider)

    def remember_odd_names(
        self, provider: str, answers: Iterable[tuple[music_library.Playlist, SetName | NotASet]]
    ) -> None:
        """Keep the DJ's answers about odd names, each in place of any earlier one about the same playlist."""
        with self._session() as session, session.begin():
            known_names.remember_odd_names(session, provider, answers)

    def playlist_change_markers(self, provider: str) -> dict[str, str]:
        """Each archived set's playlist, by the provider's ID, with its change marker when it was last read."""
        with self._session() as session:
            return sets.playlist_change_markers(session, provider)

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
        """Group every two songs whose recordings are one song automatically, unless the DJ has kept them apart.

        Each recording grouped into another song, with the recording of that song it was grouped with, by identity.
        """
        with self._session() as session, session.begin():
            return catalogue.group_songs(session)

    def near_misses(self) -> list[tuple[domain.Recording, domain.Recording]]:
        """A near-miss between recordings of each two songs only the DJ can say are one, unless the DJ has kept the
        songs apart: one near-miss for each two songs, in order of the recordings' identities.
        """
        with self._session() as session:
            recordings = catalogue.plain_recordings(session)
            apart = catalogue.songs_kept_apart(session)
        return catalogue.near_misses(recordings, apart)

    def songs(self, recordings: Iterable[int]) -> tuple[dict[int, int], set[frozenset[int]]]:
        """The song each of the recordings is of, by their identities, and each two songs the DJ has kept apart."""
        with self._session() as session:
            return catalogue.songs(session, recordings)

    def answer_near_misses(self, answers: Iterable[tuple[int, int, bool]]) -> list[tuple[int, int]]:
        """Group the songs of each two recordings the DJ says are one song, and keep apart those they say aren't.

        Each answer is two recordings' identities and whether they're one song. Every "not one song" is kept first, so
        two songs kept apart aren't grouped by way of a third. Each two the DJ says are one song, left as two songs
        because they're kept apart.
        """
        with self._session() as session, session.begin():
            return catalogue.answer_near_misses(session, answers)

    def recordings_of_its_song(self, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
        """A recording, and every other recording of its song, by identity."""
        with self._session() as session:
            return catalogue.recordings_of_its_song(session, recording)

    def ungroup(self, recording: int) -> tuple[domain.Recording, bool]:
        """Make a recording its own song, kept apart from every other recording of the song it was in.

        The recording as it is now, and whether it was in a song with others. One that wasn't stays as it is. The
        recording must be one the archive holds, as recordings_of_its_song finds.
        """
        with self._session() as session, session.begin():
            return catalogue.ungroup(session, recording)

    def link_local_file(self, recording: int, song: int) -> None:
        """Make a local file a recording of the song."""
        with self._session() as session, session.begin():
            catalogue.link_local_file(session, recording, song)

    def corrected_names(self) -> list[tuple[str, str]]:
        """Each playlist whose name SetLedger has corrected, by its name, with the name waiting to be given to it."""
        with self._session() as session:
            return sets.corrected_names(session)

    def sets(
        self,
        today: date,
        *,
        venue: str | None = None,
        since: date | None = None,
        until: date | None = None,
        theme: str | None = None,
    ) -> list[domain.Set]:
        """Every set meeting all the filters given, by set date and then venue, with its status on the given day.

        The venue and theme are standard names, and the days since and until are both included.
        """
        with self._session() as session:
            return sets.sets(session, today, venue=venue, since=since, until=until, theme=theme)

    def placed_recordings(self) -> tuple[list[domain.Recording], list[domain.PlacedRecording]]:
        """Every recording, by identity, and every position in every set that holds one, the latest first: by set
        date, then venue, then position, each from the last.
        """
        with self._session() as session:
            return sets.placed_recordings(session)
