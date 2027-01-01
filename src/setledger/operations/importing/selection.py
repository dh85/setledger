"""Which playlists an import reads, and the questions it asks before reading any."""

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from setledger.domain import NotASet, SetName, has_date, parse_set_name
from setledger.music_library import MusicLibrary, Playlist, UnreadableListing
from setledger.operations.importing.questions import (
    Asker,
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    OddName,
    ThemeSpelling,
    VenueSpelling,
)
from setledger.operations.names import likeness
from setledger.storage import Archive

type NamedSet = tuple[SetName, Playlist]
"""A set, with the playlist that holds it."""


@dataclass(frozen=True)
class _OddNames:
    """What the DJ says about the playlists with odd names."""

    sets: list[NamedSet]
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
class ImportPlan:
    """The sets to import, and what's left out before any is read."""

    sets: list[NamedSet]
    archived: dict[str, str | None]
    """The change marker of each playlist the archive held already, by ID. None when it was unknown at its import."""
    owned: list[Playlist]
    not_owned: int
    unreadable_listings: tuple[UnreadableListing, ...]
    undated: int
    odd_names: _OddNames
    unconfirmed_venue: list[Playlist]
    set_already_archived: list[Playlist]
    duplicates: _Duplicates
    unconfirmed_theme: list[Playlist]


def plan_import(archive: Archive, library: MusicLibrary, ask: Asker) -> ImportPlan:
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
    return ImportPlan(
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
    found: list[NamedSet] = []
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


def _choose_between_duplicates(sets: list[NamedSet], ask: Asker) -> tuple[list[NamedSet], _Duplicates]:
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
        likely = tuple(sorted(sorted(known), key=lambda name: likeness(spelling, name), reverse=True))
        answer = resolve(spelling, likely)
        if answer is None:
            continue
        if answer not in known:
            raise ValueError(f"{answer!r}, given for the spelling {spelling!r}, isn't one of the names asked about")
        resolved.append((spelling, answer))
    return resolved


def _respelled_venues(found: list[NamedSet], spellings: dict[str, str]) -> list[NamedSet]:
    """The sets with each venue spelled another way given the standard name that spelling is of."""
    return [
        (dataclasses.replace(name, venue=spellings[name.venue]) if name.venue in spellings else name, playlist)
        for name, playlist in found
    ]


def _respelled_themes(found: list[NamedSet], spellings: dict[str, str]) -> list[NamedSet]:
    """The sets with each theme spelled another way given the theme that spelling is."""
    return [
        (dataclasses.replace(name, theme=spellings[name.theme]) if name.theme in spellings else name, playlist)
        for name, playlist in found
    ]
