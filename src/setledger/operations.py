"""The operations: what SetLedger does, driven alike by the command line and the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.
"""

import dataclasses
import unicodedata
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Literal, Protocol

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
from setledger.settings import Settings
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
    plan = _plan_import(archive, library, ask)
    # Recordings archived before songs, or before a change to how they're grouped, are grouped as a new one would be.
    grouped = [Grouped(recording, with_recording) for recording, with_recording in archive.group_songs()]
    run = _ImportRun(archive, library, ask, today, plan, grouped)
    for number, (name, playlist) in enumerate(plan.sets, start=1):
        progress(Reading(number, len(plan.sets), playlist.name, run.summary()))
        run.read_set(name, playlist)
    # Asked once every set is read, so every recording is known.
    near_misses = _NearMissQueue(archive)
    while batch := near_misses.next_batch():
        # Told before every batch, so a stop at any batch reports the near-misses overruled before it.
        progress(AskingNearMisses(run.summary()))
        run.overruled.extend(near_misses.answer(batch, ask.resolve_near_misses(NearMisses(tuple(batch)))))
        run.near_misses_for_later = len(near_misses.later_songs)
    return run.summary()


type _NamedSet = tuple[SetName, Playlist]
"""A set, with the playlist that holds it."""


@dataclass(frozen=True)
class _OddNames:
    """What the DJ says about the playlists with odd names."""

    sets: list[_NamedSet]
    not_a_set: int
    for_later: list[Playlist]
    new_answers: list[tuple[Playlist, SetName | NotASet]]
    """The answers given at this import, to be remembered."""


@dataclass(frozen=True)
class _ConfirmedNames:
    """What the DJ says about the venue names, or themes, that sets use."""

    known: set[str]
    """Every name known now, those just confirmed included."""
    confirmed: frozenset[str]
    """Those just confirmed."""
    spellings: list[tuple[str, str]]
    """Each other spelling just resolved, with the known name it's of."""


@dataclass(frozen=True)
class _Duplicates:
    """The playlists left out because another new one names the same set."""

    for_later: list[Playlist]
    not_chosen: dict[str, list[Playlist]]
    """Those the DJ didn't choose, by the ID of the one they chose."""


@dataclass(frozen=True)
class _ImportPlan:
    """The sets to import, and what's left out before any is read."""

    sets: list[_NamedSet]
    archived: dict[str, str]
    """The change marker of each playlist the archive held already, by ID."""
    owned: list[Playlist]
    not_owned: int
    unreadable_listings: tuple[UnreadableListing, ...]
    undated: int
    odd_names: _OddNames
    unconfirmed_venue: list[Playlist]
    set_already_archived: list[Playlist]
    duplicates: _Duplicates
    unconfirmed_theme: list[Playlist]


