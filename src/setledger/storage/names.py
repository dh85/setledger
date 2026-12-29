"""The names the DJ has settled: venues, themes, their other spellings, and odd names.

Archive's methods of the same names say what each function does.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from setledger import music_library
from setledger.domain import NotASet, SetName
from setledger.storage.models import OddNameRow, ThemeRow, ThemeSpellingRow, VenueRow, VenueSpellingRow


def venue_names(session: Session) -> set[str]:
    return set(session.scalars(select(VenueRow.name)))


def add_venues(session: Session, names: Iterable[str]) -> None:
    session.add_all(VenueRow(name=name) for name in names)


def venue_spellings(session: Session) -> dict[str, str]:
    return {row.name: row.venue.name for row in session.scalars(select(VenueSpellingRow))}


def add_venue_spellings(session: Session, spellings: Iterable[tuple[str, str]]) -> None:
    for name, venue in spellings:
        found = session.scalars(select(VenueRow).where(VenueRow.name == venue)).one()
        session.add(VenueSpellingRow(name=name, venue=found))


def theme_names(session: Session) -> set[str]:
    return set(session.scalars(select(ThemeRow.name)))


def add_themes(session: Session, names: Iterable[str]) -> None:
    session.add_all(ThemeRow(name=name) for name in names)


def theme_spellings(session: Session) -> dict[str, str]:
    return {row.name: row.theme.name for row in session.scalars(select(ThemeSpellingRow))}


def add_theme_spellings(session: Session, spellings: Iterable[tuple[str, str]]) -> None:
    for name, theme in spellings:
        found = session.scalars(select(ThemeRow).where(ThemeRow.name == theme)).one()
        session.add(ThemeSpellingRow(name=name, theme=found))


def odd_name_answers(session: Session, provider: str) -> dict[str, tuple[str, SetName | NotASet]]:
    return {
        row.provider_id: (row.name, _odd_name_answer(row))
        for row in session.scalars(select(OddNameRow).where(OddNameRow.provider == provider))
    }


def remember_odd_names(
    session: Session, provider: str, answers: Iterable[tuple[music_library.Playlist, SetName | NotASet]]
) -> None:
    for playlist, answer in answers:
        row = session.scalars(
            select(OddNameRow).where(OddNameRow.provider == provider, OddNameRow.provider_id == playlist.id)
        ).one_or_none()
        if row is None:
            row = OddNameRow(provider=provider, provider_id=playlist.id)
            session.add(row)
        row.name = playlist.name
        if isinstance(answer, SetName):
            row.venue, row.set_date, row.theme = answer.venue, answer.set_date, answer.theme
        else:
            row.venue, row.set_date, row.theme = None, None, None


def _odd_name_answer(row: OddNameRow) -> SetName | NotASet:
    if row.venue is None or row.set_date is None:
        return NotASet()
    return SetName(venue=row.venue, set_date=row.set_date, theme=row.theme)
