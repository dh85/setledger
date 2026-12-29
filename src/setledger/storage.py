"""The archive's storage: SQLite through SQLAlchemy's typed ORM, with Alembic migrations run whenever it's opened.

Songs, recordings and artists have SetLedger's own identity. Each provider's IDs for them are kept in their own tables, so a
new provider needs no change to the schema.
"""

import contextlib
import itertools
import sqlite3
from collections.abc import Generator, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import platformdirs
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import (
    URL,
    ColumnElement,
    Connection,
    Engine,
    ForeignKey,
    MetaData,
    UniqueConstraint,
    create_engine,
    event,
    exists,
    select,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, aliased, mapped_column, relationship

from setledger import domain, music_library
from setledger.domain import NotASet, SetName

_MIGRATIONS = Path(__file__).parent / "migrations"


class Base(DeclarativeBase):
    # Named constraints, so later migrations can change them by name.
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        }
    )


class VenueRow(Base):
    __tablename__ = "venues"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    """The venue's standard name."""


class VenueSpellingRow(Base):
    """Another spelling of a venue's name, such as a typo or a former name, that the DJ has said is that venue."""

    __tablename__ = "venue_spellings"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    venue: Mapped[VenueRow] = relationship(lazy="selectin")


class ThemeRow(Base):
    __tablename__ = "themes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    """A theme the DJ has confirmed."""


class ThemeSpellingRow(Base):
    """Another spelling of a theme, such as a typo, that the DJ has said is that theme."""

    __tablename__ = "theme_spellings"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id"))
    theme: Mapped[ThemeRow] = relationship(lazy="selectin")


class ArtistRow(Base):
    __tablename__ = "artists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None]


class ArtistIdRow(Base):
    """A provider's ID for an artist."""

    __tablename__ = "artist_ids"
    __table_args__ = (UniqueConstraint("provider", "provider_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id"))
    provider: Mapped[str]
    provider_id: Mapped[str]
    artist: Mapped[ArtistRow] = relationship()


class SongRow(Base):
    """A song, grouping every recording of it."""

    __tablename__ = "songs"

    id: Mapped[int] = mapped_column(primary_key=True)


class RecordingRow(Base):
    __tablename__ = "recordings"

    id: Mapped[int] = mapped_column(primary_key=True)
    song_id: Mapped[int] = mapped_column(ForeignKey("songs.id"))
    title: Mapped[str]
    isrc: Mapped[str | None] = mapped_column(unique=True)
    duration_ms: Mapped[int | None]
    release_date: Mapped[str | None]
    local: Mapped[bool]
    """Whether it's a local file."""
    song: Mapped[SongRow] = relationship()
    credits: Mapped[list[CreditRow]] = relationship(
        order_by="CreditRow.position", lazy="selectin", cascade="all, delete-orphan"
    )


class RecordingIdRow(Base):
    """A provider's ID for a recording. A recording can have several, as the same recording on a single and an album."""

    __tablename__ = "recording_ids"
    __table_args__ = (UniqueConstraint("provider", "provider_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"))
    provider: Mapped[str]
    provider_id: Mapped[str]
    recording: Mapped[RecordingRow] = relationship()


class KeptApartRow(Base):
    """Two recordings the DJ has said are of different songs, so their songs are never grouped. The lower ID first."""

    __tablename__ = "kept_apart"

    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"), primary_key=True)
    other_recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"), primary_key=True)


class CreditRow(Base):
    """An artist credited on a recording, at their place in the provider's order."""

    __tablename__ = "credits"

    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    artist_id: Mapped[int] = mapped_column(ForeignKey("artists.id"))
    artist: Mapped[ArtistRow] = relationship(lazy="selectin")


class SetRow(Base):
    __tablename__ = "sets"
    __table_args__ = (UniqueConstraint("venue_id", "set_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id"))
    set_date: Mapped[date]
    theme: Mapped[str | None]
    venue: Mapped[VenueRow] = relationship(lazy="selectin")
    tracks: Mapped[list[TrackRow]] = relationship(order_by="TrackRow.position", lazy="selectin")
    playlists: Mapped[list[PlaylistRow]] = relationship()


