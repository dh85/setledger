"""The names the archive knows venues and themes by, and the corrected names of set playlists."""

from dataclasses import dataclass
from difflib import SequenceMatcher

from setledger.storage import ArchiveReader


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


def _known_as(name: str, names: set[str], spellings: dict[str, str]) -> str | None:
    """The standard name a name the DJ gives stands for: that name or another spelling of it, exactly as given if
    there's one, or else whatever its case. None when nothing matches, or names that aren't one do.
    """
    known = spellings | {standard: standard for standard in names}
    if name in known:
        return known[name]
    alike = {standard for spelling, standard in known.items() if spelling.casefold() == name.casefold()}
    return alike.pop() if len(alike) == 1 else None


def standard_venue(archive: ArchiveReader, name: str) -> str:
    names = archive.venue_names()
    found = _known_as(name, names, archive.venue_spellings())
    if found is None:
        raise VenueNotFound("venue", name, tuple(sorted(names)))
    return found


def standard_theme(archive: ArchiveReader, name: str) -> str:
    names = archive.theme_names()
    found = _known_as(name, names, archive.theme_spellings())
    if found is None:
        raise ThemeNotFound("theme", name, tuple(sorted(names)))
    return found


def likeness(spelling: str, name: str) -> float:
    """How alike a spelling and a known name are, from 0 to 1, whatever their case."""
    return SequenceMatcher(None, spelling.casefold(), name.casefold()).ratio()


@dataclass(frozen=True)
class CorrectedName:
    """A set playlist whose name SetLedger has corrected, waiting to be renamed in the provider once SetLedger can."""

    name: str
    """The playlist's name in the provider."""
    corrected: str
    """The name it's to be given."""


def corrected_names(archive: ArchiveReader) -> list[CorrectedName]:
    """Every set playlist whose name SetLedger has corrected, by name, waiting to be renamed in its provider.

    Nothing renames them yet: SetLedger only reads from providers until two-way sync arrives.
    """
    return [CorrectedName(name, corrected) for name, corrected in archive.corrected_names()]
