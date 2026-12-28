"""The archive's storage: SQLite through SQLAlchemy's typed ORM, with Alembic migrations run whenever it's opened.

Recordings and artists have SetLedger's own identity. Each provider's IDs for them are kept in their own tables, so a
new provider needs no change to the schema.
"""

import contextlib
import sqlite3
from collections.abc import Generator, Iterable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import platformdirs
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, Engine, ForeignKey, MetaData, UniqueConstraint, create_engine, event, select
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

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


class RecordingRow(Base):
    __tablename__ = "recordings"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    isrc: Mapped[str | None] = mapped_column(unique=True)
    duration_ms: Mapped[int | None]
    release_date: Mapped[str | None]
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


def default_path() -> Path:
    """The archive in the user's data folder."""
    return platformdirs.user_data_path("setledger", ensure_exists=True) / "archive.db"


class StorageError(Exception):
    """The archive can't be opened, for example because the file isn't an archive."""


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
    with archive.engine.begin() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
        if current == script.get_current_head():
            return
        if current is not None and current not in known:
            raise StorageError(f"the archive {archive.path} is from a newer version of SetLedger: update SetLedger")
        if existed:
            archive.backup()
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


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
    ) -> str | None:
        """Store a set with its playlist and its items. Its venue must be a standard name.

        The name its playlist is corrected to, when the playlist's own name doesn't name the set exactly: it waits to be
        given in the provider. None when there's no correction.
        """
        corrected = None if playlist.name == name.playlist_name() else name.playlist_name()
        with self._session() as session, session.begin():
            stored = _set_row(session, provider, name, items)
            stored.playlists = [
                PlaylistRow(
                    provider=provider,
                    provider_id=playlist.id,
                    name=playlist.name,
                    change_marker=playlist.change_marker,
                    name_to_push=corrected,
                )
            ]
        return corrected

    def preview_set(
        self, provider: str, name: SetName, items: Sequence[music_library.Item]
    ) -> tuple[domain.Recording | domain.Episode | domain.UnknownTrack, ...]:
        """What each position of a set would hold if it were stored, recordings and artists matched as storing matches
        them, without storing anything. Its venue must be a standard name.
        """
        with self._session() as session:
            session.begin()
            try:
                stored = _set_row(session, provider, name, items)
                session.flush()
                return tuple(_as_item(track) for track in stored.tracks)
            finally:
                session.rollback()

    def corrected_names(self) -> list[tuple[str, str]]:
        """Each playlist whose name SetLedger has corrected, by its name, with the name waiting to be given to it."""
        with self._session() as session:
            rows = session.execute(
                select(PlaylistRow.name, PlaylistRow.name_to_push)
                .where(PlaylistRow.name_to_push.is_not(None))
                .order_by(PlaylistRow.name)
            )
            return [(name, corrected) for name, corrected in rows if corrected is not None]

    def sets(self, today: date) -> list[domain.Set]:
        """Every set, by set date and then venue, with its status on the given day."""
        with self._session() as session:
            rows = session.scalars(select(SetRow).join(SetRow.venue).order_by(SetRow.set_date, VenueRow.name))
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


def _set_row(session: Session, provider: str, name: SetName, items: Sequence[music_library.Item]) -> SetRow:
    """A set added to the session with its items, its recordings and artists matched or added."""
    venue = session.scalars(select(VenueRow).where(VenueRow.name == name.venue)).one()
    stored = SetRow(venue=venue, set_date=name.set_date, theme=name.theme)
    session.add(stored)
    # One at a time, so each track is in the session when the next recording is looked up.
    for position, item in enumerate(items):
        stored.tracks.append(
            TrackRow(
                position=position,
                kind=_KINDS[type(item)],
                recording=_recording(session, provider, item),
                episode_title=item.title if isinstance(item, music_library.Episode) else None,
            )
        )
    return stored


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
    row = track.recording
    return domain.Recording(
        id=row.id,
        title=row.title,
        artists=tuple(domain.Artist(id=credit.artist.id, name=credit.artist.name) for credit in row.credits),
        isrc=row.isrc,
        duration_ms=row.duration_ms,
        release_date=row.release_date,
    )


def _recording(session: Session, provider: str, item: music_library.Item) -> RecordingRow | None:
    """The recording a track plays, matched by its ISRC, or by its provider ID when it has no ISRC, and added when it's new.

    None for an item that isn't a track.
    """
    if not isinstance(item, music_library.Track):
        return None
    isrc = _isrc(item.isrc)
    known_id = None
    if item.id is not None:
        known_id = session.scalars(
            select(RecordingIdRow).where(RecordingIdRow.provider == provider, RecordingIdRow.provider_id == item.id)
        ).one_or_none()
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
    if found is None:
        found = RecordingRow(
            title=item.title,
            isrc=isrc,
            duration_ms=item.duration_ms,
            release_date=item.release_date,
            credits=[
                CreditRow(position=position, artist=_artist(session, provider, artist))
                for position, artist in enumerate(item.artists)
            ],
        )
        session.add(found)
    if item.id is not None and known_id is None:
        session.add(RecordingIdRow(recording=found, provider=provider, provider_id=item.id))
    return found


def _merge(session: Session, recording: RecordingRow, *, into: RecordingRow) -> None:
    """Make every track and provider ID of a recording another's, and delete it."""
    for track in session.scalars(select(TrackRow).where(TrackRow.recording_id == recording.id)):
        track.recording = into
    for link in session.scalars(select(RecordingIdRow).where(RecordingIdRow.recording_id == recording.id)):
        link.recording = into
    session.delete(recording)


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
