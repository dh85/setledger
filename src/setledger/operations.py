"""The operations: what SetLedger does, driven alike by the command line and the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.
"""

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Protocol

from setledger import domain
from setledger.domain import NotASet, SetName, Status, has_date, parse_set_name, status_on
from setledger.music_library import (
    Episode,
    MusicLibrary,
    Playlist,
    UnavailableItem,
    UnreadableListing,
    UnreadablePlaylist,
)
from setledger.storage import Archive


@dataclass(frozen=True)
class ConfirmVenueNames:
    """Which of these venue names, proposed from the DJ's set playlists, are standard venue names?"""

    names: tuple[str, ...]
    """New venue names, in alphabetical order."""


@dataclass(frozen=True)
class ConfirmThemes:
    """Which of these themes, seen for the first time in the DJ's set playlists, are themes the DJ uses?"""

    themes: tuple[str, ...]
    """New themes, in alphabetical order."""


@dataclass(frozen=True)
class ReplaceUnavailable:
    """Some of this set playlist's items aren't available in the provider. Will the DJ replace them before the next import?

    If so, the set waits for the next import. If not, it's imported with an unknown track at each of those positions.
    """

    name: str
    """The set playlist's name."""
    positions: tuple[int, ...]
    """The unavailable items' positions, counted from 1 as the DJ sees them."""


@dataclass(frozen=True)
class KeepEpisode:
    """This set playlist holds a podcast episode. Is it part of the set, or a mistake?

    If it's part of the set, it keeps its position. If it's a mistake, it's left out, and the tracks after it move up.
    """

    name: str
    """The set playlist's name."""
    position: int
    """The episode's position, counted from 1 as the DJ sees it in the playlist."""
    title: str | None
    """The episode's title. None when it's unknown."""


@dataclass(frozen=True)
class SongTwice:
    """This performed set's playlist holds one song at several positions. Was it played that many times?

    The DJ answers with the positions that are mistakes, which are left out, so the tracks after them move up. None of
    them means it was played at each. Or they leave it for later: then the set is left out, and it's asked about again
    at the next import.
    """

    name: str
    """The set playlist's name."""
    title: str
    artists: tuple[str, ...]
    """The song's named artists, in credited order."""
    positions: tuple[int, ...]
    """Where it comes, counted from 1 as the DJ sees it in the playlist."""


@dataclass(frozen=True)
class OddName:
    """This playlist's name looks like a set's but doesn't fit `<venue> <YYYY.MM.DD>[ (<theme>)]`. Is it a set?

    The DJ answers with the set it is, or that it isn't a set, and the answer is remembered while the playlist keeps this
    name. Or they leave it for later: then it's left out, and asked about again at the next import.
    """

    name: str
    """The playlist's name."""


@dataclass(frozen=True)
class VenueSpelling:
    """The DJ didn't confirm this venue name as a standard name. Is it another spelling of a venue's, such as a typo or a
    former name?

    If the DJ says which venue it is, its sets are filed under that venue, waiting for their playlists to be renamed in
    the provider, and the spelling is remembered. Or they leave it for later: then its sets are left out, and it's asked
    about again at the next import.
    """

    name: str
    """The venue name as the set playlists spell it."""
    venues: tuple[str, ...]
    """Every standard venue name, the most like it first."""


@dataclass(frozen=True)
class ThemeSpelling:
    """The DJ didn't confirm this theme. Is it another spelling of a theme they use, such as a typo?

    If the DJ says which theme it is, its sets are given that theme, waiting for their playlists to be renamed in the
    provider, and the spelling is remembered. Or they leave it for later: then its sets are left out, and it's asked
    about again at the next import.
    """

    theme: str
    """The theme as the set playlists spell it."""
    themes: tuple[str, ...]
    """Every theme the DJ has confirmed, the most like it first."""


