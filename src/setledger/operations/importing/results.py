"""What an import reports: its progress, and a summary of what it did."""

from dataclasses import dataclass

from setledger import domain
from setledger.music_library import UnreadableListing
from setledger.operations.grouping import NearMiss
from setledger.operations.names import CorrectedName


@dataclass(frozen=True)
class Unreadable:
    """A set playlist the import couldn't read, and why."""

    name: str
    reason: str


@dataclass(frozen=True)
class HoldsMusicVideos:
    """A set playlist left out because it holds music videos, for the DJ to swap in the songs."""

    name: str
    positions: tuple[int, ...]
    """The music videos' positions, counted from 1 as the DJ sees them."""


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
class Separated:
    """A recording no longer in a song it was in, because another recording turned out to be the same one and the DJ's
    answers keep it apart from that song."""

    recording: domain.Recording
    from_recording: domain.Recording
    """A recording left in that song."""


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
    with_music_videos: tuple[HoldsMusicVideos, ...] = ()
    """Set playlists left out because they hold music videos. The next import reads them again."""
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
    separated: tuple[Separated, ...] = ()
    """Each recording no longer in a song it was in, because the DJ's answers keep it apart from that song."""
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
