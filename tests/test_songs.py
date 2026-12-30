"""The domain as plain Python: the rules for grouping recordings into songs, and that it loads no outside system."""

import dataclasses
import re
import subprocess
import sys

import pytest
from hypothesis import given
from hypothesis import strategies as st

from setledger.domain import Artist, Recording, near_miss, same_song_automatically

ARTIST_A = Artist(id=1, name="Artist A")
ARTIST_B = Artist(id=2, name="Artist B")


def _recording(title: str, *artists: Artist) -> Recording:
    return Recording(
        id=1,
        song=1,
        title=title,
        artists=artists or (ARTIST_A,),
        isrc=None,
        duration_ms=200000,
        release_date="2001",
        local=False,
    )


@pytest.mark.parametrize(
    ("original", "version"),
    [
        ("Song", "Song - Remastered"),
        ("Song", "Song - 2011 Remaster"),
        ("Song", "Song - Remastered 2009"),
        ("Song", "Song (Radio Edit)"),
        ("Song", "Song [Extended Mix]"),
        ("Song", "Song - Single Version"),
        ("Song", "Song (Mono)"),
        ("Song", "Song - Deluxe Edition"),
        ("Song", "Song (Explicit)"),
        ("Song", "Song - Bonus Track"),
        ("Song", "Song (Club Remix)"),
        ("Song", "Song - Radio Edit - 2011 Remaster"),
        ("Song (Radio Edit)", "Song [Extended Mix]"),
        ("Song", "SONG  -  remastered"),
    ],
)
def test_recordings_differing_only_in_a_version_suffix_are_one_song_automatically(original: str, version: str) -> None:
    assert same_song_automatically(_recording(original), _recording(version))


@pytest.mark.parametrize(
    ("original", "other"),
    [
        ("Song", "Song - Live"),
        ("Song", "Song (Live at Wembley) - 2011 Remaster"),
        ("Song - Live at Wembley", "Song - Live in Tokyo"),
        ("Song", "Song - Acoustic Version"),
        ("Song", "Song (Unplugged)"),
        ("Song", "Song - Demo"),
        ("Song", "Song (Instrumental Version)"),
        ("Song", "Song (feat. Artist C)"),
        ("Song", "Another Song"),
    ],
)
def test_recordings_differing_in_more_than_a_version_suffix_are_not_one_song_automatically(
    original: str, other: str
) -> None:
    assert not same_song_automatically(_recording(original), _recording(other))


def test_a_live_recording_marked_the_same_way_with_another_version_suffix_is_one_song_automatically() -> None:
    assert same_song_automatically(
        _recording("Song - Live at Wembley"), _recording("Song (Live at Wembley) [2011 Remaster]")
    )


def test_a_cover_by_another_artist_is_not_one_song_automatically() -> None:
    assert not same_song_automatically(_recording("Song", ARTIST_A), _recording("Song", ARTIST_B))


def test_two_artists_with_one_name_are_told_apart_by_their_identity() -> None:
    namesake = Artist(id=3, name=ARTIST_A.name)

    assert not same_song_automatically(_recording("Song", ARTIST_A), _recording("Song", namesake))


def test_the_same_artists_credited_in_another_order_are_one_song_automatically() -> None:
    assert same_song_automatically(_recording("Song", ARTIST_A, ARTIST_B), _recording("Song", ARTIST_B, ARTIST_A))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Song", "Song - Demo"),
        ("Song", "Song (Instrumental Version)"),
        ("Song", "Song (feat. Artist C)"),
        ("Song - Live at Wembley", "Song - Live in Tokyo"),
        ("Don't Stop Me Now", "Dont Stop Me Now"),
        ("Rock & Roll", "Rock and Roll"),
    ],
)
def test_recordings_by_one_lead_artist_with_nearly_the_same_title_are_a_near_miss(first: str, second: str) -> None:
    assert near_miss(_recording(first), _recording(second))


def test_a_remix_crediting_its_remixer_is_a_near_miss() -> None:
    assert near_miss(_recording("Song", ARTIST_A), _recording("Song - Artist B Remix", ARTIST_A, ARTIST_B))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Song", "Song - Remastered"),
        ("Song", "Another Song Entirely"),
        ("Song", "Song - Live"),
        ("Song", "Song (Acoustic)"),
        ("Song - Live", "Song (Acoustic)"),
    ],
)
def test_recordings_that_are_one_song_automatically_or_clearly_apart_are_not_a_near_miss(
    first: str, second: str
) -> None:
    assert not near_miss(_recording(first), _recording(second))


def test_a_cover_by_another_lead_artist_is_not_a_near_miss() -> None:
    assert not near_miss(_recording("Song", ARTIST_A), _recording("Song", ARTIST_B, ARTIST_A))


def test_recordings_with_no_artists_are_never_one_song_automatically() -> None:
    alone = dataclasses.replace(_recording("Song"), artists=())

    assert not same_song_automatically(alone, alone)
    assert not near_miss(alone, dataclasses.replace(alone, title="Song - Demo"))