@dataclass(frozen=True)
class DuplicateSet:
    """These new playlists all name one set, the venue's on the set date. Which of them is the set?

    Only the playlist the DJ chooses is imported. Or they leave it for later: then none is, and it's asked about again at
    the next import.
    """

    venue: str
    """The set's standard venue name."""
    set_date: date
    names: tuple[str, ...]
    """The playlists' names, ordered by name and then by ID."""
    ids: tuple[str, ...]
    """The provider's IDs for the playlists, in the same order, to tell apart two with one name."""


@dataclass(frozen=True)
class NearMiss:
    """Two recordings by one lead artist, with nearly the same title, that only the DJ can say are one song."""

    first: domain.Recording
    second: domain.Recording


@dataclass(frozen=True)
class NearMisses:
    """Is each of these pairs of recordings one song?

    The DJ answers each: one song, and the songs are grouped; two songs, and they're kept apart; or later, and it's
    asked about again at the next import. Answers are remembered, so a pair answered isn't asked about again.
    """

    pairs: tuple[NearMiss, ...]
    """At most ten, by the recordings' identities."""


NEAR_MISS_BATCH = 10
"""The most near-misses put to the DJ at once."""
_NEAR_MISSES_READ = 100
"""How many near-misses are read at a time to fill a batch."""


class Asker(Protocol):
    """Puts an operation's questions to the DJ and gives back the answers."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        """The proposed names the DJ confirms as standard venue names."""
        ...

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        """The proposed themes the DJ confirms."""
        ...

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        """Whether the DJ will replace the set playlist's unavailable items before the next import."""
        ...

    def keep_episode(self, question: KeepEpisode) -> bool:
        """Whether the episode is part of the set, so it keeps its position, rather than being a mistake."""
        ...

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        """The positions of the song that are mistakes, none if it was played at each, or None to decide later.

        At least one of the question's positions must be kept, and every one left out must be one of them. The import
        refuses any other answer with a ValueError, and stores neither that set nor any after it.
        """
        ...

    def resolve_odd_name(self, question: OddName) -> SetName | NotASet | None:
        """The set the playlist is, NotASet if it isn't one, or None to decide later.

        A set must be one a set playlist can be named for: a venue and theme with no space at either end, and a theme
        that isn't empty and holds no brackets. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        """The standard name of the venue the spelling is, or None to decide later.

        It must be one of the question's venues. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        """The confirmed theme the spelling is, or None to decide later.

        It must be one of the question's themes. The import refuses any other with a ValueError, and stores nothing.
        """
        ...

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        """Where the playlist that is the set comes in the question's names, counted from 0, or None to decide later.

        Two playlists can have one name, so the DJ chooses by position. The import refuses a position with no name with
        a ValueError, and stores nothing.
        """
        ...

    def resolve_near_misses(self, question: NearMisses) -> Sequence[bool | None]:
        """For each pair in turn, whether it's one song, or None to decide later.

        The import refuses answers that aren't one for each pair with a ValueError, and stores none of that batch.
        """
        ...


@dataclass(frozen=True)
class Unreadable:
    """A set playlist the import couldn't read, and why."""

    name: str
    reason: str


@dataclass(frozen=True)
class CorrectedName:
    """A set playlist whose name SetLedger has corrected, waiting to be renamed in the provider once SetLedger can."""

    name: str
    """The playlist's name in the provider."""
    corrected: str
    """The name it's to be given."""


@dataclass(frozen=True)
class LeadArtistTwice:
    """A performed set whose playlist holds songs by one lead artist. Only a warning: it was probably a request."""

    name: str
    """The set playlist's name."""
    artist: str | None
    """The lead artist's name. None when they have none."""


@dataclass(frozen=True)
class Grouped:
    """A recording the import grouped into a song automatically, which the DJ can undo."""

    recording: domain.Recording
    with_recording: domain.Recording
    """A recording of the song it was grouped into."""


