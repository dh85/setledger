"""Artists, recordings and songs: matching what a provider credits with what the archive holds, and grouping recordings
into songs.

Archive's methods of the same names say what each function does.
"""

import itertools
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnElement, delete, exists, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, aliased

from setledger import domain, music_library
from setledger.storage.database import RecordingNotFound, SongNotFound
from setledger.storage.models import (
    ArtistIdRow,
    ArtistRow,
    CreditRow,
    KeptApartRow,
    RecordingIdRow,
    RecordingRow,
    SongRow,
    TrackRow,
)


@dataclass(frozen=True)
class GroupedRecording:
    """A new recording grouped automatically into another's song."""

    recording: domain.Recording
    with_recording: domain.Recording


@dataclass(frozen=True)
class MergedRecording:
    """A recording that turned out to be the same as another, which has taken its place."""

    gone: int
    """The identity it had. A recording added later can be given the same one."""
    into: domain.Recording
    taken_out: bool
    """Whether that took the other out of the song it was in, as the DJ's answers keep it apart from that song."""
    left: tuple[domain.Recording, ...]
    """A recording left in each song that one of the two was in and the other, now standing for both, isn't."""


type SongChange = GroupedRecording | MergedRecording
"""What storing a track did to the songs, besides adding a recording."""


def group_songs(session: Session) -> list[tuple[domain.Recording, domain.Recording]]:
    # Linking a local file can delete the DJ's last answer, so none left doesn't show that none was given. But the file
    # then shares a song, as no recording from before songs does.
    recordings_of_one_song = select(RecordingRow.song_id).group_by(RecordingRow.song_id).having(func.count() > 1)
    if session.scalar(select(or_(exists().select_from(KeptApartRow), recordings_of_one_song.exists()))):
        return []
    grouped: list[tuple[int, int]] = []
    by_artists: dict[frozenset[int], list[domain.Recording]] = {}
    for found in plain_recordings(session):
        # The first recording of each song so far. The rest are one song automatically with whatever it is.
        firsts = by_artists.setdefault(frozenset(artist.id for artist in found.artists), [])
        same = next((first for first in firsts if domain.same_song_automatically(found, first)), None)
        if same is None:
            firsts.append(found)
        else:
            _group(session, session.get_one(RecordingRow, same.id), session.get_one(RecordingRow, found.id))
            grouped.append((found.id, same.id))
    session.flush()
    return [
        (
            as_recording(session.get_one(RecordingRow, moved)),
            as_recording(session.get_one(RecordingRow, other)),
        )
        for moved, other in grouped
    ]


def near_misses(
    recordings: Iterable[domain.Recording], apart: set[frozenset[int]]
) -> list[tuple[domain.Recording, domain.Recording]]:
    """The near-misses between the recordings, given each two songs the DJ has kept apart.

    Two recordings that are one song automatically, but are in different songs, are one too: the DJ's answers left them
    there, so only the DJ can say.

    It takes no session, so the archive isn't held while it compares them.
    """
    by_artists: dict[frozenset[domain.Artist], list[domain.Recording]] = {}
    by_lead_artist: dict[domain.Artist, list[domain.Recording]] = {}
    for recording in recordings:
        if recording.artists:
            by_artists.setdefault(frozenset(recording.artists), []).append(recording)
            by_lead_artist.setdefault(recording.artists[0], []).append(recording)
    found: dict[frozenset[int], tuple[domain.Recording, domain.Recording]] = {}
    to_compare = [(domain.same_song_automatically, group) for group in by_artists.values()]
    to_compare += [(domain.near_miss, group) for group in by_lead_artist.values()]
    for could_be_one_song, group in to_compare:
        for first, second in itertools.combinations(group, 2):
            songs = frozenset({first.song, second.song})
            if len(songs) == 2 and songs not in apart and songs not in found and could_be_one_song(first, second):
                found[songs] = (first, second)
    return sorted(found.values(), key=lambda pair: (pair[0].id, pair[1].id))


def songs(session: Session, recordings: Iterable[int]) -> tuple[dict[int, int], set[frozenset[int]]]:
    wanted = set(recordings)
    rows = session.execute(select(RecordingRow.id, RecordingRow.song_id).where(RecordingRow.id.in_(wanted)))
    return dict(rows.all()), songs_kept_apart(session)


def answer_near_misses(session: Session, answers: Iterable[tuple[int, int, bool]]) -> list[tuple[int, int]]:
    answers = list(answers)
    for first, second, same in answers:
        if not same:
            _keep_apart(session, first, second)
    session.flush()
    refused: list[tuple[int, int]] = []
    for first, second, same in answers:
        if same:
            one, other = session.get_one(RecordingRow, first), session.get_one(RecordingRow, second)
            _group(session, one, other)
            if one.song_id != other.song_id:
                refused.append((first, second))
    return refused


