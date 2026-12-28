"""The operations: what SetLedger does, driven alike by the command line and, later, the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from setledger import domain
from setledger.domain import SetName, Status, parse_set_name, status_on
from setledger.music_library import MusicLibrary, UnreadablePlaylist
from setledger.storage import Archive


@dataclass(frozen=True)
class ConfirmVenueNames:
    """Which of these venue names, proposed from the DJ's set playlists, are standard venue names?"""

    names: tuple[str, ...]
    """New venue names, in alphabetical order."""


class Asker(Protocol):
    """Puts an operation's questions to the DJ and gives back the answers."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        """The proposed names the DJ confirms as standard venue names."""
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
    unconfirmed_venue: int
    """Set playlists left out because the DJ didn't confirm their venue name."""
    duplicates: int
    """Set playlists left out because another playlist, or a set in the archive, names the same set."""
    changed_since_import: int
    """Set playlists in the archive that have changed in the provider since they were imported."""
    unreadable: tuple[Unreadable, ...] = ()
    """Set playlists left out because they couldn't be read, in the provider's order. The next import tries again."""


def import_from_history(archive: Archive, library: MusicLibrary, ask: Asker, today: date) -> ImportSummary:
    """Import every playlist the DJ owns whose name strictly names a set, after backing up the archive.

    The DJ confirms new venue names before any set is stored. A set or playlist the archive already holds is left as it
    is.
    """
    archive.backup()
    # A playlist already archived stays as it was imported, even if it's been renamed since: syncing reports changes.
    # So it isn't asked about either.
    archived = archive.playlist_change_markers(library.provider)
    owned = library.playlists()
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
    duplicates = {
        playlist.id
        for name, playlist in in_known_venue
        if playlists_per_set[name.venue, name.set_date] > 1 or archive.has_set(name)
    }
    new = [(name, playlist) for name, playlist in in_known_venue if playlist.id not in duplicates]
    # Each set is stored as soon as it's read, so a failure part way keeps the sets read before it. A playlist that
    # can't be read is left out, so it can't hold up the rest. Any other error is about the whole library, so it stops
    # the import rather than wait on every playlist left.
    imported: list[SetName] = []
    unreadable: list[Unreadable] = []
    for name, playlist in new:
        try:
            items = library.items(playlist.id)
        except UnreadablePlaylist as error:
            unreadable.append(Unreadable(playlist.name, str(error)))
            continue
        archive.add_set(library.provider, name, playlist, items)
        imported.append(name)
    statuses = [status_on(name.set_date, today) for name in imported]
    return ImportSummary(
        performed=statuses.count(Status.PERFORMED),
        planned=statuses.count(Status.PLANNED),
        already_archived=sum(playlist.id in archived for playlist in owned),
        changed_since_import=sum(
            playlist.id in archived and archived[playlist.id] != playlist.change_marker for playlist in owned
        ),
        unconfirmed_venue=len(candidates) - len(in_known_venue),
        duplicates=len(duplicates),
        unreadable=tuple(unreadable),
    )


def sets(archive: Archive, today: date) -> list[domain.Set]:
    """Every set in the archive, by set date and then venue, with its status on the given day."""
    return archive.sets(today)