def _plan_import(archive: Archive, library: MusicLibrary, ask: Asker) -> _ImportPlan:
    """Ask every question that comes before reading a set playlist, and then remember the answers."""
    # A playlist already archived stays as it was imported, even if it's been renamed since: syncing reports changes.
    # So it isn't asked about either.
    archived = archive.playlist_change_markers(library.provider)
    # Each playlist once, though paging can list one twice if another is added meanwhile.
    listed = library.playlists()
    playlists = list({entry.id: entry for entry in listed if isinstance(entry, Playlist)}.values())
    owned = [playlist for playlist in playlists if playlist.owned]
    unarchived = [playlist for playlist in owned if playlist.id not in archived]

    odd_names = _ask_about_odd_names(unarchived, archive.odd_name_answers(library.provider), ask)
    candidates = [
        (name, playlist) for playlist in unarchived if (name := parse_set_name(playlist.name)) is not None
    ] + odd_names.sets
    # A spelling the DJ has said is a venue's is filed under that venue's standard name, without asking again.
    candidates = _respelled_venues(candidates, archive.venue_spellings())
    venues = _confirm_names(
        {name.venue for name, _ in candidates},
        archive.venue_names(),
        lambda names: ask.confirm_venue_names(ConfirmVenueNames(names)),
        lambda spelling, known: ask.resolve_venue_spelling(VenueSpelling(spelling, known)),
    )
    candidates = _respelled_venues(candidates, dict(venues.spellings))
    in_known_venue = [(name, playlist) for name, playlist in candidates if name.venue in venues.known]
    # A new playlist for a set the archive already holds is left out.
    set_already_archived = [playlist for name, playlist in in_known_venue if archive.has_set(name)]
    new, duplicates = _choose_between_duplicates(
        [(name, playlist) for name, playlist in in_known_venue if playlist not in set_already_archived], ask
    )
    # A theme is asked about only for a set that would otherwise be imported now.
    # A spelling the DJ has said is a theme's is given that theme, without asking again.
    new = _respelled_themes(new, archive.theme_spellings())
    themes = _confirm_names(
        {name.theme for name, _ in new if name.theme is not None},
        archive.theme_names(),
        lambda names: ask.confirm_themes(ConfirmThemes(names)),
        lambda spelling, known: ask.resolve_theme_spelling(ThemeSpelling(spelling, known)),
    )
    new = _respelled_themes(new, dict(themes.spellings))
    unconfirmed_theme = [
        playlist for name, playlist in new if name.theme is not None and name.theme not in themes.known
    ]
    # Nothing is stored until every question before reading is answered.
    archive.remember_odd_names(library.provider, odd_names.new_answers)
    archive.add_venues(sorted(venues.confirmed))
    archive.add_venue_spellings(venues.spellings)
    archive.add_themes(sorted(themes.confirmed))
    archive.add_theme_spellings(themes.spellings)
    return _ImportPlan(
        sets=[(name, playlist) for name, playlist in new if playlist not in unconfirmed_theme],
        archived=archived,
        owned=owned,
        not_owned=len(playlists) - len(owned),
        unreadable_listings=tuple(entry for entry in listed if isinstance(entry, UnreadableListing)),
        undated=sum(not has_date(playlist.name) for playlist in unarchived),
        odd_names=odd_names,
        unconfirmed_venue=[playlist for name, playlist in candidates if name.venue not in venues.known],
        set_already_archived=set_already_archived,
        duplicates=duplicates,
        unconfirmed_theme=unconfirmed_theme,
    )


def _ask_about_odd_names(
    playlists: list[Playlist], remembered: dict[str, tuple[str, SetName | NotASet]], ask: Asker
) -> _OddNames:
    """Ask about each playlist whose name holds a date but doesn't name a set, by name, unless it's been answered."""
    odd = [playlist for playlist in playlists if parse_set_name(playlist.name) is None and has_date(playlist.name)]
    found: list[_NamedSet] = []
    not_a_set = 0
    for_later: list[Playlist] = []
    new_answers: list[tuple[Playlist, SetName | NotASet]] = []
    for playlist in sorted(odd, key=lambda playlist: playlist.name):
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
            new_answers.append((playlist, answer))
        if isinstance(answer, SetName):
            found.append((answer, playlist))
        else:
            not_a_set += 1
    return _OddNames(found, not_a_set, for_later, new_answers)


def _confirm_names(
    used: set[str],
    known: set[str],
    confirm: Callable[[tuple[str, ...]], frozenset[str]],
    resolve: Callable[[str, tuple[str, ...]], str | None],
) -> _ConfirmedNames:
    """Ask the DJ to confirm the names sets use that aren't known, then whether each they don't is another spelling."""
    proposed = tuple(sorted(used - known))
    confirmed = confirm(proposed) & set(proposed) if proposed else frozenset[str]()
    known_now = known | confirmed
    # With no known name, a name the DJ didn't confirm can't be another spelling of one.
    spellings = _resolve_spellings([name for name in proposed if name not in confirmed], known_now, resolve)
    return _ConfirmedNames(known_now, confirmed, spellings)