@dataclass(frozen=True)
class ImportSummary:
    performed: int
    """Performed sets added to the archive."""
    planned: int
    """Planned sets added to the archive."""
    already_archived: int
    """Set playlists the archive already held."""
    unconfirmed_venue: tuple[str, ...]
    """Set playlists left out because the DJ didn't confirm their venue name, by name."""
    duplicates: tuple[str, ...]
    """Set playlists left out because another new playlist names the same set, by name: the DJ left choosing for later,
    or the playlist they chose wasn't imported this time. Either way they're asked to choose at the next import."""
    changed_since_import: int
    """Set playlists in the archive that have changed in the provider since they were imported."""
    set_already_archived: tuple[str, ...] = ()
    """Set playlists left out because they name a set the archive already holds from another playlist."""
    unreadable: tuple[Unreadable, ...] = ()
    """Set playlists left out because they couldn't be read, in the provider's order. The next import tries again."""
    with_unknown_tracks: tuple[str, ...] = ()
    """Set playlists imported with unknown tracks where items weren't available, because the DJ couldn't replace them."""
    unreadable_listings: tuple[UnreadableListing, ...] = ()
    """Entries in the list of the DJ's playlists that couldn't be read, so any set playlist among them was skipped."""
    to_replace: tuple[str, ...] = ()
    """Set playlists left out for the DJ to replace their unavailable items. The next import reads them again."""
    undated: int = 0
    """Playlists the DJ owns that were skipped because their names hold no date."""
    unconfirmed_theme: tuple[str, ...] = ()
    """Set playlists left out because the DJ didn't confirm their theme, by name."""
    not_owned: int = 0
    """Playlists skipped because the DJ only follows them."""
    not_a_set: int = 0
    """Playlists skipped because the DJ said their names, though they looked like sets', aren't."""
    odd_names_for_later: tuple[str, ...] = ()
    """Playlists with odd names left out for the DJ to resolve at a later import, by name."""
    corrected: tuple[CorrectedName, ...] = ()
    """Set playlists imported under a corrected name, waiting to be renamed in the provider, by name."""
    not_chosen: tuple[str, ...] = ()
    """Set playlists left out because the DJ chose another playlist for the same set, by name."""
    left_out_as_mistakes: tuple[str, ...] = ()
    """Set playlists imported without the episodes or repeated songs the DJ called mistakes, by name, so they can be
    taken out of the playlists too."""
    songs_twice_for_later: tuple[str, ...] = ()
    """Performed sets' playlists left out because the DJ left a song they hold twice for later, by name."""
    lead_artists_twice: tuple[LeadArtistTwice, ...] = ()
    """Each lead artist of more than one song in a performed set imported, by the playlist's name."""
    grouped: tuple[Grouped, ...] = ()
    """Each recording grouped automatically into a song, in the order grouped, for the DJ to undo any of them."""
    near_misses_for_later: int = 0
    """Near-misses the DJ left for later, to be asked about again at the next import."""
    overruled: tuple[NearMiss, ...] = ()
    """Near-misses the DJ said were one song, left as two because other answers keep the songs apart."""


@dataclass(frozen=True)
class Reading:
    """The import is reading a set playlist: the number-th of total, by its name."""

    number: int
    total: int
    name: str
    so_far: ImportSummary
    """What the import has done before this playlist, so a stop here can still say what it did."""


