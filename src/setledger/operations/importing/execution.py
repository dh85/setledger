"""The import from history: choosing the set playlists, reading and storing each, then asking about near-misses."""

import dataclasses
from collections.abc import Callable, Sequence
from datetime import date

from setledger import domain
from setledger.domain import SetName, Status, status_on
from setledger.music_library import (
    Episode,
    Item,
    MusicLibrary,
    MusicVideo,
    Playlist,
    UnavailableItem,
    UnreadablePlaylist,
)
from setledger.operations.grouping import NearMiss, NearMissQueue
from setledger.operations.importing.questions import Asker, KeepEpisode, NearMisses, ReplaceUnavailable, SongTwice
from setledger.operations.importing.results import (
    AskingNearMisses,
    Grouped,
    HoldsMusicVideos,
    ImportSummary,
    LeadArtistTwice,
    Reading,
    Separated,
    Unreadable,
)
from setledger.operations.importing.selection import ImportPlan, NamedSet, plan_import
from setledger.operations.names import CorrectedName
from setledger.storage import Archive, MergedRecording, SongChange


def import_from_history(
    archive: Archive,
    library: MusicLibrary,
    ask: Asker,
    today: date,
    progress: Callable[[Reading | AskingNearMisses], object] = lambda _: None,
) -> ImportSummary:
    """Import every playlist the DJ owns whose name strictly names a set, after backing up the archive, then group
    recordings into songs.

    The DJ confirms new venue names before any set is stored. A set or playlist the archive already holds is left as it
    is. Progress is told of each set playlist just before it's read, and of near-misses just before the first is asked.
    While something else is changing the archive, it's refused with ArchiveInUse.
    """
    with archive.hold():
        archive.backup()
        plan = plan_import(archive, library, ask)
        # Recordings archived before songs are grouped as a new one would be. In any other archive, two that match can be
        # separate because of the DJ's answers, so they're asked about with the near-misses instead.
        grouped = [Grouped(recording, with_recording) for recording, with_recording in archive.group_songs()]
        run = _ImportRun(archive, library, ask, today, plan, grouped)
        for number, (name, playlist) in enumerate(plan.sets, start=1):
            progress(Reading(number, len(plan.sets), playlist.name, run.summary()))
            run.read_set(name, playlist)
        # Asked once every set is read, so every recording is known.
        near_misses = NearMissQueue(archive)
        while batch := near_misses.next_batch():
            # Told before every batch, so a stop at any batch reports the near-misses overruled before it.
            progress(AskingNearMisses(run.summary()))
            run.overruled.extend(near_misses.answer(batch, ask.resolve_near_misses(NearMisses(tuple(batch)))))
            run.near_misses_for_later = len(near_misses.later_songs)
            # The DJ can say that two recordings a merge separated are one song.
            run.songs.match_songs()
        return run.summary()