def _choose_between_duplicates(sets: list[_NamedSet], ask: Asker) -> tuple[list[_NamedSet], _Duplicates]:
    """The sets without those left out because another playlist names the same set, and the playlists left out.

    Only the DJ can say which of two playlists for one set is right, so neither is imported until they have.
    """
    playlists_per_set: dict[tuple[str, date], list[Playlist]] = {}
    for name, playlist in sets:
        playlists_per_set.setdefault((name.venue, name.set_date), []).append(playlist)
    for_later: list[Playlist] = []
    not_chosen: dict[str, list[Playlist]] = {}
    for (venue, set_date), playlists in playlists_per_set.items():
        if len(playlists) > 1:
            # By ID too, so two playlists with one name come in the same order at every import.
            playlists.sort(key=lambda playlist: (playlist.name, playlist.id))
            names = tuple(playlist.name for playlist in playlists)
            ids = tuple(playlist.id for playlist in playlists)
            chosen = ask.resolve_duplicate_set(DuplicateSet(venue, set_date, names, ids))
            if chosen is None:
                for_later.extend(playlists)
                continue
            if chosen not in range(len(names)):
                raise ValueError(f"no playlist {chosen} for the duplicate set: {', '.join(names)}")
            not_chosen[ids[chosen]] = playlists[:chosen] + playlists[chosen + 1 :]
    left_out = [*for_later, *(other for others in not_chosen.values() for other in others)]
    return [(name, playlist) for name, playlist in sets if playlist not in left_out], _Duplicates(for_later, not_chosen)


class _ImportRun:
    """The part of an import that reads the set playlists, and what it has done so far."""

    def __init__(
        self,
        archive: Archive,
        library: MusicLibrary,
        ask: Asker,
        today: date,
        plan: _ImportPlan,
        grouped: list[Grouped],
    ) -> None:
        self._archive = archive
        self._library = library
        self._ask = ask
        self._today = today
        self._plan = plan
        self._grouped = grouped
        self._imported: list[_NamedSet] = []
        self._corrected: list[CorrectedName] = []
        self._unreadable: list[Unreadable] = []
        self._with_unknown_tracks: list[str] = []
        self._to_replace: list[str] = []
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
        positions = tuple(position for position, item in enumerate(items, start=1) if isinstance(item, UnavailableItem))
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
        self._grouped.extend(Grouped(recording, with_recording) for recording, with_recording in stored.grouped)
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
                playlist.id in plan.archived and plan.archived[playlist.id] != playlist.change_marker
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
            left_out_as_mistakes=_names(self._left_out_as_mistakes),
            songs_twice_for_later=_names(self._songs_twice_for_later),
            lead_artists_twice=tuple(sorted(self._lead_artists_twice, key=lambda found: found.name)),
            undated=plan.undated,
            not_owned=plan.not_owned,
            not_a_set=plan.odd_names.not_a_set,
            odd_names_for_later=_names(plan.odd_names.for_later),
            corrected=tuple(sorted(self._corrected, key=lambda found: found.name)),
            grouped=tuple(self._grouped),
            near_misses_for_later=self.near_misses_for_later,
            overruled=tuple(self.overruled),
        )