@dataclass(frozen=True)
class AskingNearMisses:
    """The import has read every set playlist, and is asking about near-misses."""

    so_far: ImportSummary
    """What the import has done before asking, so a stop here can still say what it did."""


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
    """
    archive.backup()
    # A playlist already archived stays as it was imported, even if it's been renamed since: syncing reports changes.
    # So it isn't asked about either.
    archived = archive.playlist_change_markers(library.provider)
    # Each playlist once, though paging can list one twice if another is added meanwhile.
    listed = library.playlists()
    unreadable_listings = tuple(entry for entry in listed if isinstance(entry, UnreadableListing))
    playlists = list({entry.id: entry for entry in listed if isinstance(entry, Playlist)}.values())
    owned = [playlist for playlist in playlists if playlist.owned]
    candidates = [
        (name, playlist)
        for playlist in owned
        if playlist.id not in archived and (name := parse_set_name(playlist.name)) is not None
    ]
    undated = sum(playlist.id not in archived and not has_date(playlist.name) for playlist in owned)
    odd = sorted(
        (
            playlist
            for playlist in owned
            if playlist.id not in archived and parse_set_name(playlist.name) is None and has_date(playlist.name)
        ),
        key=lambda playlist: playlist.name,
    )
    remembered = archive.odd_name_answers(library.provider)
    answered: list[tuple[Playlist, SetName | NotASet]] = []
    for_later: list[Playlist] = []
    not_a_set = 0
    for playlist in odd:
        # An answer holds only for the name it was given for: a renamed playlist is a new question.
        given_for, answer = remembered.get(playlist.id, (None, None))
        if given_for != playlist.name:
            answer = ask.resolve_odd_name(OddName(playlist.name))
            if answer is None:
                for_later.append(playlist)
                continue
            # The set's playlist is to be renamed to name it, so it must be a name that names exactly that set.
            if isinstance(answer, SetName) and parse_set_name(answer.playlist_name()) != answer:
                raise ValueError(f"no set playlist could be named for the answer about {playlist.name!r}: {answer}")
            answered.append((playlist, answer))
        if isinstance(answer, SetName):
            candidates.append((answer, playlist))
        else:
            not_a_set += 1
    # A spelling the DJ has said is a venue's is filed under that venue's standard name, without asking again.
    spellings = archive.venue_spellings()
    candidates = [
        (dataclasses.replace(name, venue=spellings[name.venue]) if name.venue in spellings else name, playlist)
        for name, playlist in candidates
    ]
    known = archive.venue_names()
    proposed = tuple(sorted({name.venue for name, _ in candidates} - known))
    confirmed: frozenset[str] = frozenset()
    if proposed:
        confirmed = ask.confirm_venue_names(ConfirmVenueNames(proposed)) & set(proposed)
        known |= confirmed
    # A name the DJ didn't confirm may be another spelling of a venue's. With no standard name, it can't be.
    new_spellings = _resolve_spellings(
        [name for name in proposed if name not in confirmed],
        known,
        lambda spelling, venues: ask.resolve_venue_spelling(VenueSpelling(spelling, venues)),
    )
    resolved = dict(new_spellings)
    candidates = [
        (dataclasses.replace(name, venue=resolved[name.venue]) if name.venue in resolved else name, playlist)
        for name, playlist in candidates
    ]
    in_known_venue = [(name, playlist) for name, playlist in candidates if name.venue in known]
    # Only the DJ can say which of two playlists for one set is right, so neither is imported until they have. A new
    # playlist for a set the archive already holds is left out.
    set_already_archived = [playlist for name, playlist in in_known_venue if archive.has_set(name)]
    playlists_per_set: dict[tuple[str, date], list[Playlist]] = {}
    for name, playlist in in_known_venue:
        if playlist not in set_already_archived:
            playlists_per_set.setdefault((name.venue, name.set_date), []).append(playlist)
    duplicates: list[Playlist] = []
    # The playlists the DJ didn't choose for a duplicate set, by the ID of the one they chose.
    not_chosen: dict[str, list[Playlist]] = {}
    for (venue, set_date), playlists_for_set in playlists_per_set.items():
        if len(playlists_for_set) > 1:
            # By ID too, so two playlists with one name come in the same order at every import.
            playlists_for_set.sort(key=lambda playlist: (playlist.name, playlist.id))
            names = tuple(playlist.name for playlist in playlists_for_set)
            ids = tuple(playlist.id for playlist in playlists_for_set)
            chosen = ask.resolve_duplicate_set(DuplicateSet(venue, set_date, names, ids))
            if chosen is None:
                duplicates.extend(playlists_for_set)
                continue
            if chosen not in range(len(names)):
                raise ValueError(f"no playlist {chosen} for the duplicate set: {', '.join(names)}")
            not_chosen[ids[chosen]] = playlists_for_set[:chosen] + playlists_for_set[chosen + 1 :]
    left_out = {
        playlist.id
        for playlist in [
            *set_already_archived,
            *duplicates,
            *(other for others in not_chosen.values() for other in others),
        ]
    }
    new = [(name, playlist) for name, playlist in in_known_venue if playlist.id not in left_out]
    # A theme is asked about only for a set that would otherwise be imported now.
    # A spelling the DJ has said is a theme's is given that theme, without asking again.
    new = _respelled_themes(new, archive.theme_spellings())
    known_themes = archive.theme_names()
    new_themes = tuple(sorted({name.theme for name, _ in new if name.theme is not None} - known_themes))
    confirmed_themes: frozenset[str] = frozenset()
    if new_themes:
        confirmed_themes = ask.confirm_themes(ConfirmThemes(new_themes)) & set(new_themes)
        known_themes |= confirmed_themes
    new_theme_spellings = _resolve_spellings(
        [theme for theme in new_themes if theme not in confirmed_themes],
        known_themes,
        lambda spelling, themes: ask.resolve_theme_spelling(ThemeSpelling(spelling, themes)),
    )
    new = _respelled_themes(new, dict(new_theme_spellings))
    unconfirmed_theme = [
        playlist for name, playlist in new if name.theme is not None and name.theme not in known_themes
    ]
    new = [(name, playlist) for name, playlist in new if playlist not in unconfirmed_theme]
    # Nothing is stored until every question before reading is answered.
    archive.remember_odd_names(library.provider, answered)
    archive.add_venues(sorted(confirmed))
    archive.add_venue_spellings(new_spellings)
    archive.add_themes(sorted(confirmed_themes))
    archive.add_theme_spellings(new_theme_spellings)
    # Recordings archived before songs, or before a change to how they're grouped, are grouped as a new one would be.
    grouped = [Grouped(recording, with_recording) for recording, with_recording in archive.group_songs()]
    # Each set is stored as soon as it's read, so a failure part way keeps the sets read before it. A playlist that
    # can't be read is left out, so it can't hold up the rest. Any other error is about the whole library, so it stops
    # the import rather than wait on every playlist left.
    imported: list[SetName] = []
    stored: set[str] = set()
    """The IDs of the playlists imported."""
    corrected: list[CorrectedName] = []
    unreadable: list[Unreadable] = []
    with_unknown_tracks: list[str] = []
    to_replace: list[str] = []
    left_out_as_mistakes: list[Playlist] = []
    songs_twice_for_later: list[Playlist] = []
    lead_artists_twice: list[LeadArtistTwice] = []
    later_pairs: set[tuple[int, int]] = set()
    """The recordings of each near-miss left for later, so it isn't asked about again in this import."""
    later_songs: set[frozenset[int]] = set()
    """The songs, as they are now, of the near-misses left for later that are still to be answered."""
    overruled: list[NearMiss] = []

    def summary() -> ImportSummary:
        statuses = [status_on(name.set_date, today) for name in imported]
        return ImportSummary(
            performed=statuses.count(Status.PERFORMED),
            planned=statuses.count(Status.PLANNED),
            already_archived=sum(playlist.id in archived for playlist in owned),
            changed_since_import=sum(
                playlist.id in archived and archived[playlist.id] != playlist.change_marker for playlist in owned
            ),
            unconfirmed_venue=_names([playlist for name, playlist in candidates if name.venue not in known]),
            unconfirmed_theme=_names(unconfirmed_theme),
            unreadable_listings=unreadable_listings,
            # Until the playlist chosen for a duplicate set is imported, the others wait with it for the next import.
            duplicates=_names(
                [
                    *duplicates,
                    *(other for chosen_id, others in not_chosen.items() if chosen_id not in stored for other in others),
                ]
            ),
            not_chosen=_names(
                [other for chosen_id, others in not_chosen.items() if chosen_id in stored for other in others]
            ),
            set_already_archived=_names(set_already_archived),
            unreadable=tuple(unreadable),
            with_unknown_tracks=tuple(with_unknown_tracks),
            to_replace=tuple(to_replace),
            left_out_as_mistakes=_names(left_out_as_mistakes),
            songs_twice_for_later=_names(songs_twice_for_later),
            lead_artists_twice=tuple(sorted(lead_artists_twice, key=lambda found: found.name)),
            undated=undated,
            not_owned=len(playlists) - len(owned),
            not_a_set=not_a_set,
            odd_names_for_later=_names(for_later),
            corrected=tuple(sorted(corrected, key=lambda found: found.name)),
            grouped=tuple(grouped),
            near_misses_for_later=len(later_songs),
            overruled=tuple(overruled),
        )

    for number, (name, playlist) in enumerate(new, start=1):
        progress(Reading(number, len(new), playlist.name, summary()))
        try:
            items = library.items(playlist.id)
        except UnreadablePlaylist as error:
            unreadable.append(Unreadable(playlist.name, str(error)))
            continue
        positions = tuple(position for position, item in enumerate(items, start=1) if isinstance(item, UnavailableItem))
        # An imported playlist isn't read again, so a set the DJ will mend waits until it's mended.
        if positions and ask.can_replace_unavailable(ReplaceUnavailable(playlist.name, positions)):
            to_replace.append(playlist.name)
            continue
        mistakes: frozenset[int] = frozenset()
        warnings: list[LeadArtistTwice] = []
        if status_on(name.set_date, today) is Status.PERFORMED:
            preview = archive.preview_set(library.provider, name, items)
            found = _mistaken_repeats(preview, playlist, ask)
            if found is None:
                songs_twice_for_later.append(playlist)
                continue
            mistakes = found
            # What's left out as a mistake is only ever a song held again, so it can't change who leads twice.
            warnings = [LeadArtistTwice(playlist.name, artist.name) for artist in domain.repeated_lead_artists(preview)]
        # Each episode is put to the DJ by its position in the playlist, as they see it.
        kept = [
            item
            for at, item in enumerate(items, start=1)
            if at not in mistakes
            and (not isinstance(item, Episode) or ask.keep_episode(KeepEpisode(playlist.name, at, item.title)))
        ]
        stored_set = archive.add_set(library.provider, name, playlist, kept)
        grouped.extend(Grouped(recording, with_recording) for recording, with_recording in stored_set.grouped)
        # Only a set that's stored is reported, so one left for later isn't called imported.
        if positions:
            with_unknown_tracks.append(playlist.name)
        if len(kept) < len(items):
            left_out_as_mistakes.append(playlist)
        lead_artists_twice.extend(warnings)
        imported.append(name)
        stored.add(playlist.id)
        if stored_set.corrected is not None:
            corrected.append(CorrectedName(playlist.name, stored_set.corrected))

    # Asked once every set is read, so every recording is known. They're found once, and read in order, a few at a time:
    # those an earlier answer settled are left out, as grouping two songs can make two near-misses one, or answer one.
    # Each near-miss passed is settled for the rest of the import, since songs only grow and answers stay, so the next
    # batch starts where the last stopped.
    pending = archive.near_misses()
    read = 0

    def find_later_songs() -> None:
        """A near-miss left for later is known by its recordings, since grouping can change the songs they're of."""
        songs, apart = archive.songs(recording for pair in later_pairs for recording in pair)
        later_songs.clear()
        later_songs.update(
            pair
            for first, second in later_pairs
            if len(pair := frozenset({songs[first], songs[second]})) == 2 and pair not in apart
        )

    def next_batch() -> list[NearMiss]:
        nonlocal read
        batch: list[NearMiss] = []
        asked: set[frozenset[int]] = set()
        while read < len(pending) and len(batch) < NEAR_MISS_BATCH:
            chunk = pending[read : read + _NEAR_MISSES_READ]
            songs, apart = archive.songs(recording.id for pair in chunk for recording in pair)
            for first, second in chunk:
                if len(batch) == NEAR_MISS_BATCH:
                    break
                read += 1
                pair = frozenset({songs[first.id], songs[second.id]})
                if len(pair) == 2 and pair not in apart and pair not in later_songs and pair not in asked:
                    asked.add(pair)
                    batch.append(
                        NearMiss(
                            dataclasses.replace(first, song=songs[first.id]),
                            dataclasses.replace(second, song=songs[second.id]),
                        )
                    )
        return batch

    batch = next_batch()
    while batch:
        # Told before every batch, so a stop at any batch reports the near-misses overruled before it.
        progress(AskingNearMisses(summary()))
        answers = tuple(ask.resolve_near_misses(NearMisses(tuple(batch))))
        if len(answers) != len(batch):
            raise ValueError(f"{len(answers)} answers for {len(batch)} near-misses")
        paired = [(pair, answers[at]) for at, pair in enumerate(batch)]
        refused = set(
            archive.answer_near_misses(
                (pair.first.id, pair.second.id, answer) for pair, answer in paired if answer is not None
            )
        )
        overruled.extend(pair for pair, _ in paired if (pair.first.id, pair.second.id) in refused)
        later_pairs.update((pair.first.id, pair.second.id) for pair, answer in paired if answer is None)
        # Only grouping changes songs. Without it, the songs of near-misses newly left for later are as they were asked.
        if any(answer for _, answer in paired):
            find_later_songs()
        else:
            later_songs.update(
                frozenset({pair.first.song, pair.second.song}) for pair, answer in paired if answer is None
            )
        batch = next_batch()
    return summary()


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