class _ImportRun:
    """The part of an import that reads the set playlists, and what it has done so far."""

    def __init__(
        self,
        archive: Archive,
        library: MusicLibrary,
        ask: Asker,
        today: date,
        plan: ImportPlan,
        grouped: list[Grouped],
    ) -> None:
        self._archive = archive
        self._library = library
        self._ask = ask
        self._today = today
        self._plan = plan
        self.songs = _SongReport(archive, grouped)
        self._imported: list[NamedSet] = []
        self._corrected: list[CorrectedName] = []
        self._unreadable: list[Unreadable] = []
        self._with_unknown_tracks: list[str] = []
        self._to_replace: list[str] = []
        self._with_music_videos: list[HoldsMusicVideos] = []
        self._left_out_as_mistakes: list[Playlist] = []
        self._songs_twice_for_later: list[Playlist] = []
        self._lead_artists_twice: list[LeadArtistTwice] = []
        self.near_misses_for_later = 0
        self.overruled: list[NearMiss] = []

    def read_set(self, name: SetName, playlist: Playlist) -> None:
        """Read a set playlist and store its set, unless it's to be left out.

        A set is stored as soon as it's read, so a failure part way keeps the sets read before it. A playlist that
        can't be read is left out, so it can't hold up the rest. Any other error is about the whole library, so it
        stops the import rather than wait on every playlist left.
        """
        try:
            items = self._library.items(playlist.id)
        except UnreadablePlaylist as error:
            self._unreadable.append(Unreadable(playlist.name, str(error)))
            return
        # Nothing is asked about a set that waits for the DJ to swap in a song, as it's read again next time.
        if videos := _positions(items, MusicVideo):
            self._with_music_videos.append(HoldsMusicVideos(playlist.name, videos))
            return
        positions = _positions(items, UnavailableItem)
        # An imported playlist isn't read again, so a set the DJ will mend waits until it's mended.
        if positions and self._ask.can_replace_unavailable(ReplaceUnavailable(playlist.name, positions)):
            self._to_replace.append(playlist.name)
            return
        mistakes: frozenset[int] = frozenset()
        warnings: list[LeadArtistTwice] = []
        if status_on(name.set_date, self._today) is Status.PERFORMED:
            preview = self._archive.preview_set(self._library.provider, name, items)
            found = _mistaken_repeats(preview, playlist, self._ask)
            if found is None:
                self._songs_twice_for_later.append(playlist)
                return
            mistakes = found
            # What's left out as a mistake is only ever a song held again, so it can't change who leads twice.
            warnings = [LeadArtistTwice(playlist.name, artist.name) for artist in domain.repeated_lead_artists(preview)]
        # Each episode is put to the DJ by its position in the playlist, as they see it.
        kept = [
            item
            for at, item in enumerate(items, start=1)
            if at not in mistakes
            and (not isinstance(item, Episode) or self._ask.keep_episode(KeepEpisode(playlist.name, at, item.title)))
        ]
        stored = self._archive.add_set(self._library.provider, name, playlist, kept)
        # Only a set that's stored is reported, so one left for later isn't called imported.
        self._imported.append((name, playlist))
        self.songs.follow(stored.changes)
        if positions:
            self._with_unknown_tracks.append(playlist.name)
        if len(kept) < len(items):
            self._left_out_as_mistakes.append(playlist)
        self._lead_artists_twice.extend(warnings)
        if stored.corrected is not None:
            self._corrected.append(CorrectedName(playlist.name, stored.corrected))

    def summary(self) -> ImportSummary:
        """What the import has done so far."""
        plan = self._plan
        statuses = [status_on(name.set_date, self._today) for name, _ in self._imported]
        stored = {playlist.id for _, playlist in self._imported}
        not_chosen = plan.duplicates.not_chosen.items()
        return ImportSummary(
            performed=statuses.count(Status.PERFORMED),
            planned=statuses.count(Status.PLANNED),
            already_archived=sum(playlist.id in plan.archived for playlist in plan.owned),
            changed_since_import=sum(
                playlist.id in plan.archived and _changed(plan.archived[playlist.id], playlist.change_marker)
                for playlist in plan.owned
            ),
            unconfirmed_venue=_names(plan.unconfirmed_venue),
            unconfirmed_theme=_names(plan.unconfirmed_theme),
            unreadable_listings=plan.unreadable_listings,
            # Until the playlist chosen for a duplicate set is imported, the others wait with it for the next import.
            duplicates=_names(
                [
                    *plan.duplicates.for_later,
                    *(other for chosen_id, others in not_chosen if chosen_id not in stored for other in others),
                ]
            ),
            not_chosen=_names([other for chosen_id, others in not_chosen if chosen_id in stored for other in others]),
            set_already_archived=_names(plan.set_already_archived),
            unreadable=tuple(self._unreadable),
            with_unknown_tracks=tuple(self._with_unknown_tracks),
            to_replace=tuple(self._to_replace),
            with_music_videos=tuple(self._with_music_videos),
            left_out_as_mistakes=_names(self._left_out_as_mistakes),
            songs_twice_for_later=_names(self._songs_twice_for_later),
            lead_artists_twice=tuple(sorted(self._lead_artists_twice, key=lambda found: found.name)),
            undated=plan.undated,
            not_owned=plan.not_owned,
            not_a_set=plan.odd_names.not_a_set,
            odd_names_for_later=_names(plan.odd_names.for_later),
            corrected=tuple(sorted(self._corrected, key=lambda found: found.name)),
            grouped=tuple(self.songs.grouped),
            separated=tuple(self.songs.separated),
            near_misses_for_later=self.near_misses_for_later,
            overruled=tuple(self.overruled),
        )