# Titles of their own, with no word that marks a recording live, acoustic or unplugged.
_TITLES = st.text(st.characters(categories=["L", "N", "Zs", "P"]), min_size=1, max_size=30).filter(
    lambda title: not re.search(r"live|acoustic|unplugged", title, re.IGNORECASE)
)
_SUFFIXES = st.lists(
    st.sampled_from(
        [" - Remastered", " (Radio Edit)", " [Extended Mix]", " - Demo", " (feat. Artist C)", " - 2011 Remaster"]
    ),
    max_size=3,
).map("".join)
_ARTISTS = st.lists(st.builds(Artist, id=st.integers(1, 4), name=st.just("Artist")), min_size=1, max_size=3).map(tuple)
_MARKS = st.sampled_from([" - Live", " (Live at Wembley)", " - Acoustic Version", " (Unplugged)"])


@given(title=_TITLES, suffixes=_SUFFIXES, first=_ARTISTS, second=_ARTISTS)
def test_recordings_whose_artists_differ_are_never_one_song_automatically(
    title: str, suffixes: str, first: tuple[Artist, ...], second: tuple[Artist, ...]
) -> None:
    if set(first) != set(second):
        assert not same_song_automatically(_recording(title, *first), _recording(title + suffixes, *second))


@given(title=_TITLES, suffixes=_SUFFIXES, other_suffixes=_SUFFIXES, mark=_MARKS, artists=_ARTISTS)
def test_a_recording_marked_live_is_never_grouped_with_or_asked_about_alongside_one_that_is_not(
    title: str, suffixes: str, other_suffixes: str, mark: str, artists: tuple[Artist, ...]
) -> None:
    marked = _recording(title + mark + suffixes, *artists)
    unmarked = _recording(title + other_suffixes, *artists)

    assert not same_song_automatically(marked, unmarked)
    assert not near_miss(marked, unmarked)


def test_a_local_file_is_never_one_song_automatically_or_a_near_miss() -> None:
    local = dataclasses.replace(_recording("Song"), local=True)

    assert not same_song_automatically(local, _recording("Song"))
    assert not same_song_automatically(local, local)
    assert not near_miss(local, _recording("Song - Demo"))
    assert not near_miss(_recording("Song - Demo"), local)


def test_a_curly_apostrophe_is_a_straight_one() -> None:
    assert same_song_automatically(_recording("Don\u2019t Stop - Remastered"), _recording("Don't Stop"))


def test_a_recording_marked_both_live_and_acoustic_is_not_a_near_miss_with_one_marked_live_only() -> None:
    assert not near_miss(_recording("Song (Live) (Acoustic)"), _recording("Song - Live"))


def test_titles_alike_only_in_a_suffix_they_share_are_not_a_near_miss() -> None:
    assert not near_miss(_recording("Ab (Demo)"), _recording("Xy (Demo)"))


def test_a_recording_with_no_artists_is_not_a_near_miss_with_one_that_has_them() -> None:
    alone = dataclasses.replace(_recording("Song - Demo"), artists=())

    assert not near_miss(_recording("Song"), alone)
    assert not near_miss(alone, _recording("Song"))


def test_titles_alike_only_in_several_suffixes_they_share_are_not_a_near_miss() -> None:
    assert not near_miss(_recording("Abc (A) (B)"), _recording("Def (A) (B)"))


def test_a_title_with_the_same_letters_in_another_order_is_not_a_near_miss() -> None:
    assert not near_miss(_recording("Anthem"), _recording("Mehtna"))


@pytest.mark.parametrize(
    ("original", "other"),
    [
        ("Sgt. Pepper's Band - Remastered 2009", "Sgt. Pepper's Band - Reprise / Remastered 2009"),
        ("Song", "Song - Take 2 / Mono"),
        ("Hey", "Hey - You (Remastered)"),
    ],
)
def test_a_suffix_naming_a_version_and_something_else_keeps_the_something_else(original: str, other: str) -> None:
    assert not same_song_automatically(_recording(original), _recording(other))
    assert near_miss(_recording(original), _recording(other))


def test_a_suffix_naming_only_versions_is_removed_whole() -> None:
    assert same_song_automatically(_recording("Song"), _recording("Song - Mono / Remastered 2009"))
    assert same_song_automatically(_recording("Song - Take 2 / Mono"), _recording("Song (Take 2) [Mono Version]"))


def test_a_version_named_beside_a_live_marker_is_removed() -> None:
    assert same_song_automatically(_recording("Song - Live"), _recording("Song - Live / Remastered 2011"))


def test_a_live_marker_in_a_suffix_holding_brackets_of_its_own_is_found() -> None:
    nested = _recording("A Very Long Song Title That Goes On (Live [Mono])")

    assert not near_miss(nested, _recording("A Very Long Song Title That Goes On"))
    assert same_song_automatically(nested, _recording("A Very Long Song Title That Goes On - Live"))


@pytest.mark.parametrize("dash", ["\u2013", "\u2014"])
def test_a_version_suffix_after_an_en_or_em_dash_is_removed(dash: str) -> None:
    assert same_song_automatically(_recording("Song"), _recording(f"Song {dash} Remastered"))


def test_importing_the_domain_loads_neither_spotify_nor_the_database() -> None:
    """In a fresh process, as the tests themselves have already imported everything."""
    script = "import sys, setledger.domain; print(*sorted({'spotipy', 'sqlalchemy'} & sys.modules.keys()))"

    ran = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)

    assert ran.stdout.split() == []