def _resolve_spellings(
    unconfirmed: list[str],
    known: set[str],
    resolve: Callable[[str, tuple[str, ...]], str | None],
) -> list[tuple[str, str]]:
    """Each name the DJ didn't confirm that they say is another spelling of a known one, with the known one.

    Each is put to the DJ with every known name, the most like it first. With no known name, nothing can be.
    """
    if not known:
        return []
    resolved: list[tuple[str, str]] = []
    for spelling in unconfirmed:
        likely = tuple(sorted(sorted(known), key=lambda name: _likeness(spelling, name), reverse=True))
        answer = resolve(spelling, likely)
        if answer is None:
            continue
        if answer not in known:
            raise ValueError(f"{answer!r}, given for the spelling {spelling!r}, isn't one of the names asked about")
        resolved.append((spelling, answer))
    return resolved


def _respelled_themes(
    found: list[tuple[SetName, Playlist]], spellings: dict[str, str]
) -> list[tuple[SetName, Playlist]]:
    """The sets with each theme spelled another way given the theme that spelling is."""
    return [
        (dataclasses.replace(name, theme=spellings[name.theme]) if name.theme in spellings else name, playlist)
        for name, playlist in found
    ]


def _likeness(spelling: str, name: str) -> float:
    """How alike a spelling and a known name are, from 0 to 1, whatever their case."""
    return SequenceMatcher(None, spelling.casefold(), name.casefold()).ratio()


