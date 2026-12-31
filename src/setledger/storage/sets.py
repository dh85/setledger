"""Sets, their tracks and the playlists that hold them.

Archive's methods of the same names say what each function does.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from setledger import domain, music_library
from setledger.domain import SetName
from setledger.storage import catalogue
from setledger.storage.models import PlaylistRow, RecordingRow, SetRow, TrackRow, VenueRow


@dataclass(frozen=True)
class StoredSet:
    """What storing a set did besides storing it."""

    corrected: str | None
    """The name its playlist is corrected to, when the playlist's own name doesn't name the set exactly: it waits to be
    given in the provider. None when there's no correction."""
    changes: tuple[catalogue.SongChange, ...]
    """Each new recording grouped automatically, and each recording merged into another, in the order it happened."""


def has_set(session: Session, name: SetName) -> bool:
    found = session.scalar(
        select(SetRow.id).join(SetRow.venue).where(VenueRow.name == name.venue, SetRow.set_date == name.set_date)
    )
    return found is not None


def playlist_change_markers(session: Session, provider: str) -> dict[str, str | None]:
    rows = session.execute(
        select(PlaylistRow.provider_id, PlaylistRow.change_marker).where(PlaylistRow.provider == provider)
    )
    return {provider_id: marker or None for provider_id, marker in rows}


def add_set(
    session: Session,
    provider: str,
    name: SetName,
    playlist: music_library.Playlist,
    items: Sequence[music_library.Item],
) -> StoredSet:
    corrected = None if playlist.name == name.playlist_name() else name.playlist_name()
    changes: list[catalogue.SongChange] = []
    stored = _set_row(session, provider, name, items, changes)
    stored.playlists = [
        PlaylistRow(
            provider=provider,
            provider_id=playlist.id,
            name=playlist.name,
            change_marker=playlist.change_marker or "",
            name_to_push=corrected,
        )
    ]
    session.flush()
    return StoredSet(corrected=corrected, changes=tuple(changes))


def preview_set(
    session: Session, provider: str, name: SetName, items: Sequence[music_library.Item]
) -> tuple[domain.Recording | domain.Episode | domain.UnknownTrack, ...]:
    """What each position of a set would hold. It's added to the session, for the caller to roll back."""
    stored = _set_row(session, provider, name, items, [])
    session.flush()
    return tuple(_as_item(track) for track in stored.tracks)


def corrected_names(session: Session) -> list[tuple[str, str]]:
    rows = session.execute(
        select(PlaylistRow.name, PlaylistRow.name_to_push)
        .where(PlaylistRow.name_to_push.is_not(None))
        .order_by(PlaylistRow.name)
    )
    return [(name, corrected) for name, corrected in rows if corrected is not None]


def set_at(session: Session, venue: str, set_date: date, today: date) -> domain.Set | None:
    row = session.scalar(select(SetRow).join(SetRow.venue).where(VenueRow.name == venue, SetRow.set_date == set_date))
    if row is None:
        return None
    return domain.Set(
        venue=row.venue.name,
        set_date=row.set_date,
        theme=row.theme,
        status=domain.status_on(row.set_date, today),
        tracks=tuple(_as_item(track) for track in row.tracks),
    )


def set_summaries(
    session: Session,
    today: date,
    *,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    theme: str | None = None,
) -> list[domain.SetSummary]:
    wanted: list[ColumnElement[bool]] = []
    if venue is not None:
        wanted.append(VenueRow.name == venue)
    if since is not None:
        wanted.append(SetRow.set_date >= since)
    if until is not None:
        wanted.append(SetRow.set_date <= until)
    if theme is not None:
        wanted.append(SetRow.theme == theme)
    positions = select(func.count()).where(TrackRow.set_id == SetRow.id).scalar_subquery()
    rows = session.execute(
        select(VenueRow.name, SetRow.set_date, SetRow.theme, positions)
        .select_from(SetRow)
        .join(SetRow.venue)
        .where(*wanted)
        .order_by(SetRow.set_date.desc(), VenueRow.name)
    )
    return [
        domain.SetSummary(name, set_date, themed, domain.status_on(set_date, today), count)
        for name, set_date, themed, count in rows
    ]


def placed_recordings(session: Session) -> tuple[list[domain.Recording], list[domain.PlacedRecording]]:
    recordings = {recording.id: recording for recording in catalogue.plain_recordings(session)}
    rows = session.execute(
        select(VenueRow.name, SetRow.set_date, RecordingRow.id)
        .select_from(TrackRow)
        # Joined by their foreign keys.
        .join(SetRow)
        .join(VenueRow)
        .join(RecordingRow)
        .order_by(SetRow.set_date.desc(), VenueRow.name.desc(), TrackRow.position.desc())
    )
    placed = [domain.PlacedRecording(venue, set_date, recordings[recording]) for venue, set_date, recording in rows]
    return list(recordings.values()), placed


def _set_row(
    session: Session,
    provider: str,
    name: SetName,
    items: Sequence[music_library.Item],
    changes: list[catalogue.SongChange],
) -> SetRow:
    """A set added to the session with its items, its recordings and artists matched or added.

    What that did to the songs is added to changes.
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
                recording=catalogue.recording(session, provider, item, changes),
                episode_title=item.title if isinstance(item, music_library.Episode) else None,
            )
        )
    return stored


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
    return catalogue.as_recording(track.recording)