class _NearMissQueue:
    """The archive's near-misses, to be put to the DJ a few at a time.

    They're found once and read in order. Those an earlier answer settled are left out, as grouping two songs can make
    two near-misses one, or answer one. Each near-miss passed is settled for the rest of the import, since songs only
    grow and answers stay, so the next batch starts where the last stopped.
    """

    def __init__(self, archive: Archive) -> None:
        self._archive = archive
        self._pending = deque(archive.near_misses())
        self._later_pairs: set[tuple[int, int]] = set()
        """The recordings of each near-miss left for later, so it isn't asked about again in this import."""
        self.later_songs: set[frozenset[int]] = set()
        """The songs, as they are now, of the near-misses left for later that are still to be answered."""

    def next_batch(self) -> list[NearMiss]:
        """The next near-misses still to be answered. None are left when it's empty."""
        batch: list[NearMiss] = []
        asked: set[frozenset[int]] = set()
        pending = tuple(self._pending)
        for start in range(0, len(pending), _NEAR_MISSES_READ):
            chunk = pending[start : start + _NEAR_MISSES_READ]
            songs, apart = self._archive.songs(recording.id for pair in chunk for recording in pair)
            for first, second in chunk:
                if len(batch) == NEAR_MISS_BATCH:
                    return batch
                self._pending.popleft()
                pair = frozenset({songs[first.id], songs[second.id]})
                if len(pair) == 2 and pair not in apart and pair not in self.later_songs and pair not in asked:
                    asked.add(pair)
                    batch.append(
                        NearMiss(
                            dataclasses.replace(first, song=songs[first.id]),
                            dataclasses.replace(second, song=songs[second.id]),
                        )
                    )
        return batch

    def answer(self, batch: list[NearMiss], given: Sequence[bool | None]) -> list[NearMiss]:
        """Keep the DJ's answers. Those they said were one song, left as two because other answers keep them apart."""
        answers = tuple(given)
        if len(answers) != len(batch):
            raise ValueError(f"{len(answers)} answers for {len(batch)} near-misses")
        paired = [(pair, answers[at]) for at, pair in enumerate(batch)]
        refused = set(
            self._archive.answer_near_misses(
                (pair.first.id, pair.second.id, answer) for pair, answer in paired if answer is not None
            )
        )
        self._later_pairs.update((pair.first.id, pair.second.id) for pair, answer in paired if answer is None)
        # Only grouping changes songs. Without it, the songs of near-misses newly left for later are as they were asked.
        if any(answers):
            self._find_later_songs()
        else:
            self.later_songs.update(
                frozenset({pair.first.song, pair.second.song}) for pair, answer in paired if answer is None
            )
        return [pair for pair, _ in paired if (pair.first.id, pair.second.id) in refused]

    def _find_later_songs(self) -> None:
        """A near-miss left for later is known by its recordings, since grouping can change the songs they're of."""
        songs, apart = self._archive.songs(recording for pair in self._later_pairs for recording in pair)
        self.later_songs = {
            pair
            for first, second in self._later_pairs
            if len(pair := frozenset({songs[first], songs[second]})) == 2 and pair not in apart
        }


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


def _respelled_venues(found: list[_NamedSet], spellings: dict[str, str]) -> list[_NamedSet]:
    """The sets with each venue spelled another way given the standard name that spelling is of."""
    return [
        (dataclasses.replace(name, venue=spellings[name.venue]) if name.venue in spellings else name, playlist)
        for name, playlist in found
    ]


def _respelled_themes(found: list[_NamedSet], spellings: dict[str, str]) -> list[_NamedSet]:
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


class ArtistNotFound(LookupError):
    """The archive knows no artist by the name given."""

    def __init__(self, name: str, closest: tuple[str, ...]) -> None:
        listed = f"the closest are {', '.join(closest)}" if closest else "it has no artists yet"
        super().__init__(f"the archive knows no artist {name!r}: {listed}")
        self.name = name
        self.closest = closest
        """The names most like it, the closest first."""


class DateRangeReversed(ValueError):
    """The date range ends before it starts, so it would hold no set, whatever the archive does."""


class ImpossibleFilter(ValueError):
    """A range of plays that ends before it starts, or a limit below 1: nothing could meet it, whatever the archive holds."""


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


def _check_range(since: date | None, until: date | None) -> None:
    if since is not None and until is not None and since > until:
        starts, ends = domain.written_set_date(since), domain.written_set_date(until)
        raise DateRangeReversed(f"the date range starts on {starts}, after it ends on {ends}")


def _in_range(day: date, since: date | None, until: date | None) -> bool:
    """Whether a day is in a date range, which includes its first and last days."""
    return (since is None or since <= day) and (until is None or day <= until)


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
    _check_range(since, until)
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


ANSWER_LIMIT = 50
"""The most songs or play counts an answer holds, unless more are asked for."""
_DEFAULT_SETTINGS = Settings()
_CLOSEST_ARTISTS = 5
"""How many artists are suggested for a name the archive doesn't know."""


@dataclass(frozen=True)
class FoundSong:
    song: domain.Song
    """Shown under the title of its most recently played recording, or of its latest planned one if it's unplayed."""
    plays: int
    """How many times it was played, at the venue and in the dates asked about."""
    last_played: date | None
    """The set date it was last played on, at any venue. None when it's unplayed."""