class _SongReport:
    """The groupings and separations an import reports, kept true as later merges change what they did.

    It follows each change in turn, since a recording added after a merge can be given the identity of the one that's
    gone.
    """

    def __init__(self, archive: Archive, grouped: list[Grouped]) -> None:
        self._archive = archive
        self.grouped = grouped
        self.separated: list[Separated] = []

    def follow(self, changes: Sequence[SongChange]) -> None:
        for change in changes:
            if isinstance(change, MergedRecording):
                self._follow_merge(change)
            else:
                self.grouped.append(Grouped(change.recording, change.with_recording))
        # Once every change is followed, as the archive holds the songs as they are after the last. A grouping alone
        # changes nothing reported before it.
        if any(isinstance(change, MergedRecording) for change in changes):
            self.match_songs()

    def _follow_merge(self, merge: MergedRecording) -> None:
        """Forget the groupings of the recording that's gone, and of the other if it was taken out of its song. Wherever
        else the one that's gone is named, name the other."""
        ended = {merge.gone, merge.into.id} if merge.taken_out else {merge.gone}
        self.grouped = [
            dataclasses.replace(found, with_recording=merge.into) if found.with_recording.id == merge.gone else found
            for found in self.grouped
            if found.recording.id not in ended
        ]
        # The recording taken out has an ISRC, so it's never the one that's gone.
        self.separated = [
            dataclasses.replace(found, from_recording=merge.into) if found.from_recording.id == merge.gone else found
            for found in self.separated
        ]
        self.separated.extend(Separated(merge.into, left) for left in merge.left)

    def match_songs(self) -> None:
        """Name a recording still in the song of each grouped, leaving out any now alone in its song, and leave out
        separations whose recordings are one song after all, or are listed already."""
        pairs = [(found.recording.id, found.with_recording.id) for found in self.grouped]
        pairs += [(found.recording.id, found.from_recording.id) for found in self.separated]
        songs, _ = self._archive.songs(recording for pair in pairs for recording in pair)
        grouped: list[Grouped] = []
        for found in self.grouped:
            recording, partner = found.recording.id, found.with_recording.id
            if recording != partner and songs[recording] == songs[partner]:
                still_there = [found.with_recording]
            else:
                _, still_there = self._archive.recordings_of_its_song(recording)
            grouped.extend(dataclasses.replace(found, with_recording=one) for one in still_there[:1])
        self.grouped = grouped
        self.separated = list(
            {
                (found.recording.id, found.from_recording.id): found
                for found in self.separated
                if songs[found.recording.id] != songs[found.from_recording.id]
            }.values()
        )


def _positions(items: Sequence[Item], kind: type[Item]) -> tuple[int, ...]:
    """Where the items of that kind are, counted from 1 as the DJ sees them."""
    return tuple(position for position, item in enumerate(items, start=1) if isinstance(item, kind))


def _mistaken_repeats(
    tracks: tuple[domain.Recording | domain.Episode | domain.UnknownTrack, ...], playlist: Playlist, ask: Asker
) -> frozenset[int] | None:
    """The positions, counted from 1, that the DJ says are mistakes among the songs a performed set holds more than
    once, each song put to them in turn. None when they leave one for later, and then nothing more is asked.
    """
    mistakes: frozenset[int] = frozenset()
    for recording, repeat in domain.repeated_songs(tracks):
        positions = tuple(position + 1 for position in repeat)
        named = tuple(artist.name for artist in recording.artists if artist.name is not None)
        answer = ask.resolve_song_twice(SongTwice(playlist.name, recording.title, named, positions))
        if answer is None:
            return None
        if not answer < frozenset(positions):
            raise ValueError(
                f"only some of {recording.title!r} at {list(positions)} in {playlist.name!r} can be left out, "
                f"not {sorted(answer)}"
            )
        mistakes |= answer
    return mistakes


def _changed(marker_at_import: str | None, marker_now: str | None) -> bool:
    """Whether a playlist is known to have changed since its import. An unknown change marker says nothing about that."""
    return marker_at_import is not None and marker_now is not None and marker_at_import != marker_now


def _names(playlists: list[Playlist]) -> tuple[str, ...]:
    """The playlists' names, in order, so those for one set come together."""
    return tuple(sorted(playlist.name for playlist in playlists))