def _names(playlists: list[Playlist]) -> tuple[str, ...]:
    """The playlists' names, in order, so those for one set come together."""
    return tuple(sorted(playlist.name for playlist in playlists))


@dataclass(frozen=True)
class Ungrouped:
    """What undoing a grouping did."""

    recording: domain.Recording
    """The recording, as it is now."""
    was_grouped: bool
    """Whether it was in a song with other recordings. If not, nothing changed."""


def recordings_of_its_song(archive: Archive, recording: int) -> tuple[domain.Recording, list[domain.Recording]]:
    """A recording, and the other recordings of its song by identity, for the DJ to see before undoing a grouping.

    A recording the archive doesn't hold is refused with RecordingNotFound.
    """
    return archive.recordings_of_its_song(recording)


def ungroup(archive: Archive, recording: int) -> Ungrouped:
    """Undo a grouping: make the recording its own song, never to be grouped again with the song it was in.

    The archive is backed up first, since nothing else undoes it, unless the recording is its own song already. A
    recording the archive doesn't hold is refused with RecordingNotFound.
    """
    if archive.recordings_of_its_song(recording)[1]:
        archive.backup()
    return Ungrouped(*archive.ungroup(recording))


def link_local_file(archive: Archive, recording: int, song: int) -> None:
    """Make a local file a recording of a song, so it counts as that song.

    A recording that isn't a local file is refused with a ValueError, and one the archive doesn't hold with
    RecordingNotFound. A song the archive doesn't hold is refused with SongNotFound.
    """
    archive.link_local_file(recording, song)


