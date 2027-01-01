"""The operations: what SetLedger does, driven alike by the command line and the MCP server.

Where only the DJ can decide, an operation asks a structured question and acts on the answer.

This package is the whole interface: nothing outside it imports its modules. Each module owns one capability, and a new
one gets its own module when work on it starts. Which may import which is in .importlinter.
"""

from setledger.operations.grouping import (
    NEAR_MISS_BATCH,
    NearMiss,
    Ungrouped,
    link_local_file,
    recordings_of_its_song,
    ungroup,
)
from setledger.operations.importing.execution import import_from_history
from setledger.operations.importing.questions import (
    Asker,
    ConfirmThemes,
    ConfirmVenueNames,
    DuplicateSet,
    KeepEpisode,
    NearMisses,
    OddName,
    ReplaceUnavailable,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
)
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
from setledger.operations.names import CorrectedName, NameNotFound, ThemeNotFound, VenueNotFound, corrected_names
from setledger.operations.queries import (
    ANSWER_LIMIT,
    ArtistNotFound,
    CountedBy,
    DateRangeReversed,
    FoundSets,
    FoundSong,
    FoundSongs,
    ImpossibleFilter,
    PlayCount,
    PlayCounts,
    SetNotFound,
    find_songs,
    play_counts,
    rediscoveries,
    sets,
    show_set,
)
from setledger.operations.restoring import backups, restore

__all__ = [
    "ANSWER_LIMIT",
    "NEAR_MISS_BATCH",
    "ArtistNotFound",
    "Asker",
    "AskingNearMisses",
    "ConfirmThemes",
    "ConfirmVenueNames",
    "CorrectedName",
    "CountedBy",
    "DateRangeReversed",
    "DuplicateSet",
    "FoundSets",
    "FoundSong",
    "FoundSongs",
    "Grouped",
    "HoldsMusicVideos",
    "ImportSummary",
    "ImpossibleFilter",
    "KeepEpisode",
    "LeadArtistTwice",
    "NameNotFound",
    "NearMiss",
    "NearMisses",
    "OddName",
    "PlayCount",
    "PlayCounts",
    "Reading",
    "ReplaceUnavailable",
    "Separated",
    "SetNotFound",
    "SongTwice",
    "ThemeNotFound",
    "ThemeSpelling",
    "Ungrouped",
    "Unreadable",
    "VenueNotFound",
    "VenueSpelling",
    "backups",
    "corrected_names",
    "find_songs",
    "import_from_history",
    "link_local_file",
    "play_counts",
    "recordings_of_its_song",
    "rediscoveries",
    "restore",
    "sets",
    "show_set",
    "ungroup",
]
