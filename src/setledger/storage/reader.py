"""The archive's reading methods, for what must not change it."""

import contextlib
from collections.abc import Generator, Iterable
from datetime import date
from pathlib import Path

from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from setledger import domain
from setledger.domain import NotASet, SetName
from setledger.storage import backups, catalogue, sets
from setledger.storage import names as known_names
from setledger.storage.backups import Backup
from setledger.storage.database import StorageError, archive_engine


class ArchiveReader:
    """The archive, as an operation that only reads is given it: with no public way to change it.

    Archive adds the methods that change it, and open_archive opens it.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._engine = archive_engine(path)
        """Private, as anything given it could write through it."""

    @contextlib.contextmanager
    def _session(self) -> Generator[Session]:
        """A session on the archive, reporting a database error, such as the file being locked, as a storage error."""
        try:
            with Session(self._engine) as session:
                yield session
        except DatabaseError as error:
            raise StorageError(f"could not use the archive {self.path}: {error.orig}") from error

    def backups(self) -> list[Backup]:
        """The archive's backups, newest first."""
        return backups.backups(self.path)

    def venue_names(self) -> set[str]:
        """Every standard venue name."""
        with self._session() as session:
            return known_names.venue_names(session)

    def venue_spellings(self) -> dict[str, str]:
        """Each other spelling of a venue's name the DJ has resolved, with the venue's standard name."""
        with self._session() as session:
            return known_names.venue_spellings(session)

    def theme_names(self) -> set[str]:
        """Every theme the DJ has confirmed."""
        with self._session() as session:
            return known_names.theme_names(session)

    def theme_spellings(self) -> dict[str, str]:
        """Each other spelling of a theme the DJ has resolved, with the theme."""
        with self._session() as session:
            return known_names.theme_spellings(session)

    def has_set(self, name: SetName) -> bool:
        """Whether the archive already holds a set for the venue and set date."""
        with self._session() as session:
            return sets.has_set(session, name)

    def odd_name_answers(self, provider: str) -> dict[str, tuple[str, SetName | NotASet]]:
        """The DJ's answers about odd names, by the provider's ID for the playlist, with the name each was given for."""
        with self._session() as session:
            return known_names.odd_name_answers(session, provider)

    def playlist_change_markers(self, provider: str) -> dict[str, str | None]:
        """Each archived set's playlist, by the provider's ID, with its change marker when it was last read.

        None when it was unknown.
        """
        with self._session() as session:
            return sets.playlist_change_markers(session, provider)

    def near_misses(self) -> list[tuple[domain.Recording, domain.Recording]]:
        """A near-miss between recordings of each two songs only the DJ can say are one, unless the DJ has kept the
        songs apart. Recordings that are one song automatically, but are in different songs, count. There's one near-miss
        for each two songs, in order of the recordings' identities.
        """
        with self._session() as session:
            recordings = catalogue.plain_recordings(session)
            apart = catalogue.songs_kept_apart(session)
        return catalogue.near_misses(recordings, apart)

    def songs(self, recordings: Iterable[int]) -> tuple[dict[int, int], set[frozenset[int]]]:
        """The song each of the recordings is of, by their identities, and each two songs the DJ has kept apart."""
        with self._session() as session:
            return catalogue.songs(session, recordings)

    def recordings_of_its_song(self, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
        """A recording, and every other recording of its song, by identity."""
        with self._session() as session:
            return catalogue.recordings_of_its_song(session, recording)

    def is_linked(self, recording: int, song: int) -> bool:
        """Whether a local file is a recording of the song already, so linking it to the song would change nothing.

        A recording that isn't a local file is refused with a ValueError, and one the archive doesn't hold with
        RecordingNotFound. A song the archive doesn't hold is refused with SongNotFound.
        """
        with self._session() as session:
            return catalogue.is_linked(session, recording, song)

    def corrected_names(self) -> list[tuple[str, str]]:
        """Each playlist whose name SetLedger has corrected, by its name, with the name waiting to be given to it."""
        with self._session() as session:
            return sets.corrected_names(session)

    def set_at(self, venue: str, set_date: date, today: date) -> domain.Set | None:
        """The set at a venue, by its standard name, on a set date, with its status on the given day. None when there
        isn't one.
        """
        with self._session() as session:
            return sets.set_at(session, venue, set_date, today)

    def set_summaries(
        self,
        today: date,
        *,
        venue: str | None = None,
        since: date | None = None,
        until: date | None = None,
        theme: str | None = None,
    ) -> list[domain.SetSummary]:
        """Every set meeting all the filters given, the newest first and then by venue, with its status on the given
        day.

        The venue and theme are standard names, and the days since and until are both included.
        """
        with self._session() as session:
            return sets.set_summaries(session, today, venue=venue, since=since, until=until, theme=theme)

    def placed_recordings(self) -> tuple[list[domain.Recording], list[domain.PlacedRecording]]:
        """Every recording, by identity, and every position in every set that holds one, the latest first: by set
        date, then venue, then position, each from the last.
        """
        with self._session() as session:
            return sets.placed_recordings(session)
