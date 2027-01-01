"""The archive's tables."""

from datetime import date

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    MetaData,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    # Named constraints, so later migrations can change them by name.
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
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
    __table_args__ = (CheckConstraint("duration_ms >= 0", name="duration_ms"),)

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
    __table_args__ = (CheckConstraint("recording_id < other_recording_id", name="lower_first"),)

    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"), primary_key=True)
    other_recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id"), primary_key=True)


class CreditRow(Base):
    """An artist credited on a recording, at their place in the provider's order."""

    __tablename__ = "credits"
    __table_args__ = (CheckConstraint("position >= 0", name="position"),)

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
    """Empty when it was unknown."""
    name_to_push: Mapped[str | None]
    """The name SetLedger has corrected the playlist's to, waiting to be given it in the provider. None when there's none."""


class TrackRow(Base):
    """A position in a set and the recording played there."""

    __tablename__ = "tracks"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position"),
        CheckConstraint(
            "(kind = 'track' AND recording_id IS NOT NULL AND episode_title IS NULL)"
            " OR (kind = 'episode' AND recording_id IS NULL)"
            " OR (kind = 'unknown' AND recording_id IS NULL AND episode_title IS NULL)",
            name="kind",
        ),
    )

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
    __table_args__ = (
        UniqueConstraint("provider", "provider_id"),
        CheckConstraint("(venue IS NULL) = (set_date IS NULL)", name="venue_and_set_date"),
        CheckConstraint("theme IS NULL OR venue IS NOT NULL", name="theme"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str]
    provider_id: Mapped[str]
    name: Mapped[str]
    """The playlist's name when the DJ answered."""
    venue: Mapped[str | None]
    """The set's venue, as the DJ gave it. None when the DJ said it isn't a set."""
    set_date: Mapped[date | None]
    theme: Mapped[str | None]