@dataclass(frozen=True)
class FoundSongs:
    songs: tuple[FoundSong, ...]
    """The first of the songs found, up to the limit."""
    total: int
    """How many songs were found."""


@dataclass(frozen=True)
class _SongInSets:
    """A song in at least one set, and every place it has in one."""

    song: domain.Song
    recordings: tuple[domain.Recording, ...]
    placed: tuple[domain.PlacedRecording, ...]
    """The latest first."""
    played: tuple[domain.PlacedRecording, ...]
    """Its places in performed sets, the latest first."""


def _songs_in_sets(archive: Archive, today: date) -> list[_SongInSets]:
    recordings, placed = archive.placed_recordings()
    recordings_of: dict[int, list[domain.Recording]] = {}
    for recording in recordings:
        recordings_of.setdefault(recording.song, []).append(recording)
    placed_of: dict[int, list[domain.PlacedRecording]] = {}
    for place in placed:
        placed_of.setdefault(place.recording.song, []).append(place)
    found: list[_SongInSets] = []
    for song, places in placed_of.items():
        played = [place for place in places if status_on(place.set_date, today) is Status.PERFORMED]
        shown = (played or places)[0].recording
        found.append(
            _SongInSets(
                song=domain.Song(song, shown.title, _credited_on([shown, *recordings_of[song]])),
                recordings=tuple(recordings_of[song]),
                placed=tuple(places),
                played=tuple(played),
            )
        )
    return found


def _comparable(name: str) -> str:
    """An artist's name, to compare with another, whatever its case and however its accents are stored."""
    return unicodedata.normalize("NFC", name).casefold()


def _credited_on(recordings: list[domain.Recording]) -> tuple[domain.Artist, ...]:
    """Every artist credited on a song's recordings, in the order given, each once.

    A local file doesn't say which artist of a name it credits, so each of its artists is new to the archive. Within a
    song, one with the name of another credited on it is taken to be that artist.
    """
    named: dict[str, domain.Artist] = {}
    for recording in sorted(recordings, key=lambda recording: recording.local):
        for artist in recording.artists:
            if artist.name:
                named.setdefault(_comparable(artist.name), artist)
    return tuple(
        dict.fromkeys(
            named[_comparable(artist.name)] if recording.local and artist.name else artist
            for recording in recordings
            for artist in recording.artists
        )
    )


def _artists_named(songs: list[_SongInSets], name: str) -> set[domain.Artist]:
    """Every artist with a name, whatever its case: two artists can share one."""
    named = {artist: artist.name for one in songs for artist in one.song.artists if artist.name}
    found = {artist for artist, known in named.items() if _comparable(known) == _comparable(name)}
    if not found:
        likely = sorted(sorted(set(named.values())), key=lambda known: _likeness(name, known), reverse=True)
        raise ArtistNotFound(name, tuple(likely[:_CLOSEST_ARTISTS]))
    return found


def _check_limit(limit: int) -> None:
    if limit < 1:
        raise ImpossibleFilter(f"the limit must be at least 1, not {limit}")


