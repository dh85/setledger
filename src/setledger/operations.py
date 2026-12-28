"""The operations: what SetLedger does, driven alike by the command line and, later, the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from setledger import domain
from setledger.domain import SetName, Status, parse_set_name, status_on
from setledger.music_library import MusicLibrary, Playlist, UnavailableItem, UnreadableListing, UnreadablePlaylist
from setledger.storage import Archive


@dataclass(frozen=True)
class ConfirmVenueNames:
    """Which of these venue names, proposed from the DJ's set playlists, are standard venue names?"""

    names: tuple[str, ...]
    """New venue names, in alphabetical order."""


@dataclass(frozen=True)
class ReplaceUnavailable:
    """Some of this set playlist's items aren't available in the provider. Will the DJ replace them before the next import?

    If so, the set waits for the next import. If not, it's imported with those positions recorded as unavailable.
    """

    name: str
    """The set playlist's name."""
    positions: tuple[int, ...]
    """The unavailable items' positions, counted from 1 as the DJ sees them."""


class Asker(Protocol):
    """Puts an operation's questions to the DJ and gives back the answers."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        """The proposed names the DJ confirms as standard venue names."""
        ...

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        """Whether the DJ will replace the set playlist's unavailable items before the next import."""
        ...


@dataclass(frozen=True)
class Unreadable:
    """A set playlist the import couldn't read, and why."""

    name: str
    reason: str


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
    """Set playlists left out because another new playlist names the same set, by name."""
    changed_since_import: int
    """Set playlists in the archive that have changed in the provider since they were imported."""
    set_already_archived: tuple[str, ...] = ()
    """Set playlists left out because they name a set the archive already holds from another playlist."""
    unreadable: tuple[Unreadable, ...] = ()
    """Set playlists left out because they couldn't be read, in the provider's order. The next import tries again."""
    recorded_unavailable: tuple[str, ...] = ()
    """Set playlists imported with items recorded as unavailable, because the DJ couldn't replace them."""
    unreadable_listings: tuple[UnreadableListing, ...] = ()
    """Entries in the list of the DJ's playlists that couldn't be read, so any set playlist among them was skipped."""
    to_replace: tuple[str, ...] = ()
    """Set playlists left out for the DJ to replace their unavailable items. The next import reads them again."""


@dataclass(frozen=True)
class Reading:
    """The import is reading a set playlist: the number-th of total, by its name."""

    number: int
    total: int
    name: str
    so_far: ImportSummary
    """What the import has done before this playlist, so a stop here can still say what it did."""


def import_from_history(
    archive: Archive,
    library: MusicLibrary,
    ask: Asker,
    today: date,
    progress: Callable[[Reading], object] = lambda _: None,
) -> ImportSummary:
    """Import every playlist the DJ owns whose name strictly names a set, after backing up the archive.

    The DJ confirms new venue names before any set is stored. A set or playlist the archive already holds is left as it
    is. Progress is told of each set playlist just before it's read.
    """
    archive.backup()
    # A playlist already archived stays as it was imported, even if it's been renamed since: syncing reports changes.
    # So it isn't asked about either.
    archived = archive.playlist_change_markers(library.provider)
    # Each playlist once, though paging can list one twice if another is added meanwhile.
    listed = library.playlists()
    unreadable_listings = tuple(entry for entry in listed if isinstance(entry, UnreadableListing))
    owned = list({entry.id: entry for entry in listed if isinstance(entry, Playlist)}.values())
    candidates = [
        (name, playlist)
        for playlist in owned
        if playlist.id not in archived and (name := parse_set_name(playlist.name)) is not None
    ]
    known = archive.venue_names()
    proposed = tuple(sorted({name.venue for name, _ in candidates} - known))
    if proposed:
        confirmed = ask.confirm_venue_names(ConfirmVenueNames(proposed)) & set(proposed)
        archive.add_venues(sorted(confirmed))
        known |= confirmed
    in_known_venue = [(name, playlist) for name, playlist in candidates if name.venue in known]
    # Only the DJ can say which of two playlists for one set is right, so neither is imported yet. Nor is a new
    # playlist for a set the archive already holds.
    playlists_per_set = Counter((name.venue, name.set_date) for name, _ in in_known_venue)
    set_already_archived = [playlist for name, playlist in in_known_venue if archive.has_set(name)]
    duplicates = [
        playlist
        for name, playlist in in_known_venue
        if playlists_per_set[name.venue, name.set_date] > 1 and playlist not in set_already_archived
    ]
    left_out = {playlist.id for playlist in [*set_already_archived, *duplicates]}
    new = [(name, playlist) for name, playlist in in_known_venue if playlist.id not in left_out]
    # Each set is stored as soon as it's read, so a failure part way keeps the sets read before it. A playlist that
    # can't be read is left out, so it can't hold up the rest. Any other error is about the whole library, so it stops
    # the import rather than wait on every playlist left.
    imported: list[SetName] = []
    unreadable: list[Unreadable] = []
    recorded_unavailable: list[str] = []
    to_replace: list[str] = []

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
            unreadable_listings=unreadable_listings,
            duplicates=_names(duplicates),
            set_already_archived=_names(set_already_archived),
            unreadable=tuple(unreadable),
            recorded_unavailable=tuple(recorded_unavailable),
            to_replace=tuple(to_replace),
        )

    for number, (name, playlist) in enumerate(new, start=1):
        progress(Reading(number, len(new), playlist.name, summary()))
        try:
            items = library.items(playlist.id)
        except UnreadablePlaylist as error:
            unreadable.append(Unreadable(playlist.name, str(error)))
            continue
        positions = tuple(position for position, item in enumerate(items, start=1) if isinstance(item, UnavailableItem))
        if positions:
            # An imported playlist isn't read again, so a set the DJ will mend waits until it's mended.
            if ask.can_replace_unavailable(ReplaceUnavailable(playlist.name, positions)):
                to_replace.append(playlist.name)
                continue
            recorded_unavailable.append(playlist.name)
        archive.add_set(library.provider, name, playlist, items)
        imported.append(name)
    return summary()


def _names(playlists: list[Playlist]) -> tuple[str, ...]:
    """The playlists' names, in order, so those for one set come together."""
    return tuple(sorted(playlist.name for playlist in playlists))


def sets(archive: Archive, today: date) -> list[domain.Set]:
    """Every set in the archive, by set date and then venue, with its status on the given day."""
    return archive.sets(today)
