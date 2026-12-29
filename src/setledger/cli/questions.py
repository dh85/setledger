"""The import's questions, asked as prompts in the terminal."""

import re
from datetime import date, datetime

from setledger.domain import NotASet, SetName, written_set_date
from setledger.operations import (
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
from setledger.text import one_line, recording_text


class NoAnswer(Exception):
    """The terminal closed before the DJ answered a question."""


_YES_NO_LATER: dict[str, bool | None] = {"y": True, "yes": True, "n": False, "no": False, "l": None, "later": None}
"""The answers to a yes or no question that can be left for later: None is later."""


class TerminalAsker:
    """Asks the import's questions as prompts in the terminal."""

    def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
        return frozenset(
            name for name in question.names if _yes(f'Is "{one_line(name)}" a standard venue name? [y/n] ')
        )

    def confirm_themes(self, question: ConfirmThemes) -> frozenset[str]:
        return frozenset(theme for theme in question.themes if _yes(f'Is "{one_line(theme)}" a theme? [y/n] '))

    def resolve_odd_name(self, question: OddName) -> SetName | NotASet | None:
        prompt = (
            f"\"{one_line(question.name)}\" looks like a set playlist's, but doesn't fit "
            '"<venue> <YYYY.MM.DD> (<theme>)". Is it a set? [y/n/later] '
        )
        # Shown back before it's kept, since the answer is remembered: a mistyped set date would stay. Not confirming
        # it asks again from the start, so the DJ can still say it isn't a set, or leave it for later.
        while True:
            is_set = choice(prompt, _YES_NO_LATER)
            if is_set is None:
                return None
            if not is_set:
                return NotASet()
            answer = SetName(venue=_venue(), set_date=_set_date(), theme=_theme())
            if _yes(f'  Import it as "{one_line(answer.playlist_name())}"? [y/n] '):
                return answer

    def resolve_venue_spelling(self, question: VenueSpelling) -> str | None:
        print(f'Is "{one_line(question.name)}" another spelling of one of these venues?')
        chosen = _numbered([one_line(venue) for venue in question.venues])
        return None if chosen is None else question.venues[chosen]

    def resolve_theme_spelling(self, question: ThemeSpelling) -> str | None:
        print(f'Is "{one_line(question.theme)}" another spelling of one of these themes?')
        chosen = _numbered([one_line(theme) for theme in question.themes])
        return None if chosen is None else question.themes[chosen]

    def resolve_duplicate_set(self, question: DuplicateSet) -> int | None:
        written = written_set_date(question.set_date)
        print(f"These set playlists all name the set at {one_line(question.venue)} on {written}. Which is the set?")
        # Two playlists with one name are told apart by their IDs, which the DJ can see in a playlist's share link.
        repeated = {name for name in question.names if question.names.count(name) > 1}
        return _numbered(
            [
                f'"{one_line(name)}"' + (f" (Spotify ID {one_line(question.ids[at])})" if name in repeated else "")
                for at, name in enumerate(question.names)
            ]
        )

    def can_replace_unavailable(self, question: ReplaceUnavailable) -> bool:
        are, them = ("aren't", "them") if len(question.positions) > 1 else ("isn't", "it")
        return _yes(
            f'"{one_line(question.name)}": {_items(question.positions)} {are} available on Spotify. '
            f"Will you replace {them} before the next import? [y/n] "
        )

    def keep_episode(self, question: KeepEpisode) -> bool:
        episode = "an episode with no title" if question.title is None else f'the episode "{one_line(question.title)}"'
        return _yes(
            f'"{one_line(question.name)}": item {question.position} is {episode}. Is it part of the set? [y/n] '
        )

    def resolve_song_twice(self, question: SongTwice) -> frozenset[int] | None:
        artists = ", ".join(one_line(artist) for artist in question.artists)
        song = f"{artists} — {one_line(question.title)}" if artists else one_line(question.title)
        items = _items(question.positions)
        played = choice(
            f'"{one_line(question.name)}" holds "{song}" at {items}. Was it played each time? [y/n/later] ',
            _YES_NO_LATER,
        )
        if played is None:
            return None
        if played:
            return frozenset()
        while True:
            written = _answer("  Which weren't played? Their numbers: ").replace(",", " ").split()
            numbers = frozenset(int(number) for number in written if number.isdecimal())
            if len(numbers) < len(written) or not numbers or not numbers <= set(question.positions):
                print(f"  Only {items} hold it.")
            elif numbers == set(question.positions):
                print(f"  Keep at least one of {items}.")
            else:
                return numbers

    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        print("Are these recordings one song? Answer y if they are, n if they're different songs, or later.")
        return tuple(
            choice(f'  "{recording_text(pair.first)}" and "{recording_text(pair.second)}"? [y/n/later] ', _YES_NO_LATER)
            for pair in question.pairs
        )


def _items(positions: tuple[int, ...]) -> str:
    """Items' positions as the DJ reads them: "item 2", or "items 1, 3 and 5"."""
    *before, last = [str(position) for position in positions]
    return f"items {', '.join(before)} and {last}" if before else f"item {last}"


def _numbered(choices: list[str]) -> int | None:
    """Where the DJ's choice comes in the choices, numbered for them from 1, or None to decide later."""
    for number, text in enumerate(choices, start=1):
        print(f"  {number}. {text}")
    numbers: dict[str, int | None] = {str(number): number - 1 for number in range(1, len(choices) + 1)}
    return choice("Its number, or later: ", numbers | {"l": None, "later": None})


def _yes(prompt: str) -> bool:
    """The DJ's yes or no, asking again until it's one of them."""
    return choice(prompt, {"y": True, "yes": True, "n": False, "no": False})


def choice[T](prompt: str, choices: dict[str, T]) -> T:
    """What the DJ's answer stands for, asking again until it's one of the choices."""
    while True:
        answer = _answer(prompt).lower()
        if answer in choices:
            return choices[answer]


def _answer(prompt: str) -> str:
    """The DJ's answer, without spaces at either end."""
    try:
        return input(prompt).strip()
    # Nothing is stored until every question is answered. Ctrl-C goes on up, to stop the import as it would anywhere.
    except EOFError:
        raise NoAnswer from None


def _venue() -> str:
    while not (venue := _answer("  Venue: ")):
        pass
    return venue


_WRITTEN_DATE = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}")


def _set_date() -> date:
    while True:
        written = _answer("  Set date (YYYY.MM.DD): ")
        if _WRITTEN_DATE.fullmatch(written):
            try:
                return datetime.strptime(written, "%Y.%m.%d").date()
            except ValueError:
                pass
        print(f'  "{one_line(written)}" isn\'t a date written YYYY.MM.DD.')


def _theme() -> str | None:
    while True:
        theme = _answer("  Theme (leave empty for none): ")
        if "(" not in theme and ")" not in theme:
            return theme or None
        print("  A theme can't hold brackets.")