def corrected_names(archive: Archive) -> list[CorrectedName]:
    """Every set playlist whose name SetLedger has corrected, by name, waiting to be renamed in its provider.

    Nothing renames them yet: SetLedger only reads from providers until two-way sync arrives.
    """
    return [CorrectedName(name, corrected) for name, corrected in archive.corrected_names()]


class NameNotFound(LookupError):
    """The archive knows no venue or theme by the name given, or knows several told apart only by case."""

    def __init__(self, kind: str, name: str, known: tuple[str, ...]) -> None:
        listed = f"it knows {', '.join(known)}" if known else f"it has no {kind}s yet"
        super().__init__(f"the archive knows no {kind} {name!r}: {listed}")
        self.name = name
        self.known = known
        """Every name it could have been, in alphabetical order."""


class VenueNotFound(NameNotFound):
    """The archive knows no venue by that name."""


class ThemeNotFound(NameNotFound):
    """The archive knows no theme by that name."""


class SetNotFound(LookupError):
    """The archive holds no set at that venue on that set date."""


class DateRangeReversed(ValueError):
    """The date range ends before it starts, so it would hold no set, whatever the archive does."""


def _known_as(name: str, names: set[str], spellings: dict[str, str]) -> str | None:
    """The standard name a name the DJ gives stands for: that name or another spelling of it, exactly as given if
    there's one, or else whatever its case. None when nothing matches, or names that aren't one do.
    """
    known = spellings | {standard: standard for standard in names}
    if name in known:
        return known[name]
    alike = {standard for spelling, standard in known.items() if spelling.casefold() == name.casefold()}
    return alike.pop() if len(alike) == 1 else None