class PlaylistRow(Base):
    """A provider's playlist that holds a set, as it was when SetLedger last read it."""

    __tablename__ = "playlists"
    __table_args__ = (UniqueConstraint("provider", "provider_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    set_id: Mapped[int] = mapped_column(ForeignKey("sets.id"))
    provider: Mapped[str]
    provider_id: Mapped[str]
    name: Mapped[str]
    change_marker: Mapped[str]
    name_to_push: Mapped[str | None]
    """The name SetLedger has corrected the playlist's to, waiting to be given it in the provider. None when there's none."""


class TrackRow(Base):
    """A position in a set and the recording played there."""

    __tablename__ = "tracks"

    set_id: Mapped[int] = mapped_column(ForeignKey("sets.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    """Counted from 0."""
    kind: Mapped[str]
    """"track", "episode" or "unknown", for an unknown track."""
    recording_id: Mapped[int | None] = mapped_column(ForeignKey("recordings.id"))
    """The recording a track plays. None for any other kind."""
    episode_title: Mapped[str | None]
    """An episode's title, when it's known."""
    recording: Mapped[RecordingRow | None] = relationship(lazy="selectin")


class OddNameRow(Base):
    """The DJ's answer about a playlist whose name looked like a set's but didn't fit, for as long as it keeps that name."""

    __tablename__ = "odd_names"
    __table_args__ = (UniqueConstraint("provider", "provider_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str]
    provider_id: Mapped[str]
    name: Mapped[str]
    """The playlist's name when the DJ answered."""
    venue: Mapped[str | None]
    """The set's venue, as the DJ gave it. None when the DJ said it isn't a set."""
    set_date: Mapped[date | None]
    theme: Mapped[str | None]


@dataclass(frozen=True)
class StoredSet:
    """What storing a set did besides storing it."""

    corrected: str | None
    """The name its playlist is corrected to, when the playlist's own name doesn't name the set exactly: it waits to be
    given in the provider. None when there's no correction."""
    grouped: tuple[tuple[domain.Recording, domain.Recording], ...]
    """Each new recording grouped automatically into another's song, with the recording it was grouped with."""


def default_path() -> Path:
    """The archive in the user's data folder."""
    return platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"


class StorageError(Exception):
    """The archive can't be opened, for example because the file isn't an archive."""


class RecordingNotFound(LookupError):
    """The archive holds no recording with that identity."""


class SongNotFound(LookupError):
    """The archive holds no song with that identity."""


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
        _migrate(archive, existed=existed)
    except DatabaseError as error:
        archive.close()
        raise StorageError(f"could not open the archive {path}: {error.orig}") from error
    except BaseException:
        archive.close()
        raise
    return archive


def _migrate(archive: Archive, *, existed: bool) -> None:
    """Bring the archive to the latest schema, backing it up first if it existed."""
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    script = ScriptDirectory.from_config(config)
    known = {revision.revision for revision in script.walk_revisions()}
    # A migration may rebuild a table that others refer to, which drops it. As SQLite advises, foreign keys are off
    # while it runs, on an engine of its own that never turns them on, and checked by hand before it's committed.
    engine = create_engine(URL.create("sqlite", database=str(archive.path)))
    event.listen(engine, "begin", _begin)
    try:
        with engine.begin() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            if current == script.get_current_head():
                return
            if current is not None and current not in known:
                raise StorageError(f"the archive {archive.path} is from a newer version of SetLedger: update SetLedger")
            if existed:
                archive.backup()
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
                raise StorageError(
                    f"could not migrate the archive {archive.path}: it refers to something it doesn't hold"
                )
    finally:
        engine.dispose()


def _enforce_foreign_keys(connection: sqlite3.Connection, _: object) -> None:
    # Run as each connection opens, before any transaction: SQLite ignores this pragma inside one.
    connection.execute("PRAGMA foreign_keys = ON")


def _begin(connection: Connection) -> None:
    """Begin each transaction explicitly.

    Python's sqlite3 only begins a transaction before inserts, updates and deletes, not before a schema change. Without
    this, a migration stopped part way would leave the tables it had made, and the archive couldn't be opened again.
    """
    connection.exec_driver_sql("BEGIN")


class Archive:
    """The archive's SQLite database. Close it, or use it as a context manager, when done."""

    def __init__(self, path: Path) -> None:
        self.path = path
        # Built as a URL object, not as text, so a "?", "#" or "%" in the path stays part of the path.
        self.engine: Engine = create_engine(URL.create("sqlite", database=str(path)))
        event.listen(self.engine, "connect", _enforce_foreign_keys)
        event.listen(self.engine, "begin", _begin)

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
        folder = self.path.parent / "backups"
        copy = folder / f"{self.path.stem}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
        partial = copy.with_name(f"{copy.name}.partial")
        try:
            folder.mkdir(exist_ok=True)
            try:
                with (
                    contextlib.closing(sqlite3.connect(self.path)) as source,
                    contextlib.closing(sqlite3.connect(partial)) as target,
                ):
                    source.backup(target)
                partial.rename(copy)
            except BaseException:
                # Ctrl-C too: the partial copy goes whatever stopped it.
                partial.unlink(missing_ok=True)
                raise
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"could not back up the archive {self.path}: {error}") from error
        return copy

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
            return set(session.scalars(select(VenueRow.name)))

    def add_venues(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            session.add_all(VenueRow(name=name) for name in names)

    def venue_spellings(self) -> dict[str, str]:
        """Each other spelling of a venue's name the DJ has resolved, with the venue's standard name."""
        with self._session() as session:
            return {row.name: row.venue.name for row in session.scalars(select(VenueSpellingRow))}

    def add_venue_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of venues' names, each with the standard name of a venue the archive holds."""
        with self._session() as session, session.begin():
            for name, venue in spellings:
                found = session.scalars(select(VenueRow).where(VenueRow.name == venue)).one()
                session.add(VenueSpellingRow(name=name, venue=found))

    def theme_names(self) -> set[str]:
        """Every theme the DJ has confirmed."""
        with self._session() as session:
            return set(session.scalars(select(ThemeRow.name)))

    def add_themes(self, names: Iterable[str]) -> None:
        with self._session() as session, session.begin():
            session.add_all(ThemeRow(name=name) for name in names)

    def theme_spellings(self) -> dict[str, str]:
        """Each other spelling of a theme the DJ has resolved, with the theme."""
        with self._session() as session:
            return {row.name: row.theme.name for row in session.scalars(select(ThemeSpellingRow))}

    def add_theme_spellings(self, spellings: Iterable[tuple[str, str]]) -> None:
        """Remember other spellings of themes, each with a theme the DJ has confirmed."""
        with self._session() as session, session.begin():
            for name, theme in spellings:
                found = session.scalars(select(ThemeRow).where(ThemeRow.name == theme)).one()
                session.add(ThemeSpellingRow(name=name, theme=found))

    def has_set(self, name: SetName) -> bool:
        """Whether the archive already holds a set for the venue and set date."""
        with self._session() as session:
            found = session.scalar(
                select(SetRow.id)
                .join(SetRow.venue)
                .where(VenueRow.name == name.venue, SetRow.set_date == name.set_date)
            )
            return found is not None

    def odd_name_answers(self, provider: str) -> dict[str, tuple[str, SetName | NotASet]]:
        """The DJ's answers about odd names, by the provider's ID for the playlist, with the name each was given for."""
        with self._session() as session:
            return {
                row.provider_id: (row.name, _odd_name_answer(row))
                for row in session.scalars(select(OddNameRow).where(OddNameRow.provider == provider))
            }

    def remember_odd_names(
        self, provider: str, answers: Iterable[tuple[music_library.Playlist, SetName | NotASet]]
    ) -> None:
        """Keep the DJ's answers about odd names, each in place of any earlier one about the same playlist."""
        with self._session() as session, session.begin():
            for playlist, answer in answers:
                row = session.scalars(
                    select(OddNameRow).where(OddNameRow.provider == provider, OddNameRow.provider_id == playlist.id)
                ).one_or_none()
                if row is None:
                    row = OddNameRow(provider=provider, provider_id=playlist.id)
                    session.add(row)
                row.name = playlist.name
                if isinstance(answer, SetName):
                    row.venue, row.set_date, row.theme = answer.venue, answer.set_date, answer.theme
                else:
                    row.venue, row.set_date, row.theme = None, None, None

    def playlist_change_markers(self, provider: str) -> dict[str, str]:
        """Each archived set's playlist, by the provider's ID, with its change marker when it was last read."""
        with self._session() as session:
            rows = session.execute(
                select(PlaylistRow.provider_id, PlaylistRow.change_marker).where(PlaylistRow.provider == provider)
            )
            return dict(rows.all())

    def add_set(
        self, provider: str, name: SetName, playlist: music_library.Playlist, items: Sequence[music_library.Item]
    ) -> StoredSet:
        """Store a set with its playlist and its items. Its venue must be a standard name.

        Each new recording that's one song automatically with a recording the archive holds is grouped into its song.
        """
        corrected = None if playlist.name == name.playlist_name() else name.playlist_name()
        grouped: list[tuple[RecordingRow, RecordingRow]] = []
        with self._session() as session, session.begin():
            stored = _set_row(session, provider, name, items, grouped)
            stored.playlists = [
                PlaylistRow(
                    provider=provider,
                    provider_id=playlist.id,
                    name=playlist.name,
                    change_marker=playlist.change_marker,
                    name_to_push=corrected,
                )
            ]
            session.flush()
            return StoredSet(
                corrected=corrected,
                grouped=tuple((_as_recording(new), _as_recording(found)) for new, found in grouped),
            )

    def preview_set(
        self, provider: str, name: SetName, items: Sequence[music_library.Item]
    ) -> tuple[domain.Recording | domain.Episode | domain.UnknownTrack, ...]:
        """What each position of a set would hold if it were stored, recordings and artists matched as storing matches
        them, without storing anything. Its venue must be a standard name.
        """
        with self._session() as session:
            session.begin()
            try:
                stored = _set_row(session, provider, name, items, [])
                session.flush()
                return tuple(_as_item(track) for track in stored.tracks)
            finally:
                session.rollback()

    def group_songs(self) -> list[tuple[domain.Recording, domain.Recording]]:
        """Group every two songs whose recordings are one song automatically, unless the DJ has kept them apart.

        Each recording grouped into another song, with the recording of that song it was grouped with, by identity.
        """
        grouped: list[tuple[int, int]] = []
        with self._session() as session, session.begin():
            recordings = _plain_recordings(session)
            # Kept as groupings in this pass change them, so recordings already one song aren't read to be grouped.
            song_of = {recording.id: recording.song for recording in recordings}
            by_artists: dict[frozenset[int], list[domain.Recording]] = {}
            for found in recordings:
                earlier = by_artists.setdefault(frozenset(artist.id for artist in found.artists), [])
                for known in earlier:
                    if song_of[found.id] != song_of[known.id] and domain.same_song_automatically(found, known):
                        # Their songs are as an earlier grouping in this pass left them.
                        row, into = session.get_one(RecordingRow, found.id), session.get_one(RecordingRow, known.id)
                        moving = session.scalars(
                            select(RecordingRow.id).where(RecordingRow.song_id == row.song_id)
                        ).all()
                        if _group(session, into, row):
                            grouped.extend((moved, known.id) for moved in moving)
                            song_of.update(dict.fromkeys(moving, into.song_id))
                earlier.append(found)
            session.flush()
            return [
                (
                    _as_recording(session.get_one(RecordingRow, moved)),
                    _as_recording(session.get_one(RecordingRow, other)),
                )
                for moved, other in grouped
            ]

    def near_misses(self) -> list[tuple[domain.Recording, domain.Recording]]:
        """A near-miss between recordings of each two songs only the DJ can say are one, unless the DJ has kept the
        songs apart: one near-miss for each two songs, in order of the recordings' identities.
        """
        with self._session() as session:
            recordings = _plain_recordings(session)
            apart = _songs_kept_apart(session)
        by_lead_artist: dict[domain.Artist, list[domain.Recording]] = {}
        for recording in recordings:
            if recording.artists:
                by_lead_artist.setdefault(recording.artists[0], []).append(recording)
        found: dict[frozenset[int], tuple[domain.Recording, domain.Recording]] = {}
        for led in by_lead_artist.values():
            for first, second in itertools.combinations(led, 2):
                songs = frozenset({first.song, second.song})
                if len(songs) == 2 and songs not in apart and songs not in found and domain.near_miss(first, second):
                    found[songs] = (first, second)
        return sorted(found.values(), key=lambda pair: (pair[0].id, pair[1].id))

    def songs(self, recordings: Iterable[int]) -> tuple[dict[int, int], set[frozenset[int]]]:
        """The song each of the recordings is of, by their identities, and each two songs the DJ has kept apart."""
        wanted = set(recordings)
        with self._session() as session:
            rows = session.execute(select(RecordingRow.id, RecordingRow.song_id).where(RecordingRow.id.in_(wanted)))
            return dict(rows.all()), _songs_kept_apart(session)

    def answer_near_misses(self, answers: Iterable[tuple[int, int, bool]]) -> list[tuple[int, int]]:
        """Group the songs of each two recordings the DJ says are one song, and keep apart those they say aren't.

        Each answer is two recordings' identities and whether they're one song. Every "not one song" is kept first, so
        two songs kept apart aren't grouped by way of a third. Each two the DJ says are one song, left as two songs
        because they're kept apart.
        """
        answers = list(answers)
        with self._session() as session, session.begin():
            for first, second, same in answers:
                if not same:
                    _keep_apart(session, first, second)
            session.flush()
            refused: list[tuple[int, int]] = []
            for first, second, same in answers:
                if same:
                    one, other = session.get_one(RecordingRow, first), session.get_one(RecordingRow, second)
                    if not _group(session, one, other) and one.song_id != other.song_id:
                        refused.append((first, second))
            return refused

    def recordings_of_its_song(self, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
        """A recording, and every other recording of its song, by identity."""
        with self._session() as session:
            found = session.get(RecordingRow, recording)
            if found is None:
                raise RecordingNotFound(f"the archive holds no recording {recording}")
            others = _plain_recordings(session, RecordingRow.song_id == found.song_id, RecordingRow.id != recording)
            return _as_recording(found), others

    def ungroup(self, recording: int) -> tuple[domain.Recording, bool]:
        """Make a recording its own song, kept apart from every other recording of the song it was in.

        The recording as it is now, and whether it was in a song with others. One that wasn't stays as it is. The
        recording must be one the archive holds, as recordings_of_its_song finds.
        """
        with self._session() as session, session.begin():
            found = session.get_one(RecordingRow, recording)
            others = session.scalars(
                select(RecordingRow.id).where(RecordingRow.song_id == found.song_id, RecordingRow.id != recording)
            ).all()
            if others:
                for other in others:
                    _keep_apart(session, recording, other)
                found.song = SongRow()
                session.flush()
            return _as_recording(found), bool(others)

    def link_local_file(self, recording: int, song: int) -> None:
        """Make a local file a recording of the song."""
        with self._session() as session, session.begin():
            found = session.get(RecordingRow, recording)
            if found is None:
                raise RecordingNotFound(f"the archive holds no recording {recording}")
            if not found.local:
                raise ValueError(f"recording {recording}, {found.title!r}, isn't a local file")
            linked = session.get(SongRow, song)
            if linked is None:
                raise SongNotFound(f"the archive holds no song {song}")
            alone = found.song
            found.song = linked
            _drop_if_empty(session, alone)

    def corrected_names(self) -> list[tuple[str, str]]:
        """Each playlist whose name SetLedger has corrected, by its name, with the name waiting to be given to it."""
        with self._session() as session:
            rows = session.execute(
                select(PlaylistRow.name, PlaylistRow.name_to_push)
                .where(PlaylistRow.name_to_push.is_not(None))
                .order_by(PlaylistRow.name)
            )
            return [(name, corrected) for name, corrected in rows if corrected is not None]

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
        wanted: list[ColumnElement[bool]] = []
        if venue is not None:
            wanted.append(VenueRow.name == venue)
        if since is not None:
            wanted.append(SetRow.set_date >= since)
        if until is not None:
            wanted.append(SetRow.set_date <= until)
        if theme is not None:
            wanted.append(SetRow.theme == theme)
        with self._session() as session:
            rows = session.scalars(
                select(SetRow).join(SetRow.venue).where(*wanted).order_by(SetRow.set_date, VenueRow.name)
            )
            return [
                domain.Set(
                    venue=row.venue.name,
                    set_date=row.set_date,
                    theme=row.theme,
                    status=domain.status_on(row.set_date, today),
                    tracks=tuple(_as_item(track) for track in row.tracks),
                )
                for row in rows
            ]

    def placed_recordings(self) -> tuple[list[domain.Recording], list[domain.PlacedRecording]]:
        """Every recording, by identity, and every position in every set that holds one, the latest first: by set
        date, then venue, then position, each from the last.
        """
        with self._session() as session:
            recordings = {recording.id: recording for recording in _plain_recordings(session)}
            rows = session.execute(
                select(VenueRow.name, SetRow.set_date, RecordingRow.id)
                .select_from(TrackRow)
                # Joined by their foreign keys.
                .join(SetRow)
                .join(VenueRow)
                .join(RecordingRow)
                .order_by(SetRow.set_date.desc(), VenueRow.name.desc(), TrackRow.position.desc())
            )
            placed = [
                domain.PlacedRecording(venue, set_date, recordings[recording]) for venue, set_date, recording in rows
            ]
            return list(recordings.values()), placed


def _set_row(
    session: Session,
    provider: str,
    name: SetName,
    items: Sequence[music_library.Item],
    grouped: list[tuple[RecordingRow, RecordingRow]],
) -> SetRow:
    """A set added to the session with its items, its recordings and artists matched or added.

    Each new recording grouped into another's song is added to grouped, with the recording it was grouped with.
    """
    venue = session.scalars(select(VenueRow).where(VenueRow.name == name.venue)).one()
    stored = SetRow(venue=venue, set_date=name.set_date, theme=name.theme)
    session.add(stored)
    # One at a time, so each track is in the session when the next recording is looked up.
    for position, item in enumerate(items):
        stored.tracks.append(
            TrackRow(
                position=position,
                kind=_KINDS[type(item)],
                recording=_recording(session, provider, item, grouped),
                episode_title=item.title if isinstance(item, music_library.Episode) else None,
            )
        )
    return stored


def _songs_kept_apart(session: Session) -> set[frozenset[int]]:
    """Each two songs the DJ has kept apart, by their identities."""
    first, second = aliased(RecordingRow), aliased(RecordingRow)
    rows = session.execute(
        select(first.song_id, second.song_id)
        .select_from(KeptApartRow)
        .join(first, first.id == KeptApartRow.recording_id)
        .join(second, second.id == KeptApartRow.other_recording_id)
    )
    return {frozenset(songs) for songs in rows}


def _keep_apart(session: Session, first: int, second: int) -> None:
    """Remember that two recordings are of different songs, once however often it's said."""
    low, high = sorted((first, second))
    session.execute(insert(KeptApartRow).values(recording_id=low, other_recording_id=high).on_conflict_do_nothing())


def _group(session: Session, first: RecordingRow, second: RecordingRow) -> bool:
    """Make every recording of the second recording's song one of the first's song, unless they're one song already or
    the DJ has kept them apart. Whether it did.
    """
    keep, other = first.song_id, second.song_id
    if keep == other or frozenset({keep, other}) in _songs_kept_apart(session):
        return False
    # Moved by the relationship, not the column, so no row loaded earlier is left holding the song that goes.
    kept = session.get_one(SongRow, keep)
    for recording in session.scalars(select(RecordingRow).where(RecordingRow.song_id == other)):
        recording.song = kept
    session.flush()
    session.delete(session.get_one(SongRow, other))
    return True


def _odd_name_answer(row: OddNameRow) -> SetName | NotASet:
    if row.venue is None or row.set_date is None:
        return NotASet()
    return SetName(venue=row.venue, set_date=row.set_date, theme=row.theme)


_KINDS: dict[type, str] = {
    music_library.Track: "track",
    music_library.Episode: "episode",
    music_library.UnavailableItem: "unknown",
}


def _as_item(track: TrackRow) -> domain.Recording | domain.Episode | domain.UnknownTrack:
    if track.kind == "episode":
        return domain.Episode(track.episode_title)
    if track.recording is None:
        return domain.UnknownTrack()
    return _as_recording(track.recording)


def _as_recording(row: RecordingRow) -> domain.Recording:
    return domain.Recording(
        id=row.id,
        song=row.song_id,
        title=row.title,
        artists=tuple(domain.Artist(id=credit.artist.id, name=credit.artist.name) for credit in row.credits),
        isrc=row.isrc,
        duration_ms=row.duration_ms,
        release_date=row.release_date,
        local=row.local,
    )


def _recording(
    session: Session, provider: str, item: music_library.Item, grouped: list[tuple[RecordingRow, RecordingRow]]
) -> RecordingRow | None:
    """The recording a track plays, matched by its ISRC, or by its provider ID when it has no ISRC, and added when it's new.

    A new recording is grouped into the song of the first recording it's one song with automatically, and added to
    grouped with that recording. Otherwise it's its own song. None for an item that isn't a track.
    """
    if not isinstance(item, music_library.Track):
        return None
    isrc = _isrc(item.isrc)
    known_id = None
    if item.id is not None:
        known_id = session.scalars(
            select(RecordingIdRow).where(RecordingIdRow.provider == provider, RecordingIdRow.provider_id == item.id)
        ).one_or_none()
    # A recording with no provider ID is a local file, as the migration that marked local files takes it to be: only
    # local files come without one.
    local = item.id is None
    found = None
    if isrc is not None:
        found = session.scalars(select(RecordingRow).where(RecordingRow.isrc == isrc)).one_or_none()
        # The provider may have left out the ISRC when the recording was first seen, as Spotify did for a month in 2026.
        # The provider's ID is the same recording, so it takes the ISRC, or joins the recording found by it.
        if known_id is not None and known_id.recording.isrc is None:
            if found is None:
                found = known_id.recording
                found.isrc = isrc
            else:
                _merge(session, known_id.recording, into=found)
    elif known_id is not None:
        found = known_id.recording
    elif local:
        found = _same_local_file(session, item)
    if found is None:
        found = RecordingRow(
            title=item.title,
            isrc=isrc,
            duration_ms=item.duration_ms,
            release_date=item.release_date,
            local=local,
            song=SongRow(),
            credits=[
                CreditRow(position=position, artist=_artist(session, provider, artist))
                for position, artist in enumerate(item.artists)
            ],
        )
        session.add(found)
        session.flush()
        same = _first_of_the_same_song(session, found)
        if same is not None:
            alone = found.song
            found.song = same.song
            session.delete(alone)
            grouped.append((found, same))
    else:
        # Met again on another release, such as a compilation, it's still as old as its earliest.
        found.release_date = domain.earliest_release([found.release_date, item.release_date])
    if item.id is not None and known_id is None:
        session.add(RecordingIdRow(recording=found, provider=provider, provider_id=item.id))
    return found


def _first_of_the_same_song(session: Session, recording: RecordingRow) -> RecordingRow | None:
    """The first other recording, by identity, that's one song automatically with the recording.

    Only a recording crediting one of its artists can be.
    """
    credited = select(CreditRow.recording_id).where(
        CreditRow.artist_id.in_([credit.artist_id for credit in recording.credits])
    )
    others = _plain_recordings(session, RecordingRow.id.in_(credited), RecordingRow.id != recording.id)
    found = _as_recording(recording)
    same = next((other for other in others if domain.same_song_automatically(found, other)), None)
    return None if same is None else session.get_one(RecordingRow, same.id)


def _same_local_file(session: Session, track: music_library.Track) -> RecordingRow | None:
    """The local file a track plays, when it's been played before: the one with the same title, the same artists by
    name and in order, and the same length. A local file has no ID or ISRC to be matched by.
    """
    names = tuple(artist.name for artist in track.artists)
    for recording in _plain_recordings(
        session,
        RecordingRow.local.is_(True),
        RecordingRow.title == track.title,
        RecordingRow.duration_ms.is_not_distinct_from(track.duration_ms),
    ):
        if tuple(artist.name for artist in recording.artists) == names:
            return session.get_one(RecordingRow, recording.id)
    return None


def _plain_recordings(session: Session, *conditions: ColumnElement[bool]) -> list[domain.Recording]:
    """The recordings meeting the conditions, by identity, each with its artists in credited order, read in one query
    rather than loaded as rows: grouping compares each recording with many others, and loading them all as rows is slow.
    """
    rows = session.execute(
        select(
            RecordingRow.id,
            RecordingRow.song_id,
            RecordingRow.title,
            RecordingRow.isrc,
            RecordingRow.duration_ms,
            RecordingRow.release_date,
            RecordingRow.local,
            CreditRow.position,
            ArtistRow.id,
            ArtistRow.name,
        )
        .select_from(RecordingRow)
        # Joined by their foreign keys.
        .outerjoin(CreditRow)
        .outerjoin(ArtistRow)
        .where(*conditions)
    )
    details: dict[int, tuple[int, str, str | None, int | None, str | None, bool]] = {}
    artists_by_position: dict[int, dict[int, domain.Artist]] = {}
    for recording, song, title, isrc, duration_ms, release_date, local, position, artist, name in rows:
        details[recording] = (song, title, isrc, duration_ms, release_date, local)
        credited = artists_by_position.setdefault(recording, {})
        if artist is not None:
            credited[position] = domain.Artist(id=artist, name=name)
    return [
        domain.Recording(
            id=recording,
            song=song,
            title=title,
            artists=tuple(artist for _, artist in sorted(artists_by_position[recording].items())),
            isrc=isrc,
            duration_ms=duration_ms,
            release_date=release_date,
            local=local,
        )
        for recording, (song, title, isrc, duration_ms, release_date, local) in sorted(details.items())
    ]


def _merge(session: Session, recording: RecordingRow, *, into: RecordingRow) -> None:
    """Make every track, provider ID and kept-apart pair of a recording another's, group their songs unless the DJ has
    kept them apart, and delete the recording, and its song if that has no other recording.
    """
    for track in session.scalars(select(TrackRow).where(TrackRow.recording_id == recording.id)):
        track.recording = into
    for link in session.scalars(select(RecordingIdRow).where(RecordingIdRow.recording_id == recording.id)):
        link.recording = into
    into.release_date = domain.earliest_release([into.release_date, recording.release_date])
    # What it was kept apart from, the recording it joins is kept apart from, except itself.
    pairs = session.scalars(
        select(KeptApartRow).where(
            (KeptApartRow.recording_id == recording.id) | (KeptApartRow.other_recording_id == recording.id)
        )
    ).all()
    for pair in pairs:
        session.delete(pair)
    session.flush()
    for pair in pairs:
        other = pair.other_recording_id if pair.recording_id == recording.id else pair.recording_id
        if other != into.id:
            _keep_apart(session, into.id, other)
    # The same recording is the same song, so their songs are one, unless the DJ has kept them apart.
    _group(session, into, recording)
    song = session.get_one(SongRow, recording.song_id)
    session.delete(recording)
    _drop_if_empty(session, song)


def _drop_if_empty(session: Session, song: SongRow) -> None:
    """Delete a song no recording is of any more."""
    session.flush()
    if not session.scalar(select(exists().where(RecordingRow.song_id == song.id))):
        session.delete(song)


def _isrc(isrc: str | None) -> str | None:
    """An ISRC as SetLedger compares it: upper case, without spaces at either end. None for an empty one."""
    return (isrc or "").strip().upper() or None


def _artist(session: Session, provider: str, artist: music_library.Artist) -> ArtistRow:
    """The artist a provider credits, matched by their provider ID, and added when they're new.

    An artist with no provider ID, as a local file's, is a new artist each time.
    """
    if artist.id is not None:
        known = session.scalars(
            select(ArtistIdRow).where(ArtistIdRow.provider == provider, ArtistIdRow.provider_id == artist.id)
        ).one_or_none()
        if known is not None:
            return known.artist
    found = ArtistRow(name=artist.name)
    session.add(found)
    if artist.id is not None:
        session.add(ArtistIdRow(artist=found, provider=provider, provider_id=artist.id))
    return found