def find_songs(
    archive: Archive,
    today: date,
    *,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    artist: str | None = None,
    min_plays: int | None = None,
    max_plays: int | None = None,
    last_played_since: date | None = None,
    last_played_until: date | None = None,
    unplayed: bool = False,
    new_release: bool = False,
    limit: int = ANSWER_LIMIT,
    settings: Settings = _DEFAULT_SETTINGS,
) -> FoundSongs:
    """Every song in the archive's sets, performed or planned, meeting all the filters given: the most played first, and
    then by title.

    The venue and dates choose the sets the song is in, and its plays are counted in those sets. When it was last played,
    and whether it's unplayed, are about every venue. A song never played was last played in no date range. An artist is
    any credited on any of the song's recordings, by their full name in any case. A new release was first released
    within the settings' months before today.

    The venue is given and refused as for sets, and an artist the archive doesn't know is refused with ArtistNotFound. A
    date range that ends before it starts is refused with DateRangeReversed, and a range of plays that does, or a limit
    below 1, with ImpossibleFilter.
    """
    _check_range(since, until)
    _check_range(last_played_since, last_played_until)
    _check_limit(limit)
    if min_plays is not None and max_plays is not None and min_plays > max_plays:
        raise ImpossibleFilter(f"no song has at least {min_plays} plays and at most {max_plays}")
    standard = None if venue is None else _standard_venue(archive, venue)
    songs = _songs_in_sets(archive, today)
    artists = None if artist is None else _artists_named(songs, artist)
    new_since = domain.months_before(today, settings.new_release_months)

    def asked_about(place: domain.PlacedRecording) -> bool:
        return standard in (None, place.venue) and _in_range(place.set_date, since, until)

    def matches(one: _SongInSets, found: FoundSong) -> bool:
        if artists is not None and artists.isdisjoint(one.song.artists):
            return False
        if (min_plays is not None and found.plays < min_plays) or (max_plays is not None and found.plays > max_plays):
            return False
        if (last_played_since is not None or last_played_until is not None) and (
            found.last_played is None or not _in_range(found.last_played, last_played_since, last_played_until)
        ):
            return False
        if unplayed and one.played:
            return False
        if new_release:
            released = domain.released_from(domain.earliest_release(each.release_date for each in one.recordings))
            return released is not None and released >= new_since
        return True

    found = [
        candidate
        for one in songs
        if any(asked_about(place) for place in one.placed)
        and matches(one, candidate := _found(one, sum(asked_about(place) for place in one.played)))
    ]
    found.sort(key=lambda each: (-each.plays, each.song.title.casefold()))
    return FoundSongs(tuple(found[:limit]), len(found))


def _found(one: _SongInSets, plays: int) -> FoundSong:
    return FoundSong(one.song, plays, one.played[0].set_date if one.played else None)


type CountedBy = Literal["song", "artist", "venue"]


@dataclass(frozen=True)
class PlayCount:
    name: str
    """The song's title, the artist's name or the venue's standard name."""
    of: domain.Song | domain.Artist | str
    """The song or artist played, or the standard name of the venue played at."""
    plays: int


@dataclass(frozen=True)
class PlayCounts:
    counts: tuple[PlayCount, ...]
    """The first of the play counts, up to the limit."""
    total: int
    """How many songs, artists or venues have a play count."""


def play_counts(
    archive: Archive,
    today: date,
    *,
    by: CountedBy,
    venue: str | None = None,
    since: date | None = None,
    until: date | None = None,
    limit: int = ANSWER_LIMIT,
) -> PlayCounts:
    """How many times each song, artist or venue was played, or played at, in performed sets, at a venue and in a date
    range if they're given: the most played first, and then by name.

    A play of a song is a play for every artist credited on any of its recordings. An artist with no name isn't
    counted. The venue, date range and limit are refused as for find_songs.
    """
    _check_range(since, until)
    _check_limit(limit)
    standard = None if venue is None else _standard_venue(archive, venue)
    plays: Counter[tuple[str, domain.Song | domain.Artist | str]] = Counter()
    """By name and what has that name, as two songs or artists can share one."""
    for one in _songs_in_sets(archive, today):
        for place in one.played:
            if standard not in (None, place.venue) or not _in_range(place.set_date, since, until):
                continue
            if by == "song":
                plays[one.song.title, one.song] += 1
            elif by == "artist":
                plays.update((artist.name, artist) for artist in one.song.artists if artist.name)
            else:
                plays[place.venue, place.venue] += 1
    ordered = sorted(plays.items(), key=lambda item: (-item[1], item[0][0].casefold()))
    return PlayCounts(tuple(PlayCount(name, of, count) for (name, of), count in ordered[:limit]), len(ordered))


def rediscoveries(archive: Archive, today: date, *, limit: int = ANSWER_LIMIT) -> FoundSongs:
    """Every song played before, the longest since it was last played at any venue first, and then by title.

    Its plays are counted at every venue. A limit below 1 is refused with ImpossibleFilter.
    """
    _check_limit(limit)
    played = [one for one in _songs_in_sets(archive, today) if one.played]
    played.sort(key=lambda one: (one.played[0].set_date, one.song.title.casefold()))
    return FoundSongs(tuple(_found(one, len(one.played)) for one in played[:limit]), len(played))