def recordings_of_its_song(session: Session, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
    found = session.get(RecordingRow, recording)
    if found is None:
        raise RecordingNotFound(f"the archive holds no recording {recording}")
    others = plain_recordings(session, RecordingRow.song_id == found.song_id, RecordingRow.id != recording)
    return as_recording(found), others


def ungroup(session: Session, recording: int) -> tuple[domain.Recording, bool]:
    found = session.get_one(RecordingRow, recording)
    others = session.scalars(
        select(RecordingRow.id).where(RecordingRow.song_id == found.song_id, RecordingRow.id != recording)
    ).all()
    if others:
        for other in others:
            _keep_apart(session, recording, other)
        found.song = SongRow()
        session.flush()
    return as_recording(found), bool(others)


def is_linked(session: Session, recording: int, song: int) -> bool:
    found = session.get(RecordingRow, recording)
    if found is None:
        raise RecordingNotFound(f"the archive holds no recording {recording}")
    if not found.local:
        raise ValueError(f"recording {recording}, {found.title!r}, isn't a local file")
    if session.get(SongRow, song) is None:
        raise SongNotFound(f"the archive holds no song {song}")
    return found.song_id == song


def link_local_file(session: Session, recording: int, song: int) -> None:
    found = session.get_one(RecordingRow, recording)
    # The link is the DJ's newer answer about the file and that song's recordings.
    of_the_song = select(RecordingRow.id).where(RecordingRow.song_id == song, RecordingRow.id != recording)
    session.execute(
        delete(KeptApartRow).where(
            _kept_apart_pairs_of(recording),
            or_(KeptApartRow.recording_id.in_(of_the_song), KeptApartRow.other_recording_id.in_(of_the_song)),
        )
    )
    alone = found.song
    found.song = session.get_one(SongRow, song)
    _drop_if_empty(session, alone)


def recording(
    session: Session,
    provider: str,
    item: music_library.Item,
    changes: list[SongChange],
) -> RecordingRow | None:
    """The recording a track plays, added when it's new.

    A provider ID seen before always means the same recording, even if the provider later gives it another ISRC. An ID
    that hasn't been seen is matched through its ISRC, and a recording first seen without an ISRC takes the one that
    appears, or joins the recording that has it. A track with neither, as every local file is, is matched by its
    details.

    A new recording is grouped into the song of the first recording it's one song with automatically. Otherwise it's its
    own song. Each grouping and merge is added to changes as it happens. None for an item that isn't a track.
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
    if known_id is not None and (isrc is None or known_id.recording.isrc is not None):
        # The provider may have given it another ISRC since. The recording keeps its first, as its other IDs may still
        # come with that one.
        found = known_id.recording
    elif isrc is not None:
        found = session.scalars(select(RecordingRow).where(RecordingRow.isrc == isrc)).one_or_none()
        # The provider may have left out the ISRC when the recording was first seen, as Spotify did for a month in 2026.
        # The provider's ID is the same recording, so it takes the ISRC, or joins the recording found by it.
        if known_id is not None:
            if found is None:
                found = known_id.recording
                found.isrc = isrc
            else:
                changes.append(_merge(session, known_id.recording, into=found))
    elif item.id is None:
        found = _with_the_same_details(session, item)
    if found is None:
        found = RecordingRow(
            title=item.title,
            isrc=isrc,
            duration_ms=item.duration_ms,
            release_date=item.release_date,
            local=item.local,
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
            session.flush()
            changes.append(GroupedRecording(as_recording(found), as_recording(same)))
    else:
        # Met again on another release, such as a compilation, it's still as old as its earliest.
        found.release_date = domain.earliest_release([found.release_date, item.release_date])
    if item.id is not None and known_id is None:
        session.add(RecordingIdRow(recording=found, provider=provider, provider_id=item.id))
    return found


def _with_the_same_details(session: Session, track: music_library.Track) -> RecordingRow | None:
    """The first recording added with a track's title, artists by name and in order, and length, for a track with no ID
    or ISRC to be matched by. A local file is matched only with local files, and a streamed track only with streamed
    recordings.
    """
    names = tuple(artist.name for artist in track.artists)
    for recording in plain_recordings(
        session,
        RecordingRow.local.is_(track.local),
        RecordingRow.title == track.title,
        RecordingRow.duration_ms.is_not_distinct_from(track.duration_ms),
    ):
        if tuple(artist.name for artist in recording.artists) == names:
            return session.get_one(RecordingRow, recording.id)
    return None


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


def _isrc(isrc: str | None) -> str | None:
    """An ISRC as SetLedger compares it: upper case, without spaces at either end. None for an empty one."""
    return (isrc or "").strip().upper() or None


def _merge(session: Session, recording: RecordingRow, *, into: RecordingRow) -> MergedRecording:
    """Make every track, provider ID and kept-apart pair of a recording another's, and delete the recording.

    Their songs are grouped, unless the DJ has kept any of their recordings apart. Then the recording left goes in the
    first of these holding nothing it's kept apart from: its song, the deleted recording's, or a song of its own. Of
    each song it's not in that either was, the recording returned is one it's kept apart from, if there is one.
    """
    gone, songs = recording.id, (into.song_id, recording.song_id)
    for track in session.scalars(select(TrackRow).where(TrackRow.recording_id == recording.id)):
        track.recording = into
    for link in session.scalars(select(RecordingIdRow).where(RecordingIdRow.recording_id == recording.id)):
        link.recording = into
    into.release_date = domain.earliest_release([into.release_date, recording.release_date])
    # What it was kept apart from, the recording it joins is kept apart from, except itself.
    pairs = session.scalars(select(KeptApartRow).where(_kept_apart_pairs_of(recording.id))).all()
    for pair in pairs:
        session.delete(pair)
    session.flush()
    for pair in pairs:
        other = pair.other_recording_id if pair.recording_id == recording.id else pair.recording_id
        if other != into.id:
            _keep_apart(session, into.id, other)
    if _kept_apart_from_its_song(session, into):
        into.song = recording.song
        session.flush()
        if _kept_apart_from_its_song(session, into):
            into.song = SongRow()
    else:
        _group(session, into, recording)
    session.delete(recording)
    session.flush()
    # A song grouped into the other has no recordings left.
    left = [plain_recordings(session, RecordingRow.song_id == song) for song in songs if song != into.song_id]
    now_apart = session.scalars(select(KeptApartRow).where(_kept_apart_pairs_of(into.id)))
    kept_apart = {recording_id for pair in now_apart for recording_id in (pair.recording_id, pair.other_recording_id)}
    return MergedRecording(
        gone=gone,
        into=as_recording(into),
        taken_out=into.song_id != songs[0],
        left=tuple(next((other for other in others if other.id in kept_apart), others[0]) for others in left if others),
    )


def _kept_apart_from_its_song(session: Session, recording: RecordingRow) -> bool:
    """Whether the DJ has kept a recording apart from another of its song, as only a merge can leave it."""
    return frozenset({recording.song_id}) in songs_kept_apart(session)


def _first_of_the_same_song(session: Session, recording: RecordingRow) -> RecordingRow | None:
    """The first other recording, by identity, that's one song automatically with the recording.

    Only a recording crediting one of its artists can be.
    """
    credited = select(CreditRow.recording_id).where(
        CreditRow.artist_id.in_([credit.artist_id for credit in recording.credits])
    )
    others = plain_recordings(session, RecordingRow.id.in_(credited), RecordingRow.id != recording.id)
    found = as_recording(recording)
    same = next((other for other in others if domain.same_song_automatically(found, other)), None)
    return None if same is None else session.get_one(RecordingRow, same.id)


def _group(session: Session, first: RecordingRow, second: RecordingRow) -> None:
    """Make every recording of the second recording's song one of the first's song, unless they're one song already or
    the DJ has kept them apart.
    """
    keep, other = first.song_id, second.song_id
    if keep == other or frozenset({keep, other}) in songs_kept_apart(session):
        return
    # Moved by the relationship, not the column, so no row loaded earlier is left holding the song that goes.
    kept = session.get_one(SongRow, keep)
    for recording in session.scalars(select(RecordingRow).where(RecordingRow.song_id == other)):
        recording.song = kept
    session.flush()
    session.delete(session.get_one(SongRow, other))


def _keep_apart(session: Session, first: int, second: int) -> None:
    """Remember that two recordings are of different songs, once however often it's said."""
    low, high = sorted((first, second))
    session.execute(insert(KeptApartRow).values(recording_id=low, other_recording_id=high).on_conflict_do_nothing())


def _kept_apart_pairs_of(recording: int) -> ColumnElement[bool]:
    """Whether a kept-apart pair has the recording in it, as either of the two."""
    return or_(KeptApartRow.recording_id == recording, KeptApartRow.other_recording_id == recording)


def songs_kept_apart(session: Session) -> set[frozenset[int]]:
    """Each two songs the DJ has kept apart, by their identities."""
    first, second = aliased(RecordingRow), aliased(RecordingRow)
    rows = session.execute(
        select(first.song_id, second.song_id)
        .select_from(KeptApartRow)
        .join(first, first.id == KeptApartRow.recording_id)
        .join(second, second.id == KeptApartRow.other_recording_id)
    )
    return {frozenset(songs) for songs in rows}


def _drop_if_empty(session: Session, song: SongRow) -> None:
    """Delete a song no recording is of any more."""
    session.flush()
    if not session.scalar(select(exists().where(RecordingRow.song_id == song.id))):
        session.delete(song)


def plain_recordings(session: Session, *conditions: ColumnElement[bool]) -> list[domain.Recording]:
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


def as_recording(row: RecordingRow) -> domain.Recording:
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