def _standard_venue(archive: Archive, name: str) -> str:
    names = archive.venue_names()
    found = _known_as(name, names, archive.venue_spellings())
    if found is None:
        raise VenueNotFound("venue", name, tuple(sorted(names)))
    return found


def _standard_theme(archive: Archive, name: str) -> str:
    names = archive.theme_names()
    found = _known_as(name, names, archive.theme_spellings())
    if found is None:
        raise ThemeNotFound("theme", name, tuple(sorted(names)))
    return found


def sets(
    archive: Archive,
    today: date,
    *,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    theme: str | None = None,
) -> list[domain.Set]:
    """Every set in the archive meeting all the filters given, by set date and then venue, with its status on the given
    day. The days since and until are both included.

    The venue and theme can be given in any case or by another spelling the DJ has resolved. One the archive doesn't
    know is refused with VenueNotFound or ThemeNotFound, and a range that ends before it starts with DateRangeReversed.
    """
    if since is not None and until is not None and since > until:
        starts, ends = domain.written_set_date(since), domain.written_set_date(until)
        raise DateRangeReversed(f"the date range starts on {starts}, after it ends on {ends}")
    return archive.sets(
        today,
        venue=None if venue is None else _standard_venue(archive, venue),
        since=since,
        until=until,
        theme=None if theme is None else _standard_theme(archive, theme),
    )


def show_set(archive: Archive, venue: str, set_date: date, today: date) -> domain.Set:
    """The set at a venue on a set date, with its status on the given day.

    The venue can be given as for sets, and is refused as there when the archive doesn't know it. A set the archive
    doesn't hold is refused with SetNotFound.
    """
    standard = _standard_venue(archive, venue)
    found = archive.sets(today, venue=standard, since=set_date, until=set_date)
    if not found:
        raise SetNotFound(f"the archive holds no set at {standard} on {domain.written_set_date(set_date)}")
    # A venue has at most one set per set date.
    return found[0]
