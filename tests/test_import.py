"""The first import from history, through the operations, with a fake music library and a real archive."""

import contextlib
import dataclasses
import itertools
import re
import sqlite3
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from support import DJ, FakeMusicLibrary, archive_from_before_songs, made_up_track, set_playlist

from setledger import domain
from setledger.domain import Recording, SetName, Status, UnknownTrack
from setledger.music_library import Artist, Episode, Item, SourceError, Track, UnavailableItem, UnreadableListing
from setledger.operations import (
    AskingNearMisses,
    ConfirmThemes,
    ConfirmVenueNames,
    CorrectedName,
    DuplicateSet,
    Grouped,
    ImportSummary,
    KeepEpisode,
    LeadArtistTwice,
    NearMisses,
    OddName,
    Reading,
    ReplaceUnavailable,
    Separated,
    SongTwice,
    ThemeSpelling,
    VenueSpelling,
    corrected_names,
    import_from_history,
    link_local_file,
    recordings_of_its_song,
    sets,
    ungroup,
)
from setledger.storage import Archive, RecordingNotFound, SongNotFound, StorageError, open_archive

TODAY = date(2026, 12, 28)


@pytest.fixture
def archive(new_archive: Path) -> Iterator[Archive]:
    with open_archive(new_archive) as opened:
        yield opened


def test_imports_each_set_playlist_with_its_tracks_in_playlist_order(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2025.10.31 (Halloween)"),
        [made_up_track("Thriller", "Artist A"), made_up_track("Zombie", "Artist B"), made_up_track("Ghost")],
    )
    library.add(set_playlist("Pepsi Blues 2025.11.04"), [made_up_track("Blue Song", "Artist C")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [
        (found.venue, found.set_date, found.theme, [track.title for track in _recordings(found)])
        for found in sets(archive, TODAY)
    ] == [
        ("DD Rock", date(2025, 10, 31), "Halloween", ["Thriller", "Zombie", "Ghost"]),
        ("Pepsi Blues", date(2025, 11, 4), None, ["Blue Song"]),
    ]


def _library(*playlists: tuple[str, list[Item]], not_owned: tuple[str, ...] = ()) -> FakeMusicLibrary:
    library = FakeMusicLibrary()
    for name, items in playlists:
        library.add(set_playlist(name), items)
    for name in not_owned:
        library.add(set_playlist(name, owner="another-dj"), [made_up_track("Their Song", "Their Artist")])
    return library


def test_a_set_dated_before_today_is_performed_and_one_dated_today_or_later_is_planned(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2026.12.27", [made_up_track("Yesterday")]),
        ("DD Rock 2026.12.28", [made_up_track("Today")]),
        ("DD Rock 2026.12.29", [made_up_track("Tomorrow")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.status for found in sets(archive, TODAY)] == [Status.PERFORMED, Status.PLANNED, Status.PLANNED]
    assert (summary.performed, summary.planned) == (1, 2)


def test_a_recording_on_two_releases_is_one_recording_matched_by_its_isrc(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="single-anthem", isrc="GBAAA2500001")
    album = dataclasses.replace(single, id="album-anthem")
    library = _library(("DD Rock 2025.01.07", [single]), ("Pepsi Blues 2025.01.08", [album]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second
    assert first is not None
    assert first.isrc == "GBAAA2500001"


def test_a_recording_with_no_isrc_is_matched_by_its_provider_id(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem]), ("Pepsi Blues 2025.01.08", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second


def test_different_recordings_stay_apart(archive: Archive) -> None:
    original = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="original-anthem", isrc="GBAAA2500001")
    remake = dataclasses.replace(original, id="remade-anthem", isrc="GBAAA2500002")
    library = _library(("DD Rock 2025.01.07", [original]), ("Pepsi Blues 2025.01.08", [remake]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id


def test_artists_are_matched_by_provider_id_and_kept_in_credited_order(archive: Archive) -> None:
    duet = made_up_track("Duet", "Artist A", "Artist B")
    solo = made_up_track("Solo", "Artist B")
    same_name = dataclasses.replace(made_up_track("Other"), artists=(Artist("Artist B", "another-artist-id"),))
    library = _library(("DD Rock 2025.01.07", [duet, solo, same_name]))

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    duet_artists, solo_artists, other_artists = (recording.artists for recording in _recordings(found))
    assert [artist.name for artist in duet_artists] == ["Artist A", "Artist B"]
    assert solo_artists == duet_artists[1:]
    assert other_artists[0].name == "Artist B"
    assert other_artists[0] != duet_artists[1]


def test_an_artist_with_no_provider_id_is_kept_by_name(archive: Archive) -> None:
    demo = dataclasses.replace(
        made_up_track("Demo Take 3"), id=None, artists=(Artist("My Band", None), Artist(None, None)), local=True
    )
    library = _library(("DD Rock 2025.01.07", [demo, dataclasses.replace(demo, title="Demo Take 4")]))

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    first, second = _recordings(found)
    assert first is not None
    assert second is not None
    assert [artist.name for artist in first.artists] == ["My Band", None]
    # Two local files are two recordings, and nothing is guessed about their artists from their names.
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_an_item_that_is_not_a_track_keeps_its_position(archive: Archive) -> None:
    library = _library(
        (
            "DD Rock 2025.01.07",
            [made_up_track("Intro"), UnavailableItem(), Episode("A podcast episode"), made_up_track("Outro")],
        )
    )

    import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == [
        "Intro",
        "unknown track",
        "episode: A podcast episode",
        "Outro",
    ]


def _recordings(found: domain.Set) -> list[Recording]:
    """The set's recordings, for a set where every position is a track."""
    assert all(isinstance(track, Recording) for track in found.tracks)
    return [track for track in found.tracks if isinstance(track, Recording)]


def _described(item: Recording | domain.Episode | UnknownTrack) -> str:
    match item:
        case Recording():
            return item.title
        case domain.Episode():
            return f"episode: {item.title}"
        case UnknownTrack():
            return "unknown track"


def test_an_episode_with_no_title_is_kept_as_an_episode(archive: Archive) -> None:
    import_from_history(archive, _library(("DD Rock 2025.01.07", [Episode(None)])), DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert found.tracks == (domain.Episode(None),)


def test_each_episode_in_a_set_playlist_is_put_to_the_dj_by_position(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [Episode("A podcast episode"), made_up_track("Anthem"), Episode(None)]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    # Counted from 1, as the DJ sees them in the playlist.
    assert dj.asked_episodes == [
        KeepEpisode("DD Rock 2025.01.07", position=1, title="A podcast episode"),
        KeepEpisode("DD Rock 2025.01.07", position=3, title=None),
    ]


def test_an_episode_the_dj_calls_a_mistake_is_left_out_of_the_set(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), Episode("A podcast episode"), made_up_track("Outro")])
    )

    summary = import_from_history(archive, library, DJ(mistakes=frozenset({("DD Rock 2025.01.07", 2)})), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Outro"]
    assert summary.left_out_as_mistakes == ("DD Rock 2025.01.07",)


def test_an_episode_the_dj_keeps_keeps_its_position(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), Episode("A podcast episode"), made_up_track("Outro")])
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "episode: A podcast episode", "Outro"]
    assert summary.left_out_as_mistakes == ()


def test_episodes_are_not_asked_about_in_a_set_playlist_waiting_for_its_unavailable_items(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [Episode("A podcast episode"), UnavailableItem()]))
    dj = DJ(replaces=frozenset({"DD Rock 2025.01.07"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_episodes == []


def test_a_performed_set_holding_a_song_twice_is_put_to_the_dj_with_its_positions(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A", "Artist B")
    library = _library(
        ("DD Rock 2025.01.07", [anthem, Episode("A podcast episode"), made_up_track("Ballad", "Artist C"), anthem]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    # Counted from 1, as the DJ sees them in the playlist.
    assert dj.asked_songs_twice == [
        SongTwice("DD Rock 2025.01.07", title="Anthem", artists=("Artist A", "Artist B"), positions=(1, 4))
    ]


def test_one_recording_on_two_releases_in_a_performed_set_is_a_song_twice(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="single-anthem", isrc="GBAAA2500001")
    album = dataclasses.replace(single, id="album-anthem", isrc="gbaaa2500001 ")
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [single, album])), dj, TODAY)

    assert [question.positions for question in dj.asked_songs_twice] == [(1, 2)]


def test_a_song_twice_is_put_to_the_dj_once_for_every_position_it_holds(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    ballad = made_up_track("Ballad", "Artist B")
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [anthem, ballad, anthem, ballad, anthem])), dj, TODAY)

    assert [(question.title, question.positions) for question in dj.asked_songs_twice] == [
        ("Anthem", (1, 3, 5)),
        ("Ballad", (2, 4)),
    ]


def test_a_planned_set_and_two_local_files_are_not_asked_about_as_a_song_twice(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    demo = dataclasses.replace(made_up_track("Demo Take 3", "My Band"), id=None, local=True)
    other_demo = dataclasses.replace(demo, title="Demo Take 4")
    dj = DJ()

    import_from_history(
        archive,
        _library(("DD Rock 2026.12.29", [anthem, anthem]), ("DD Rock 2025.01.07", [demo, other_demo])),
        dj,
        TODAY,
    )

    assert dj.asked_songs_twice == []


def test_a_local_file_played_twice_in_a_set_is_asked_about_as_a_song_twice(archive: Archive) -> None:
    demo = dataclasses.replace(made_up_track("Demo Take 3", "My Band"), id=None, local=True)
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [demo, demo])), dj, TODAY)

    assert [question.title for question in dj.asked_songs_twice] == ["Demo Take 3"]


def test_a_song_the_dj_says_was_played_twice_keeps_every_position(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")

    summary = import_from_history(archive, _library(("DD Rock 2025.01.07", [anthem, anthem])), DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Anthem", "Anthem"]
    assert summary.left_out_as_mistakes == ()


def test_a_position_the_dj_calls_a_mistake_for_a_song_twice_is_left_out(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem, made_up_track("Ballad"), anthem, made_up_track("Outro")]))

    summary = import_from_history(archive, library, DJ(songs_twice={"DD Rock 2025.01.07": frozenset({3})}), TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Anthem", "Ballad", "Outro"]
    assert (summary.performed, summary.left_out_as_mistakes) == (1, ("DD Rock 2025.01.07",))


def test_a_song_twice_left_for_later_leaves_its_set_out_and_asks_again(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem, anthem]), ("DD Rock 2025.01.14", [anthem]))

    summary = import_from_history(archive, library, DJ(songs_twice={"DD Rock 2025.01.07": None}), TODAY)
    again = DJ()
    import_from_history(archive, library, again, TODAY)

    assert summary.songs_twice_for_later == ("DD Rock 2025.01.07",)
    assert summary.performed == 1
    assert len(again.asked_songs_twice) == 1
    assert len(sets(archive, TODAY)) == 2


def test_a_set_left_for_later_for_a_song_twice_is_not_called_imported_with_unknown_tracks(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem, UnavailableItem(), anthem]))

    summary = import_from_history(archive, library, DJ(songs_twice={"DD Rock 2025.01.07": None}), TODAY)

    assert (summary.performed, summary.with_unknown_tracks) == (0, ())
    assert summary.songs_twice_for_later == ("DD Rock 2025.01.07",)


def test_unknown_tracks_a_song_twice_and_an_episode_in_one_set_each_keep_their_positions(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [anthem, UnavailableItem(), Episode("Mistake"), anthem, Episode("Played"), anthem])
    )
    dj = DJ(songs_twice={"DD Rock 2025.01.07": frozenset({4})}, mistakes=frozenset({("DD Rock 2025.01.07", 3)}))

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Anthem", "unknown track", "episode: Played", "Anthem"]
    assert [question.positions for question in dj.asked_songs_twice] == [(1, 4, 6)]
    assert [question.position for question in dj.asked_episodes] == [3, 5]
    assert summary.with_unknown_tracks == summary.left_out_as_mistakes == ("DD Rock 2025.01.07",)


def test_a_song_twice_left_for_later_asks_nothing_about_its_episodes(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    dj = DJ(songs_twice={"DD Rock 2025.01.07": None})

    import_from_history(
        archive, _library(("DD Rock 2025.01.07", [anthem, Episode("A podcast episode"), anthem])), dj, TODAY
    )

    assert dj.asked_episodes == []


@pytest.mark.parametrize("left_out", [frozenset({2}), frozenset({1, 3})])
def test_leaving_out_a_position_a_song_twice_does_not_hold_or_every_one_it_holds_is_refused_and_its_set_not_stored(
    archive: Archive, left_out: frozenset[int]
) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem, made_up_track("Ballad"), anthem]))

    with pytest.raises(ValueError, match="Anthem"):
        import_from_history(archive, library, DJ(songs_twice={"DD Rock 2025.01.07": left_out}), TODAY)

    assert sets(archive, TODAY) == []


def test_a_lead_artist_twice_in_a_performed_set_is_only_a_warning_in_the_summary(archive: Archive) -> None:
    library = _library(
        (
            "DD Rock 2025.01.07",
            [
                made_up_track("Anthem", "Artist A"),
                made_up_track("Duet", "Artist B", "Artist A"),
                made_up_track("Ballad", "Artist A", "Artist C"),
                made_up_track("Request", "Artist B"),
            ],
        ),
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = sets(archive, TODAY)
    assert len(found.tracks) == 4
    assert summary.lead_artists_twice == (
        LeadArtistTwice("DD Rock 2025.01.07", "Artist A"),
        LeadArtistTwice("DD Rock 2025.01.07", "Artist B"),
    )
    assert dj.asked_songs_twice == []


def test_a_lead_artist_is_known_by_their_identity_not_their_name(archive: Archive) -> None:
    same_name = dataclasses.replace(made_up_track("Other"), artists=(Artist("Artist A", "another-artist-id"),))
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), same_name]))

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.lead_artists_twice == ()


def test_a_song_played_twice_and_a_planned_set_bring_no_lead_artist_warning(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [anthem, anthem]),
        ("DD Rock 2026.12.29", [anthem, made_up_track("Ballad", "Artist A")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.lead_artists_twice == ()


def test_the_dj_is_asked_about_a_set_playlists_unavailable_items_by_position(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem(), made_up_track("Song"), UnavailableItem()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    # Counted from 1, as the DJ sees them in the playlist.
    assert dj.asked_to_replace == [ReplaceUnavailable("DD Rock 2025.01.07", positions=(2, 4))]


def test_unavailable_items_the_dj_cannot_replace_are_kept_as_unknown_tracks_and_reported(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert found.tracks[1] == UnknownTrack()
    assert summary.performed == 1
    assert summary.with_unknown_tracks == ("DD Rock 2025.01.07",)


def test_a_set_playlist_whose_unavailable_items_the_dj_will_replace_waits_for_the_next_import(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))

    summary = import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert sets(archive, TODAY) == []
    assert (summary.performed, summary.to_replace) == (0, ("DD Rock 2025.01.07",))


def test_the_set_playlists_after_one_left_to_replace_are_still_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [UnavailableItem()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 14)]


def test_a_set_playlist_is_imported_once_the_dj_has_replaced_its_unavailable_items(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))
    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Intro"), made_up_track("Replacement")]
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = sets(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Replacement"]
    assert (summary.performed, dj.asked_to_replace) == (1, [])


def test_a_set_playlist_with_no_unavailable_items_asks_nothing_about_them(archive: Archive) -> None:
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), dj, TODAY)

    assert dj.asked_to_replace == []


def test_progress_carries_what_the_import_has_done_so_far(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.28", [made_up_track("Anthem")]),
    )
    del library.playlist_items["playlist-DD Rock 2025.01.14"]
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    # As the last playlist is read: the two before it are done, one imported and one unreadable.
    so_far = reported[-1].so_far
    assert (so_far.performed, [found.name for found in so_far.unreadable]) == (1, ["DD Rock 2025.01.14"])
    assert so_far.duplicates == ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)")


def test_importing_again_changes_nothing_and_asks_nothing(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("Pepsi Blues 2026.12.30", [made_up_track("Planned Song", "Artist B")]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    before = sets(archive, TODAY)
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert sets(archive, TODAY) == before
    assert again.asked == []
    assert summary == ImportSummary(
        performed=0, planned=0, already_archived=2, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_a_new_set_at_a_known_venue_is_imported_without_asking(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary.performed == 1
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 14)]


def test_the_dj_confirms_the_new_venue_names_before_any_set_is_stored(archive: Archive) -> None:
    library = _library(
        ("Pepsi Blues 2025.01.08", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    stored_when_asked: list[int] = []

    class Watching(DJ):
        def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
            stored_when_asked.append(len(sets(archive, TODAY)))
            return super().confirm_venue_names(question)

    dj = Watching()
    import_from_history(archive, library, dj, TODAY)

    assert dj.asked == [ConfirmVenueNames(("DD Rock", "Pepsi Blues"))]
    assert stored_when_asked == [0]


def test_a_set_at_a_venue_the_dj_does_not_confirm_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Double D Rock"})), TODAY)
    again = DJ(rejects=frozenset({"Double D Rock"}))
    import_from_history(archive, library, again, TODAY)

    assert [found.venue for found in sets(archive, TODAY)] == ["DD Rock"]
    # Named, so the DJ can see which sets wait on the venue name.
    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)
    assert again.asked == [ConfirmVenueNames(("Double D Rock",))]


def test_a_venue_spelling_the_dj_does_not_confirm_is_put_to_them_with_the_most_likely_venue_first(
    archive: Archive,
) -> None:
    library = _library(
        ("Pepsi Blues 2025.01.08", [made_up_track("Anthem")]),
        ("Peaches & Cream 2025.01.09", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
        ("PEPSI BLUEZ 2019.01.09", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock", "PEPSI BLUEZ"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_spellings == [
        VenueSpelling("Double D Rock", ("DD Rock", "Peaches & Cream", "Pepsi Blues")),
        VenueSpelling("PEPSI BLUEZ", ("Pepsi Blues", "Peaches & Cream", "DD Rock")),
    ]


def test_a_venue_spelling_the_dj_says_is_an_existing_venue_files_its_sets_under_that_venue(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08 (Xmas)", [made_up_track("Anthem")]),
    )
    listed = list(library.listed)
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [(found.venue, found.set_date) for found in sets(archive, TODAY)] == [
        ("DD Rock", date(2019, 1, 8)),
        ("DD Rock", date(2025, 1, 7)),
    ]
    assert summary.unconfirmed_venue == ()
    # Waiting to be renamed in the provider, and nothing is written there.
    assert summary.corrected == (CorrectedName("Double D Rock 2019.01.08 (Xmas)", "DD Rock 2019.01.08 (Xmas)"),)
    assert corrected_names(archive) == [CorrectedName("Double D Rock 2019.01.08 (Xmas)", "DD Rock 2019.01.08 (Xmas)")]
    assert library.listed == listed


def test_a_venue_spelling_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rok 2019.01.15", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"DD Rok", "Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.name for question in dj.asked_spellings] == ["DD Rok", "Double D Rock"]
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2019, 1, 8), date(2025, 1, 7)]
    assert summary.unconfirmed_venue == ("DD Rok 2019.01.15",)


def test_a_remembered_venue_spelling_is_recognised_at_a_later_import_without_asking(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    import_from_history(
        archive, library, DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"}), TODAY
    )
    library.add(set_playlist("Double D Rock 2019.01.15"), [made_up_track("Anthem")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert (again.asked, again.asked_spellings) == ([], [])
    assert summary.corrected == (CorrectedName("Double D Rock 2019.01.15", "DD Rock 2019.01.15"),)
    assert [found.venue for found in sets(archive, TODAY)] == ["DD Rock"] * 3


def test_a_venue_spelling_left_for_later_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Double D Rock"})), TODAY)
    again = DJ(rejects=frozenset({"Double D Rock"}))
    import_from_history(archive, library, again, TODAY)

    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)
    assert [question.name for question in again.asked_spellings] == ["Double D Rock"]


def test_a_venue_spelling_is_not_asked_about_when_there_is_no_standard_venue_name(archive: Archive) -> None:
    library = _library(("Double D Rock 2019.01.08", [made_up_track("Anthem")]))
    dj = DJ(rejects=frozenset({"Double D Rock"}))

    summary = import_from_history(archive, library, dj, TODAY)

    assert dj.asked_spellings == []
    assert summary.unconfirmed_venue == ("Double D Rock 2019.01.08",)


def test_a_venue_spelling_answered_with_a_name_that_is_not_a_standard_venue_is_refused_and_nothing_stored(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "Made Up Venue"})

    with pytest.raises(ValueError, match="Made Up Venue"):
        import_from_history(archive, library, dj, TODAY)

    assert (sets(archive, TODAY), archive.venue_names()) == ([], set())


def test_two_spellings_of_a_venue_for_one_set_date_are_a_duplicate_set(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2019.01.08", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    dj = DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"})

    import_from_history(archive, library, dj, TODAY)

    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2019, 1, 8),
            ("DD Rock 2019.01.08", "Double D Rock 2019.01.08"),
            ("playlist-DD Rock 2019.01.08", "playlist-Double D Rock 2019.01.08"),
        )
    ]


def test_an_odd_name_resolved_at_a_remembered_venue_spelling_is_filed_under_its_venue(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Double D Rock 2019.01.08", [made_up_track("Anthem")]),
    )
    import_from_history(
        archive, library, DJ(rejects=frozenset({"Double D Rock"}), spellings={"Double D Rock": "DD Rock"}), TODAY
    )
    library.add(set_playlist("Double D Rock 15.1.2019"), [made_up_track("Anthem")])
    again = DJ(resolves={"Double D Rock 15.1.2019": SetName("Double D Rock", date(2019, 1, 15), None)})

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary.corrected == (CorrectedName("Double D Rock 15.1.2019", "DD Rock 2019.01.15"),)


def test_an_entry_the_library_could_not_read_in_its_list_of_playlists_is_named_and_the_rest_imported(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    unreadable = UnreadableListing(position=2, name="Gym Mix", reason="id")
    library.unreadable_listings.append(unreadable)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert summary.unreadable_listings == (unreadable,)


def test_an_answer_naming_a_venue_that_was_not_proposed_adds_nothing(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))

    class Inventing(DJ):
        def confirm_venue_names(self, question: ConfirmVenueNames) -> frozenset[str]:
            return super().confirm_venue_names(question) | {"Made Up Venue"}

    import_from_history(archive, library, Inventing(), TODAY)
    again = DJ()
    library.add(set_playlist("Made Up Venue 2025.02.01"), [made_up_track("Anthem")])
    import_from_history(archive, library, again, TODAY)

    assert again.asked == [ConfirmVenueNames(("Made Up Venue",))]


def test_only_playlists_the_dj_owns_whose_names_strictly_name_a_set_are_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14 (Xmas)", [made_up_track("Anthem")]),
        ("Gym Mix", [made_up_track("Anthem")]),
        ("DD Rock 07.01.2025", [made_up_track("Anthem")]),
        ("DD Rock 2025.02.30", [made_up_track("Anthem")]),
        ("2025.01.21", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.28 extra", [made_up_track("Anthem")]),
        not_owned=("DD Rock 2025.02.04",),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert [(found.set_date, found.theme) for found in sets(archive, TODAY)] == [
        (date(2025, 1, 7), None),
        (date(2025, 1, 14), "Xmas"),
    ]
    assert dj.asked == [ConfirmVenueNames(("DD Rock",))]


def test_playlists_with_no_date_and_playlists_the_dj_does_not_own_are_only_counted(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("Gym Mix", [made_up_track("Anthem")]),
        ("Party 2024", [made_up_track("Anthem")]),
        ("Top 40 of May", [made_up_track("Anthem")]),
        ("Mayhem 2024", [made_up_track("Anthem")]),
        ("Jan Feb Mar 2024", [made_up_track("Anthem")]),
        # Words that only begin like a month's name.
        ("Decades 80 90", [made_up_track("Anthem")]),
        ("Mayhem 12 2025", [made_up_track("Anthem")]),
        ("Marvel 3 2019", [made_up_track("Anthem")]),
        not_owned=("DD Rock 2025.02.04", "Their Mix"),
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7)]
    assert (summary.undated, summary.not_owned) == (8, 2)
    assert dj.asked == [ConfirmVenueNames(("DD Rock",))]
    assert dj.odd_names == []


def test_each_kind_of_odd_name_is_put_to_the_dj(archive: Archive) -> None:
    odd = [
        "DD Rock 07.01.2025",
        "DD Rock 2025.02.30",
        "2025.01.21",
        "DD Rock 2025.01.28 extra",
        "Pepsi Blues 2025-03-04",
        "Pepsi Blues 2025 03 11",
        "Pepsi Blues 2025_03_18",
        "DD Rock 22 Dec 2025",
        "DD Rock 30th September 2025",
        "DD Rock December 23, 2025",
        "DD Rock Sept 2nd 2025",
        "DD Rock 7-Jan-2025",
        "DD Rock 2025-Jan-07",
        "DD Rock 7.Jan.2025",
        "DD Rock 2025 Jan 07",
        "DD Rock 07 - 01 - 2025",
        "DD Rock 2025. 01. 07",
        "DD Rock2025.01.07",
        "DDRock20250107",
        "DD Rock 2025.01.07Xmas",
        "DD Rock 7th of January 2025",
        "DD Rock 1 Mar. 2025",
        "DD Rock Sep 9 2025",
        "DD Rock 4 June 2025",
    ]
    library = FakeMusicLibrary()
    for name in odd:
        library.add(set_playlist(name), [made_up_track("Anthem")])
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert sorted(question.name for question in dj.odd_names) == sorted(odd)


def test_an_odd_name_resolved_as_a_set_is_stored_with_its_corrected_venue_set_date_and_theme(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 31.10.2025 Halloween", [made_up_track("Thriller")]),
        ("2025.11.04", [made_up_track("Blue Song")]),
    )
    dj = DJ(
        resolves={
            "DD Rock 31.10.2025 Halloween": SetName("DD Rock", date(2025, 10, 31), "Halloween"),
            "2025.11.04": SetName("Pepsi Blues", date(2025, 11, 4), None),
        }
    )

    summary = import_from_history(archive, library, dj, TODAY)

    assert [
        (found.venue, found.set_date, found.theme, [track.title for track in _recordings(found)])
        for found in sets(archive, TODAY)
    ] == [
        ("DD Rock", date(2025, 10, 31), "Halloween", ["Thriller"]),
        ("Pepsi Blues", date(2025, 11, 4), None, ["Blue Song"]),
    ]
    assert summary.performed == 2
    assert dj.asked == [ConfirmVenueNames(("DD Rock", "Pepsi Blues"))]


def test_a_playlist_marked_as_not_a_set_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("Best of 2025.01-2025.06", [made_up_track("Anthem")]), ("Best of 2025.07-2025.12", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert (again.odd_names, sets(archive, TODAY)) == ([], [])
    assert summary.not_a_set == 2


def test_answers_about_odd_names_given_at_different_imports_are_all_remembered(archive: Archive) -> None:
    library = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("Best of 2025.07-2025.12"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == []


def test_an_answer_about_an_odd_name_from_one_provider_is_not_taken_for_another(archive: Archive) -> None:
    library = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    elsewhere = _library(("Best of 2025.01-2025.06", [made_up_track("Anthem")]))
    elsewhere.provider = "another-provider"
    import_from_history(archive, library, DJ(), TODAY)
    asked_elsewhere = DJ()
    import_from_history(archive, elsewhere, asked_elsewhere, TODAY)
    again, again_elsewhere = DJ(), DJ()

    import_from_history(archive, library, again, TODAY)
    import_from_history(archive, elsewhere, again_elsewhere, TODAY)

    assert asked_elsewhere.odd_names == [OddName("Best of 2025.01-2025.06")]
    assert (again.odd_names, again_elsewhere.odd_names) == ([], [])


def test_an_odd_name_left_for_later_is_named_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 07.01.2025", [made_up_track("Anthem")]), ("DD Rock 14.01.2025", [made_up_track("Anthem")])
    )
    dj = DJ(resolves={"DD Rock 07.01.2025": None})

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    import_from_history(archive, library, again, TODAY)

    # The odd names after one left for later are still asked about.
    assert dj.odd_names == [OddName("DD Rock 07.01.2025"), OddName("DD Rock 14.01.2025")]
    assert summary.odd_names_for_later == ("DD Rock 07.01.2025",)
    assert again.odd_names == [OddName("DD Rock 07.01.2025")]


def test_an_odd_name_resolved_as_a_set_left_out_for_its_venue_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))
    resolved = SetName("DD Rock", date(2025, 1, 7), "Xmas")
    import_from_history(
        archive, library, DJ(rejects=frozenset({"DD Rock"}), resolves={"DD Rock 07.01.2025": resolved}), TODAY
    )
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == []
    assert [(found.venue, found.set_date, found.theme) for found in sets(archive, TODAY)] == [
        ("DD Rock", date(2025, 1, 7), "Xmas")
    ]


def test_a_playlist_renamed_since_its_odd_name_was_answered_is_asked_about_again(archive: Archive) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="DD Rock 7.1.2025")
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.odd_names == [OddName("DD Rock 7.1.2025")]


def test_a_corrected_name_waits_to_be_pushed_to_spotify_and_nothing_is_written_there(archive: Archive) -> None:
    library = _library(
        ("DD Rock 07.01.2025 Xmas", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    listed = list(library.listed)
    resolved = SetName("DD Rock", date(2025, 1, 7), "Xmas")

    summary = import_from_history(archive, library, DJ(resolves={"DD Rock 07.01.2025 Xmas": resolved}), TODAY)

    assert corrected_names(archive) == [CorrectedName("DD Rock 07.01.2025 Xmas", "DD Rock 2025.01.07 (Xmas)")]
    assert summary.corrected == (CorrectedName("DD Rock 07.01.2025 Xmas", "DD Rock 2025.01.07 (Xmas)"),)
    assert library.listed == listed


def test_corrected_names_are_listed_by_the_playlists_names(archive: Archive) -> None:
    library = _library(("Pepsi Blues 1.2.2025", [made_up_track("Anthem")]))
    resolves = {
        "Pepsi Blues 1.2.2025": SetName("Pepsi Blues", date(2025, 2, 1), None),
        "DD Rock 7.1.2025": SetName("DD Rock", date(2025, 1, 7), None),
    }
    import_from_history(archive, library, DJ(resolves=resolves), TODAY)
    library.add(set_playlist("DD Rock 7.1.2025"), [made_up_track("Anthem")])

    import_from_history(archive, library, DJ(resolves=resolves), TODAY)

    assert [found.name for found in corrected_names(archive)] == ["DD Rock 7.1.2025", "Pepsi Blues 1.2.2025"]


def test_a_new_theme_is_asked_about_once_and_a_confirmed_theme_is_not_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24 (Xmas)", [made_up_track("Anthem")]),
        ("DD Rock 2024.10.31 (Halloween)", [made_up_track("Anthem")]),
        ("DD Rock 2025.10.31 (Halloween)", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
    )
    dj = DJ()
    import_from_history(archive, library, dj, TODAY)
    library.add(set_playlist("DD Rock 2025.12.23 (Xmas)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.04.20 (Easter)"), [made_up_track("Anthem")])
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert dj.asked_themes == [ConfirmThemes(("Halloween", "Xmas"))]
    # Confirming a new theme doesn't make the DJ's earlier themes count as unconfirmed.
    assert again.asked_themes == [ConfirmThemes(("Easter",))]
    assert (summary.performed, summary.unconfirmed_theme) == (2, ())


def test_a_set_with_a_theme_the_dj_does_not_confirm_is_left_out_and_asked_about_again(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24 (Xmass)", [made_up_track("Anthem")]), ("DD Rock 2025.01.07", [made_up_track("Anthem")])
    )

    summary = import_from_history(archive, library, DJ(rejects=frozenset({"Xmass"})), TODAY)
    again = DJ(rejects=frozenset({"Xmass"}))
    import_from_history(archive, library, again, TODAY)

    assert [found.theme for found in sets(archive, TODAY)] == [None]
    assert summary.unconfirmed_theme == ("DD Rock 2024.12.24 (Xmass)",)
    assert again.asked_themes == [ConfirmThemes(("Xmass",))]


def _with_themes(archive: Archive, *themes: str) -> FakeMusicLibrary:
    """A library whose sets, once imported, have given the archive these confirmed themes."""
    library = FakeMusicLibrary()
    for day, theme in enumerate(themes, start=1):
        library.add(set_playlist(f"DD Rock 2023.12.{day:02} ({theme})"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    return library


def test_a_theme_spelling_the_dj_does_not_confirm_is_put_to_them_with_the_most_likely_theme_first(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Halloween", "Valentines", "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2024.10.31 (Haloween)"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"xmass", "Haloween"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_theme_spellings == [
        ThemeSpelling("Haloween", ("Halloween", "Valentines", "Xmas")),
        ThemeSpelling("xmass", ("Xmas", "Valentines", "Halloween")),
    ]


def test_a_theme_spelling_the_dj_says_is_a_theme_files_its_set_under_that_theme_and_is_remembered(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    listed = list(library.listed)
    dj = DJ(rejects=frozenset({"Xmass"}), spellings={"Xmass": "Xmas"})

    summary = import_from_history(archive, library, dj, TODAY)
    library.add(set_playlist("DD Rock 2025.12.24 (Xmass)"), [made_up_track("Anthem")])
    again = DJ()
    later = import_from_history(archive, library, again, TODAY)

    assert [found.theme for found in sets(archive, TODAY)] == ["Xmas"] * 3
    # Waiting to be renamed in the provider, and nothing is written there.
    assert summary.corrected == (CorrectedName("DD Rock 2024.12.24 (Xmass)", "DD Rock 2024.12.24 (Xmas)"),)
    assert library.listed[: len(listed)] == listed
    assert (again.asked_themes, again.asked_theme_spellings) == ([], [])
    assert later.corrected == (CorrectedName("DD Rock 2025.12.24 (Xmass)", "DD Rock 2025.12.24 (Xmas)"),)


def test_a_theme_spelling_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2024.12.25 (Chrismas)"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"Chrismas", "Xmass"}), spellings={"Xmass": "Xmas"})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.theme for question in dj.asked_theme_spellings] == ["Chrismas", "Xmass"]
    assert summary.unconfirmed_theme == ("DD Rock 2024.12.25 (Chrismas)",)
    assert summary.performed == 1


def test_a_theme_spelling_is_not_asked_about_when_there_is_no_confirmed_theme(archive: Archive) -> None:
    library = _library(("DD Rock 2024.12.24 (Xmass)", [made_up_track("Anthem")]))
    dj = DJ(rejects=frozenset({"Xmass"}))

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_theme_spellings == []


def test_a_theme_spelling_answered_with_a_theme_that_is_not_confirmed_is_refused_and_nothing_stored(
    archive: Archive,
) -> None:
    library = _with_themes(archive, "Xmas")
    library.add(set_playlist("DD Rock 2024.12.24 (Xmass)"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Anthem")])
    dj = DJ(rejects=frozenset({"Xmass"}), spellings={"Xmass": "Made Up Theme"})

    with pytest.raises(ValueError, match="Made Up Theme"):
        import_from_history(archive, library, dj, TODAY)

    assert (len(sets(archive, TODAY)), archive.venue_names()) == (1, {"DD Rock"})


def test_the_theme_of_a_set_left_out_as_a_duplicate_is_not_asked_about(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2024.12.24", [made_up_track("Anthem")]), ("DD Rock 2024.12.24 (Xmas)", [made_up_track("Anthem")])
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_themes == []


@pytest.mark.parametrize(
    "answer",
    [
        SetName("", date(2025, 1, 7), None),
        SetName(" DD Rock", date(2025, 1, 7), None),
        SetName("DD Rock", date(2025, 1, 7), "Xmas (late)"),
        SetName("DD Rock", date(2025, 1, 7), ""),
    ],
    ids=["no venue", "venue with a space at one end", "theme with brackets", "empty theme"],
)
def test_an_odd_name_resolved_as_a_set_no_set_playlist_could_be_named_for_is_refused_and_nothing_stored(
    archive: Archive, answer: SetName
) -> None:
    library = _library(("DD Rock 07.01.2025", [made_up_track("Anthem")]))

    with pytest.raises(ValueError, match=re.escape("DD Rock 07.01.2025")):
        import_from_history(archive, library, DJ(resolves={"DD Rock 07.01.2025": answer}), TODAY)

    again = DJ()
    import_from_history(archive, library, again, TODAY)
    assert again.odd_names == [OddName("DD Rock 07.01.2025")]


def test_an_archived_set_playlist_renamed_to_a_name_with_no_date_is_not_counted_as_undated(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="Old Set")

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.undated) == (1, 0)


def test_an_odd_name_resolved_as_a_set_in_an_early_year_keeps_a_four_digit_year(archive: Archive) -> None:
    library = _library(("DD Rock 7.1.999", [made_up_track("Anthem")]))
    resolved = SetName("DD Rock", date(999, 1, 7), None)

    import_from_history(archive, library, DJ(resolves={"DD Rock 7.1.999": resolved}), TODAY)

    assert corrected_names(archive) == [CorrectedName("DD Rock 7.1.999", "DD Rock 0999.01.07")]


def test_two_playlists_for_one_set_are_a_duplicate_set_question_and_neither_is_stored_until_it_is_answered(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    import_from_history(archive, library, again, TODAY)

    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2025, 1, 7),
            ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)"),
            ("playlist-DD Rock 2025.01.07", "playlist-DD Rock 2025.01.07 (Xmas)"),
        )
    ]
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 14)]
    # Named, so the DJ can see which playlists wait on the answer.
    assert summary.duplicates == ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)")
    assert again.duplicate_sets == dj.duplicate_sets


def test_the_playlist_the_dj_chooses_for_a_duplicate_set_is_stored_and_the_others_are_left_out(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 1})

    summary = import_from_history(archive, library, dj, TODAY)
    again = DJ()
    later = import_from_history(archive, library, again, TODAY)

    [found] = sets(archive, TODAY)
    assert (found.theme, [track.title for track in _recordings(found)]) == ("Xmas", ["Other"])
    assert (summary.performed, summary.duplicates, summary.not_chosen) == (1, (), ("DD Rock 2025.01.07",))
    # Once the set is archived, the other playlist names an archived set: it's reported, not asked about again.
    assert again.duplicate_sets == []
    assert later.set_already_archived == ("DD Rock 2025.01.07",)


def test_the_theme_of_a_playlist_not_chosen_for_a_duplicate_set_is_not_asked_about(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 0})

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_themes == []


def test_a_duplicate_set_after_one_left_for_later_is_still_resolved(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(chooses={("DD Rock", date(2025, 1, 14)): 0})

    summary = import_from_history(archive, library, dj, TODAY)

    assert [question.set_date for question in dj.duplicate_sets] == [date(2025, 1, 7), date(2025, 1, 14)]
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 14)]
    assert (summary.duplicates, summary.not_chosen) == (
        ("DD Rock 2025.01.07", "DD Rock 2025.01.07 (Xmas)"),
        ("DD Rock 2025.01.14 (Xmas)",),
    )


def test_the_others_for_a_duplicate_set_wait_with_it_when_the_chosen_playlist_is_not_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas Eve)", [made_up_track("Other")]),
        ("Pepsi Blues 2025.01.08", [UnavailableItem()]),
        ("Pepsi Blues 2025.01.08 (Xmas)", [made_up_track("Other")]),
    )
    dj = DJ(
        rejects=frozenset({"Xmas Eve"}),
        replaces=frozenset({"Pepsi Blues 2025.01.08"}),
        chooses={("DD Rock", date(2025, 1, 7)): 1, ("Pepsi Blues", date(2025, 1, 8)): 0},
    )

    summary = import_from_history(archive, library, dj, TODAY)

    assert sets(archive, TODAY) == []
    # Neither chosen playlist was imported, so the DJ is asked to choose again, not told to delete the others.
    assert summary.not_chosen == ()
    assert summary.duplicates == ("DD Rock 2025.01.07", "Pepsi Blues 2025.01.08 (Xmas)")


def test_two_playlists_with_one_name_for_a_duplicate_set_are_chosen_between_by_position(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(dataclasses.replace(set_playlist("DD Rock 2025.01.07"), id="the-copy"), [made_up_track("Other")])
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    dj = DJ(chooses={("DD Rock", date(2025, 1, 7)): 1})

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = sets(archive, TODAY)
    assert [track.title for track in _recordings(found)] == ["Other"]
    assert summary.not_chosen == ("DD Rock 2025.01.07",)
    # Told apart by their IDs, in the same order at every import.
    assert dj.duplicate_sets == [
        DuplicateSet(
            "DD Rock",
            date(2025, 1, 7),
            ("DD Rock 2025.01.07", "DD Rock 2025.01.07"),
            ("playlist-DD Rock 2025.01.07", "the-copy"),
        )
    ]


@pytest.mark.parametrize("answer", [-1, 2])
def test_choosing_a_position_with_no_playlist_in_the_duplicate_set_question_is_refused_and_nothing_stored(
    archive: Archive, answer: int
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.07 (Xmas)", [made_up_track("Other")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    with pytest.raises(ValueError, match=re.escape("DD Rock 2025.01.07, DD Rock 2025.01.07 (Xmas)")):
        import_from_history(archive, library, DJ(chooses={("DD Rock", date(2025, 1, 7)): answer}), TODAY)

    assert sets(archive, TODAY) == []


def test_a_playlist_listed_twice_is_imported_once_and_not_called_a_duplicate(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    # As when a playlist is added while the list is paged through, and so moves one along into the next page.
    listed = library.playlists()
    library.playlists = lambda: listed + listed

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.duplicates) == (1, ())


def test_tells_how_far_through_reading_set_playlists_it_is(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", []))
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert [(now.number, now.total, now.name) if isinstance(now, Reading) else now for now in reported] == [
        (1, 2, "DD Rock 2025.01.07"),
        (2, 2, "DD Rock 2025.01.14"),
    ]


def test_tells_nothing_of_reading_when_there_is_nothing_new(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, DJ(), TODAY, progress=reported.append)

    assert reported == []


def test_the_archive_is_backed_up_before_each_import(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Next Week")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [len(_set_dates(backup)) for backup in _backups(archive)] == [0, 1]


def _backups(archive: Archive) -> list[Path]:
    """The backups beside the archive, oldest first, in the folder named exactly `backups`."""
    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    return sorted(folder.iterdir())


def _set_dates(database: Path) -> list[str]:
    """The set dates a backup holds, read with plain SQLite: a backup is a database anyone can open."""
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return [row[0] for row in connection.execute("SELECT set_date FROM sets")]


def test_sets_are_listed_by_set_date_and_then_venue(archive: Archive) -> None:
    # The venue confirmed first, and its sets stored first, sorts last by name.
    library = _library(
        ("Pepsi Blues 2025.01.07", [made_up_track("Anthem")]), ("Pepsi Blues 2025.01.01", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])

    import_from_history(archive, library, DJ(), TODAY)

    assert [(found.set_date, found.venue) for found in sets(archive, TODAY)] == [
        (date(2025, 1, 1), "Pepsi Blues"),
        (date(2025, 1, 7), "DD Rock"),
        (date(2025, 1, 7), "Pepsi Blues"),
        (date(2025, 1, 14), "DD Rock"),
    ]


def test_a_recording_keeps_its_details(archive: Archive) -> None:
    anthem = dataclasses.replace(
        made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001", duration_ms=245000, release_date="2025-03"
    )
    library = _library(("DD Rock 2025.01.07", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    [recording] = _recordings(sets(archive, TODAY)[0])
    assert recording is not None
    assert (recording.title, recording.isrc, recording.duration_ms, recording.release_date) == (
        "Anthem",
        "GBAAA2500001",
        245000,
        "2025-03",
    )


@pytest.mark.parametrize(
    ("first", "then", "kept"),
    [
        ("2026-05-01", "1991", "1991"),
        ("1991", "2026-05-01", "1991"),
        ("1991-09", "1991-08-12", "1991-08-12"),
        (None, "1991", "1991"),
        ("1991", None, "1991"),
        ("1991-01-01", "1991", "1991-01-01"),
        ("2026", "0000", "2026"),
        ("0000", "2026", "2026"),
    ],
    ids=[
        "then on an earlier release",
        "then on a later one",
        "months apart",
        "no date at first",
        "no date later",
        "no earlier, only less exact",
        "then an impossible date",
        "an impossible date at first",
    ],
)
def test_a_recording_met_again_on_another_release_keeps_its_earliest_release_date(
    archive: Archive, first: str | None, then: str | None, kept: str
) -> None:
    anthem = dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(anthem, id="compilation", release_date=first)]),
        ("DD Rock 2025.01.14", [dataclasses.replace(anthem, id="album", release_date=then)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    released = [_recordings(found)[0].release_date for found in sets(archive, TODAY)]
    assert released == [kept, kept]


def test_two_recordings_found_to_be_one_keep_the_earliest_release_date(archive: Archive) -> None:
    without = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="album", release_date="1991")
    single = dataclasses.replace(without, id="single", isrc="GBAAA2500001", release_date="2026")
    library = _library(
        ("DD Rock 2025.01.07", [without]),
        ("DD Rock 2025.01.14", [single]),
        ("DD Rock 2025.01.21", [dataclasses.replace(without, isrc="GBAAA2500001", release_date=None)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    recordings = [_recordings(found)[0] for found in sets(archive, TODAY)]
    assert len({recording.id for recording in recordings}) == 1
    assert recordings[0].release_date == "1991"


def test_the_same_id_from_another_provider_is_another_recording_and_artist(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    import_from_history(archive, _library(("DD Rock 2025.01.07", [anthem])), DJ(), TODAY)
    elsewhere = _library(("DD Rock 2025.01.14", [anthem]))
    elsewhere.provider = "another-provider"

    import_from_history(archive, elsewhere, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_a_set_at_another_venue_on_the_same_set_date_is_a_different_set(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("Pepsi Blues 2025.01.07"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 1
    assert [found.venue for found in sets(archive, TODAY)] == ["DD Rock", "Pepsi Blues"]


def test_venues_confirmed_earlier_still_count_when_a_new_one_is_confirmed(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("Pepsi Blues 2025.01.08"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.already_archived, summary.unconfirmed_venue) == (2, 1, ())


@pytest.fixture
def far_from_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Local time 14 hours ahead of UTC."""
    if not hasattr(time, "tzset"):
        pytest.skip("only POSIX can change the local time zone while running")
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("far_from_utc")
def test_a_backup_is_named_for_when_it_was_made_in_utc(archive: Archive) -> None:
    before = datetime.now(UTC)

    import_from_history(archive, _library(), DJ(), TODAY)

    [backup] = _backups(archive)
    made = datetime.strptime(backup.name, "archive-%Y%m%dT%H%M%S%fZ.db").replace(tzinfo=UTC)
    assert before <= made <= datetime.now(UTC)


def test_a_set_playlist_renamed_after_its_import_is_left_as_it_was_and_new_sets_still_import(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    renamed = dataclasses.replace(library.listed[0], name="DD Rock 2025.01.08")
    library.listed[0] = renamed
    library.add(set_playlist("DD Rock 2025.02.01"), [made_up_track("Anthem")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 2, 1)]
    assert (summary.performed, summary.already_archived) == (1, 1)


def test_a_recording_first_seen_without_its_isrc_keeps_one_identity_once_the_isrc_appears(archive: Archive) -> None:
    without = made_up_track("Anthem", "Artist A")
    with_isrc = dataclasses.replace(without, isrc="GBAAA2500001")
    album = dataclasses.replace(with_isrc, id="album-anthem")
    library = _library(
        ("DD Rock 2025.01.07", [without]), ("DD Rock 2025.01.14", [with_isrc]), ("DD Rock 2025.01.21", [album])
    )

    import_from_history(archive, library, DJ(), TODAY)

    recordings = [_recordings(found)[0] for found in sets(archive, TODAY)]
    assert recordings[0] is not None
    assert len({recording.id for recording in recordings if recording}) == 1
    assert recordings[0].isrc == "GBAAA2500001"


def test_a_known_provider_id_keeps_its_recording_when_its_new_isrc_is_another_recordings(archive: Archive) -> None:
    ballad = dataclasses.replace(made_up_track("Ballad", "Artist B"), isrc="GBAAA2500002")
    anthem = dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [ballad]),
        ("DD Rock 2025.01.14", [anthem]),
        ("DD Rock 2025.01.21", [dataclasses.replace(anthem, isrc="GBAAA2500002")]),
        ("DD Rock 2025.01.28", [ballad]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    played = [_recordings(found)[0] for found in sets(archive, TODAY)]
    assert [(recording.title, recording.isrc) for recording in played if recording] == [
        ("Ballad", "GBAAA2500002"),
        ("Anthem", "GBAAA2500001"),
        ("Anthem", "GBAAA2500001"),
        ("Ballad", "GBAAA2500002"),
    ]
    # Nothing is reported: the set is stored as played, so there's nothing for the DJ to do.
    assert summary == ImportSummary(
        performed=4, planned=0, already_archived=0, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_a_known_provider_id_keeps_its_recording_when_its_new_isrc_is_no_recordings(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="single-anthem", isrc="GBAAA2500001")
    album = dataclasses.replace(single, id="album-anthem")
    library = _library(
        ("DD Rock 2025.01.07", [single]),
        ("DD Rock 2025.01.14", [album]),
        ("DD Rock 2025.01.21", [dataclasses.replace(single, isrc="GBAAA2500002")]),
        ("DD Rock 2025.01.28", [album]),
        ("DD Rock 2025.02.04", [dataclasses.replace(single, isrc=None)]),
        # The first ISRC is still the recording's, for an ID that hasn't been seen.
        ("DD Rock 2025.02.11", [dataclasses.replace(single, id="compilation-anthem")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    [anthem] = _song_recordings(archive)
    assert anthem.isrc == "GBAAA2500001"
    assert [_recordings(found) for found in sets(archive, TODAY)] == [[anthem]] * 6


@pytest.mark.parametrize("written", ["gbaaa2500001", " GBAAA2500001 "])
def test_an_isrc_matches_however_it_is_written(archive: Archive, written: str) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), id="single", isrc="GBAAA2500001")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Anthem"), id="album", isrc=written)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second


def test_an_empty_isrc_matches_nothing(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), isrc="")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Other Song"), isrc="")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.isrc is None


def test_a_set_playlist_that_cannot_be_read_is_left_out_and_named_and_the_rest_are_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]),
        ("DD Rock 2025.01.14", []),
        ("DD Rock 2025.01.21", [made_up_track("Anthem")]),
    )
    # The middle playlist can no longer be read, as when it's deleted between listing and reading.
    del library.playlist_items["playlist-DD Rock 2025.01.14"]

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7), date(2025, 1, 21)]
    assert summary.performed == 2
    [unreadable] = summary.unreadable
    assert unreadable.name == "DD Rock 2025.01.14"
    assert unreadable.reason


def test_a_set_playlist_that_could_not_be_read_is_imported_once_it_can_be(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    del library.playlist_items["playlist-DD Rock 2025.01.07"]
    import_from_history(archive, library, DJ(), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Anthem")]

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.performed, summary.unreadable) == (1, ())
    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_music_library_that_cannot_be_read_at_all_stops_the_import_and_keeps_the_sets_already_imported(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Anthem")]))
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem")])
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem")])
    # As when the connection drops: every playlist would fail, so trying the rest would only wait on each one.
    library.reading_error = SourceError("could not reach Spotify: connection refused")

    with pytest.raises(SourceError):
        import_from_history(archive, library, DJ(), TODAY)

    assert [found.set_date for found in sets(archive, TODAY)] == [date(2025, 1, 7)]


def test_a_music_library_that_cannot_list_its_playlists_stops_the_import(archive: Archive) -> None:
    with pytest.raises(SourceError):
        import_from_history(archive, FakeMusicLibrary(error=SourceError("Spotify returned 503")), DJ(), TODAY)


def test_a_new_playlist_naming_an_archived_set_is_left_out_as_a_duplicate(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    library.add(
        dataclasses.replace(set_playlist("DD Rock 2025.01.07"), id="another-playlist"), [made_up_track("Other Song")]
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = sets(archive, TODAY)
    assert [track.title for track in _recordings(found)] == ["Anthem"]
    assert (summary.already_archived, summary.duplicates, summary.set_already_archived) == (
        1,
        (),
        ("DD Rock 2025.01.07",),
    )


def test_a_backup_that_cannot_be_made_is_a_storage_error_and_nothing_is_imported(archive: Archive) -> None:
    (archive.path.parent / "backups").write_text("a file where the backups folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), DJ(), TODAY)

    assert sets(archive, TODAY) == []


def test_an_archive_that_stops_being_readable_is_a_storage_error(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        sets(archive, TODAY)


def test_a_set_playlist_renamed_to_a_new_venue_name_after_its_import_asks_nothing(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [made_up_track("Anthem")])
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], name="DD Rocks 2025.01.07")
    again = DJ()

    summary = import_from_history(archive, library, again, TODAY)

    assert again.asked == []
    assert summary == ImportSummary(
        performed=0, planned=0, already_archived=1, unconfirmed_venue=(), duplicates=(), changed_since_import=0
    )


def test_a_recording_seen_without_its_isrc_and_then_under_another_id_with_it_is_merged_into_one(
    archive: Archive,
) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [single, made_up_track("Other Song")]),
        ("DD Rock 2025.01.14", [album]),
        ("DD Rock 2025.01.21", [dataclasses.replace(single, isrc="GBAAA2500001")]),
        ("DD Rock 2025.01.28", [single]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    archived = sets(archive, TODAY)
    anthems = [_recordings(found)[0] for found in archived]
    assert len({anthem.id for anthem in anthems if anthem}) == 1
    assert {anthem.isrc for anthem in anthems if anthem} == {"GBAAA2500001"}
    assert [track.title for track in _recordings(archived[0])] == ["Anthem", "Other Song"]


def test_the_summary_counts_archived_set_playlists_that_have_changed_since_their_import(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem")]), ("DD Rock 2025.01.14", [made_up_track("Anthem")])
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.listed[0] = dataclasses.replace(library.listed[0], change_marker="changed on the night")

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert (summary.already_archived, summary.changed_since_import) == (2, 1)


def test_a_backup_that_fails_part_way_leaves_nothing_in_the_backups_folder(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        import_from_history(archive, _library(), DJ(), TODAY)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []


def test_a_backup_that_cannot_read_the_archive_reports_sqlites_reason(archive: Archive) -> None:
    archive.close()
    # Something that can't be opened as a database at all, so the backup fails before it writes anything.
    archive.path.unlink()
    archive.path.mkdir()

    with pytest.raises(StorageError) as raised:
        import_from_history(archive, _library(), DJ(), TODAY)

    # SQLite's own error, not one from cleaning up a partial copy that was never made.
    assert isinstance(raised.value.__cause__, sqlite3.Error)

    [folder] = [found for found in archive.path.parent.iterdir() if found.name == "backups"]
    assert list(folder.iterdir()) == []


# Songs


def _song_recordings(archive: Archive) -> list[Recording]:
    """Every recording the archive's sets hold, once each, by where it first comes."""
    found = [track for each in sets(archive, TODAY) for track in each.tracks if isinstance(track, Recording)]
    return list(dict.fromkeys(found))


def test_a_recording_with_no_similar_recording_is_its_own_song(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist A")])
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    anthem, ballad = _song_recordings(archive)
    assert anthem.song != ballad.song
    assert summary.grouped == ()


def test_recordings_differing_only_in_a_version_suffix_are_grouped_into_one_song_and_listed(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Radio Edit", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Extended Mix)", "Artist A")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    original, radio_edit, extended_mix = _song_recordings(archive)
    assert original.song == radio_edit.song == extended_mix.song
    assert summary.grouped == (Grouped(radio_edit, original), Grouped(extended_mix, original))


def test_two_recordings_of_one_song_in_a_performed_set_are_a_song_twice(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Anthem - Radio Edit", "Artist A")])
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    assert [(question.title, question.positions) for question in dj.asked_songs_twice] == [("Anthem", (1, 2))]
    assert summary.lead_artists_twice == ()


def _anthem_and_its_demo() -> FakeMusicLibrary:
    return _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
    )


def test_a_near_miss_is_put_to_the_dj_and_one_they_say_is_one_song_is_grouped(archive: Archive) -> None:
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})

    summary = import_from_history(archive, _anthem_and_its_demo(), dj, TODAY)

    original, demo = _song_recordings(archive)
    assert [[(pair.first.id, pair.second.id) for pair in question.pairs] for question in dj.asked_near_misses] == [
        [(original.id, demo.id)]
    ]
    assert original.song == demo.song
    assert (summary.grouped, summary.near_misses_for_later) == ((), 0)


def test_a_near_miss_the_dj_says_is_two_songs_stays_apart_and_is_not_asked_again(archive: Archive) -> None:
    import_from_history(
        archive, _anthem_and_its_demo(), DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): False}), TODAY
    )
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    original, demo = _song_recordings(archive)
    assert original.song != demo.song
    assert again.asked_near_misses == []


def test_a_near_miss_grouped_by_the_dj_is_not_asked_again(archive: Archive) -> None:
    import_from_history(
        archive, _anthem_and_its_demo(), DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True}), TODAY
    )
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    assert again.asked_near_misses == []


def test_a_near_miss_left_for_later_is_counted_and_asked_again_at_the_next_import(archive: Archive) -> None:
    summary = import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    again = DJ()
    import_from_history(archive, _anthem_and_its_demo(), again, TODAY)

    original, demo = _song_recordings(archive)
    assert original.song != demo.song
    assert summary.near_misses_for_later == 1
    assert again.asked_pairs() == [frozenset({"Anthem", "Anthem - Demo"})]


def test_near_misses_are_put_to_the_dj_in_batches_of_ten_and_each_only_once(archive: Archive) -> None:
    # Twelve titles, each a near-miss with every other: 66 near-misses.
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): False for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert [len(question.pairs) for question in dj.asked_near_misses] == [10, 10, 10, 10, 10, 10, 6]
    assert set(dj.asked_pairs()) == {frozenset(pair) for pair in itertools.combinations(titles, 2)}


def test_two_songs_the_dj_keeps_apart_are_not_grouped_by_way_of_a_third(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem 1", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem 2", "Artist A")]),
    )
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem 1"}): True,
            frozenset({"Anthem 1", "Anthem 2"}): True,
            frozenset({"Anthem", "Anthem 2"}): False,
        }
    )

    import_from_history(archive, library, dj, TODAY)

    anthem, first, second = _song_recordings(archive)
    assert anthem.song == first.song != second.song
    assert len(dj.asked_near_misses) == 1


class _MiscountingDJ(DJ):
    def resolve_near_misses(self, question: NearMisses) -> tuple[bool | None, ...]:
        return (True,) * (len(question.pairs) + 1)


def test_answers_that_are_not_one_for_each_near_miss_are_refused_and_none_stored(archive: Archive) -> None:
    with pytest.raises(ValueError, match="near-miss"):
        import_from_history(archive, _anthem_and_its_demo(), _MiscountingDJ(), TODAY)

    original, demo = _song_recordings(archive)
    assert original.song != demo.song


def _anthem_and_its_radio_edit() -> FakeMusicLibrary:
    return _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Radio Edit", "Artist A")]),
    )


def test_a_grouping_undone_makes_the_recording_its_own_song_and_it_is_not_grouped_again(archive: Archive) -> None:
    library = _anthem_and_its_radio_edit()
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped

    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    again = DJ()
    summary = import_from_history(archive, library, again, TODAY)

    original, radio_edit = _song_recordings(archive)
    assert original.song != radio_edit.song
    assert summary.grouped == ()
    assert again.asked_near_misses == []


def test_a_recording_grouped_after_one_was_taken_out_of_its_song_joins_the_song_it_was_taken_out_of(
    archive: Archive,
) -> None:
    library = _anthem_and_its_radio_edit()
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem (Extended Mix)", "Artist A")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    original, radio_edit, extended_mix = _song_recordings(archive)
    assert extended_mix.song == original.song != radio_edit.song
    assert summary.grouped == (Grouped(extended_mix, original),)


def test_undoing_a_recording_that_is_its_own_song_changes_nothing(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    before = sets(archive, TODAY)

    undone = ungroup(archive, _song_recordings(archive)[0].id)

    assert not undone.was_grouped
    assert sets(archive, TODAY) == before


def test_a_recordings_song_is_shown_with_the_other_recordings_of_it(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_radio_edit(), DJ(), TODAY)
    original, radio_edit = _song_recordings(archive)

    assert recordings_of_its_song(archive, radio_edit.id) == (radio_edit, [original])
    assert sets(archive, TODAY)[1].tracks[0] == radio_edit


def test_a_recording_that_is_its_own_song_is_shown_with_no_others(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    demo = _song_recordings(archive)[1]

    assert recordings_of_its_song(archive, demo.id) == (demo, [])


def test_the_song_of_a_recording_the_archive_does_not_hold_is_refused(archive: Archive) -> None:
    with pytest.raises(RecordingNotFound, match="7"):
        recordings_of_its_song(archive, 7)


def test_undoing_a_grouping_of_a_recording_the_archive_does_not_hold_is_refused(archive: Archive) -> None:
    with pytest.raises(RecordingNotFound, match="7"):
        ungroup(archive, 7)


def _anthem_and_a_local_file() -> FakeMusicLibrary:
    local = dataclasses.replace(made_up_track("anthem (my edit)"), id=None, artists=(Artist(None, None),), local=True)
    return _library(("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]), ("DD Rock 2025.01.14", [local]))


def test_a_local_file_is_its_own_song_until_the_dj_links_it_to_one(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    anthem, local = _song_recordings(archive)
    assert local.local
    assert local.song != anthem.song

    link_local_file(archive, local.id, anthem.song)

    assert [recording.song for recording in _song_recordings(archive)] == [anthem.song, anthem.song]


def test_a_local_file_can_be_linked_to_another_song_after_one(archive: Archive) -> None:
    library = _anthem_and_a_local_file()
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Ballad", "Artist B")])
    import_from_history(archive, library, DJ(), TODAY)
    anthem, local, ballad = _song_recordings(archive)

    link_local_file(archive, local.id, anthem.song)
    link_local_file(archive, local.id, ballad.song)

    assert [recording.song for recording in _song_recordings(archive)] == [anthem.song, ballad.song, ballad.song]


def _anthem_its_demo_and_a_local_file(archive: Archive) -> tuple[Recording, Recording, Recording]:
    library = _anthem_and_a_local_file()
    library.add(set_playlist("DD Rock 2025.01.21"), [made_up_track("Anthem - Demo", "Artist A")])
    import_from_history(archive, library, DJ(), TODAY)
    anthem, local, demo = _song_recordings(archive)
    return anthem, local, demo


@pytest.mark.parametrize("song", ["Anthem", "Anthem - Demo"], ids=["archived before the file", "archived after it"])
def test_linking_a_local_file_to_a_song_it_was_kept_apart_from_replaces_that_answer(
    archive: Archive, song: str
) -> None:
    anthem, local, demo = _anthem_its_demo_and_a_local_file(archive)
    linked, other = (anthem, demo) if song == "Anthem" else (demo, anthem)
    link_local_file(archive, local.id, linked.song)
    ungroup(archive, local.id)

    link_local_file(archive, local.id, linked.song)

    assert _songs(archive) == {frozenset({linked.title, "anthem (my edit)"}), frozenset({other.title})}
    # Nothing keeps the file apart from that song now, so in the other's song it doesn't keep that apart either.
    link_local_file(archive, local.id, other.song)
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert _songs(archive) == {frozenset({"Anthem", "Anthem - Demo", "anthem (my edit)"})}


def test_linking_a_local_file_to_a_song_leaves_what_the_songs_other_recordings_are_kept_apart_from(
    archive: Archive,
) -> None:
    anthem, local, _ = _anthem_its_demo_and_a_local_file(archive)
    pair = frozenset({"Anthem", "Anthem - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={pair: False}), TODAY)

    link_local_file(archive, local.id, anthem.song)

    dj = DJ()
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert dj.asked_near_misses == []


@pytest.mark.parametrize("links", [1, 2], ids=["linked once", "linked to the same song twice"])
def test_linking_a_local_file_to_a_song_leaves_it_kept_apart_from_others(archive: Archive, links: int) -> None:
    anthem, local, demo = _anthem_its_demo_and_a_local_file(archive)
    link_local_file(archive, local.id, demo.song)
    ungroup(archive, local.id)

    for _ in range(links):
        link_local_file(archive, local.id, anthem.song)

    # The file's answer keeps the anthem, now its song, apart from the demo, so there's nothing to ask.
    dj = DJ()
    import_from_history(archive, FakeMusicLibrary(), dj, TODAY)
    assert dj.asked_near_misses == []


def test_only_a_local_file_can_be_linked_to_a_song(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)
    anthem, demo = _song_recordings(archive)

    with pytest.raises(ValueError, match="local file"):
        link_local_file(archive, demo.id, anthem.song)

    assert _song_recordings(archive)[1].song == demo.song


def test_a_local_file_cannot_be_linked_to_a_song_the_archive_does_not_hold(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_a_local_file(), DJ(), TODAY)
    _, local = _song_recordings(archive)

    with pytest.raises(SongNotFound, match="99"):
        link_local_file(archive, local.id, 99)
    with pytest.raises(RecordingNotFound, match="98"):
        link_local_file(archive, 98, local.song)


def test_recordings_archived_before_songs_are_grouped_automatically_at_the_next_import(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with open_archive(database) as archive:
        summary = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)
        anthem, radio_edit, local = _song_recordings(archive)

    assert anthem.song == radio_edit.song != local.song
    assert summary.grouped == (Grouped(radio_edit, anthem),)


def test_a_recording_archived_before_songs_and_ungrouped_is_not_grouped_again(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with open_archive(database) as archive:
        [grouped] = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY).grouped
        ungroup(archive, grouped.recording.id)
        summary = import_from_history(archive, FakeMusicLibrary(), DJ(), TODAY)

    assert summary.grouped == ()


def test_two_artists_with_one_name_and_different_provider_ids_stay_separate_artists_and_songs(archive: Archive) -> None:
    namesake = dataclasses.replace(
        made_up_track("Anthem", "Artist A"), id="recording-namesakes-anthem", artists=(Artist("Artist A", "namesake"),)
    )
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]), ("DD Rock 2025.01.14", [namesake])
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    first, second = _song_recordings(archive)
    assert first.artists[0].name == second.artists[0].name
    assert first.artists[0] != second.artists[0]
    assert first.song != second.song
    assert (summary.grouped, dj.asked_near_misses) == ((), [])


def test_a_recording_kept_apart_from_one_it_turns_out_to_be_is_merged_into_it(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [album]))
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.with_recording.id)
    library.add(set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    import_from_history(archive, library, DJ(), TODAY)

    [anthem] = _song_recordings(archive)
    assert anthem.isrc == "GBAAA2500001"


def test_a_recording_merged_into_another_keeps_what_it_was_kept_apart_from(archive: Archive) -> None:
    radio_edit = made_up_track("Anthem - Radio Edit", "Artist A")
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [radio_edit, made_up_track("Ballad", "Artist B")]),
        ("DD Rock 2025.01.14", [single, made_up_track("Ballad - Radio Edit", "Artist B")]),
        ("DD Rock 2025.01.21", [album]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    kept_apart, ballad_edit = (_song_recordings(archive)[at] for at in (0, 3))
    # The radio edit is kept apart from the single and the album, and the ballad's radio edit from the ballad.
    ungroup(archive, kept_apart.id)
    ungroup(archive, ballad_edit.id)
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    summary = import_from_history(archive, library, DJ(), TODAY)

    radio, ballad, anthem, edit = _song_recordings(archive)
    assert (radio.title, anthem.isrc, edit.title) == ("Anthem - Radio Edit", "GBAAA2500001", "Ballad - Radio Edit")
    assert len({radio.song, ballad.song, anthem.song, edit.song}) == 4
    assert summary.grouped == ()


def _import_next(archive: Archive, library: FakeMusicLibrary, *tracks: Item) -> ImportSummary:
    """Import a new set holding the tracks, dated after the library's others."""
    library.add(set_playlist(f"DD Rock 2025.03.{len(library.listed) + 1:02}"), list(tracks))
    return import_from_history(archive, library, DJ(), TODAY)


_RADIO_EDIT = made_up_track("Anthem - Radio Edit", "Artist A")
_SINGLE = made_up_track("Anthem", "Artist A")
# The album's recording, which the single turns out to be once it's given the ISRC.
_ALBUM = dataclasses.replace(_SINGLE, id="album-anthem", title="Anthem (Album Version)", isrc="GBAAA2500001")
_SINGLE_WITH_ITS_ISRC = dataclasses.replace(_SINGLE, isrc="GBAAA2500001")


def _songs(archive: Archive) -> set[frozenset[str]]:
    """The titles of each song's recordings."""
    by_song: dict[int, set[str]] = {}
    for recording in _song_recordings(archive):
        by_song.setdefault(recording.song, set()).add(recording.title)
    return {frozenset(titles) for titles in by_song.values()}


def _single_kept_apart_from_the_radio_edit_and_its_song(archive: Archive) -> FakeMusicLibrary:
    """The single is kept apart from the radio edit, which the album's recording has been grouped with since."""
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    _import_next(archive, library, _ALBUM)
    assert _songs(archive) == {frozenset({"Anthem - Radio Edit", "Anthem (Album Version)"}), frozenset({"Anthem"})}
    return library


def test_a_recording_merged_into_one_grouped_with_what_it_was_kept_apart_from_takes_it_out_of_that_song(
    archive: Archive,
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)

    _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}


def _anthem_and_anthem_a(archive: Archive, *apart: tuple[str, str]) -> FakeMusicLibrary:
    """Anthem and Anthem C are one song, and Anthem A and Anthem B another. The DJ has kept the given titles apart.

    Anthem has no ISRC yet, and turns out to be Anthem A's recording once it's given the ISRC.
    """
    library = FakeMusicLibrary()
    titles = ["Anthem", "Anthem A", "Anthem B", "Anthem C"]
    for number, title in enumerate(titles, 1):
        isrc = "GBAAA2500001" if title == "Anthem A" else None
        library.add(
            set_playlist(f"DD Rock 2025.01.{number:02}"),
            [dataclasses.replace(made_up_track(title, "Artist A"), isrc=isrc)],
        )
    one_song = [("Anthem", "Anthem C"), ("Anthem A", "Anthem B")]
    answers = {frozenset(pair): True for pair in one_song} | {frozenset(pair): False for pair in apart}
    import_from_history(archive, library, DJ(near_misses=answers), TODAY)
    assert _songs(archive) == {frozenset(pair) for pair in one_song}
    return library


@pytest.mark.parametrize(
    ("apart", "songs", "taken_out_of"),
    [
        pytest.param([], [("Anthem A", "Anthem B", "Anthem C")], [], id="nothing kept apart"),
        pytest.param(
            [("Anthem", "Anthem B")],
            [("Anthem B",), ("Anthem A", "Anthem C")],
            ["Anthem B"],
            id="kept apart in its song",
        ),
        pytest.param(
            [("Anthem A", "Anthem C")],
            [("Anthem A", "Anthem B"), ("Anthem C",)],
            ["Anthem C"],
            id="kept apart in the other's song",
        ),
        pytest.param(
            [("Anthem B", "Anthem C")],
            [("Anthem A", "Anthem B"), ("Anthem C",)],
            ["Anthem C"],
            id="the others kept apart",
        ),
        pytest.param(
            [("Anthem", "Anthem B"), ("Anthem A", "Anthem C")],
            [("Anthem A",), ("Anthem B",), ("Anthem C",)],
            ["Anthem B", "Anthem C"],
            id="kept apart in both songs",
        ),
    ],
)
def test_a_merged_recording_goes_in_the_first_song_holding_nothing_it_is_kept_apart_from(
    archive: Archive, apart: list[tuple[str, str]], songs: list[tuple[str, ...]], taken_out_of: list[str]
) -> None:
    library = _anthem_and_anthem_a(archive, *apart)

    summary = _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset(titles) for titles in songs}
    # Each song it was in and isn't now is reported, by a recording left there.
    by_title = {recording.title: recording for recording in _song_recordings(archive)}
    assert summary.separated == tuple(Separated(by_title["Anthem A"], by_title[title]) for title in taken_out_of)


def test_a_recording_kept_apart_from_one_it_turns_out_to_be_stays_apart_from_the_rest_of_that_song(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, _ALBUM)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)

    _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}


def test_a_recording_taken_out_of_a_song_is_reported_with_the_one_there_it_was_kept_apart_from(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, made_up_track("Anthem - Demo", "Artist A"))
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    _import_next(archive, library, _ALBUM)
    # Now the demo, archived first, is in the radio edit's song, but the DJ was never asked about it and the single.
    demo_and_edit = frozenset({"Anthem - Demo", "Anthem - Radio Edit"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={demo_and_edit: True}), TODAY)

    summary = _import_next(archive, library, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {demo_and_edit, frozenset({"Anthem (Album Version)"})}
    assert [found.from_recording.title for found in summary.separated] == ["Anthem - Radio Edit"]


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_a_grouping_a_later_merge_undoes_in_the_same_import_is_not_listed_to_undo(
    archive: Archive, one_set: bool
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Ballad", "Artist B"))
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    # The album's recording is grouped with the radio edit, until the single turns out to be it.
    album: list[Item] = [_ALBUM, made_up_track("Ballad - Radio Edit", "Artist B")]
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [*album, _SINGLE_WITH_ITS_ISRC])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), album)
        library.add(set_playlist("DD Rock 2025.04.02"), [_SINGLE_WITH_ITS_ISRC])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem (Album Version)", "Anthem - Radio Edit")
    ]
    assert [found.recording.title for found in summary.grouped] == ["Ballad - Radio Edit"]


def test_a_grouping_is_still_listed_to_undo_when_the_recording_it_was_grouped_with_is_taken_out_of_the_song(
    archive: Archive,
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _ALBUM)
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Anthem - Remastered", "Artist A"))
    [grouped] = _import_next(archive, library, _SINGLE).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.04.01"), [made_up_track("Anthem (Extended Mix)", "Artist A")])
    library.add(set_playlist("DD Rock 2025.04.02"), [_SINGLE_WITH_ITS_ISRC])

    summary = import_from_history(archive, library, DJ(), TODAY)

    still_one_song = frozenset({"Anthem - Radio Edit", "Anthem - Remastered", "Anthem (Extended Mix)"})
    assert _songs(archive) == {still_one_song, frozenset({"Anthem (Album Version)"})}
    # It was grouped with the album's recording, and is listed with one that's still in its song.
    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Anthem (Extended Mix)", "Anthem - Radio Edit")
    ]


def test_only_the_groupings_a_merge_undid_are_left_out_of_those_listed(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, made_up_track("Ballad - Demo", "Artist B"))
    [grouped] = _import_next(archive, library, _SINGLE, made_up_track("Ballad", "Artist B")).grouped
    ungroup(archive, grouped.recording.id)
    ballads = frozenset({"Ballad", "Ballad - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={ballads: True}), TODAY)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")

    # The album's recording and the extended mix are grouped with the radio edit, until all but that are one recording.
    summary = _import_next(
        archive,
        library,
        _ALBUM,
        extended_mix,
        made_up_track("Ballad - Radio Edit", "Artist B"),
        made_up_track("Ballad (Extended Mix)", "Artist B"),
        _SINGLE_WITH_ITS_ISRC,
        dataclasses.replace(extended_mix, isrc="GBAAA2500001"),
    )

    assert {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})} < _songs(archive)
    # Each is still listed with the recording it was grouped with, though the demo is the first of the song.
    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Ballad - Radio Edit", "Ballad"),
        ("Ballad (Extended Mix)", "Ballad"),
    ]


def test_recordings_taken_apart_whose_songs_then_turn_out_to_be_one_are_not_reported(archive: Archive) -> None:
    library = _anthem_and_anthem_a(archive, ("Anthem B", "Anthem C"))
    # Anthem A leaves Anthem C behind, as Anthem B is kept apart from it, until those two are one recording.
    library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC])
    library.add(
        set_playlist("DD Rock 2025.04.02"),
        [
            dataclasses.replace(made_up_track(title, "Artist A"), isrc="GBAAA2500002")
            for title in ("Anthem C", "Anthem B")
        ],
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem A", "Anthem C"})}
    assert summary.separated == ()


def test_recordings_taken_apart_that_the_dj_then_says_are_one_song_are_not_reported(archive: Archive) -> None:
    isrcs = {"Anthem A": "GBAAA2500001", "Anthem D": "GBAAA2500002"}

    def recording(title: str, isrc: str | None = None) -> Item:
        return dataclasses.replace(made_up_track(title, "Artist A"), isrc=isrc or isrcs.get(title))

    library = FakeMusicLibrary()
    for title in ("Anthem", "Anthem A", "Anthem B", "Anthem C", "Anthem D", "Anthem E"):
        library.add(set_playlist(f"DD Rock 2025.01.{len(library.listed) + 1:02}"), [recording(title)])
    one_song = [("Anthem", "Anthem C"), ("Anthem A", "Anthem B"), ("Anthem D", "Anthem E")]
    apart = [("Anthem B", "Anthem C"), ("Anthem A", "Anthem E")]
    answers = {frozenset(pair): True for pair in one_song} | {frozenset(pair): False for pair in apart}
    import_from_history(archive, library, DJ(near_misses=answers), TODAY)
    assert _songs(archive) == {frozenset(pair) for pair in one_song}
    # Anthem is Anthem A, which stays with Anthem B, so apart from Anthem C. Then Anthem B is Anthem D, so nothing keeps
    # those two apart any more, and the DJ is asked about them.
    library.add(set_playlist("DD Rock 2025.04.01"), [recording("Anthem", isrcs["Anthem A"])])
    library.add(set_playlist("DD Rock 2025.04.02"), [recording("Anthem B", isrcs["Anthem D"])])

    dj = DJ(near_misses={frozenset({"Anthem A", "Anthem C"}): True})
    summary = import_from_history(archive, library, dj, TODAY)

    assert _songs(archive) == {frozenset({"Anthem A", "Anthem C"}), frozenset({"Anthem D", "Anthem E"})}
    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem D", "Anthem A")
    ]


def test_a_recording_taken_out_of_a_song_is_still_reported_when_the_one_left_there_turns_out_to_be_a_third(
    archive: Archive,
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    other_edit = dataclasses.replace(_RADIO_EDIT, id="other-edit", title="Anthem (Radio Edit)", isrc="GBAAA2500002")
    _import_next(archive, library, other_edit)

    summary = _import_next(
        archive, library, _SINGLE_WITH_ITS_ISRC, dataclasses.replace(_RADIO_EDIT, isrc="GBAAA2500002")
    )

    assert _songs(archive) == {frozenset({"Anthem (Radio Edit)"}), frozenset({"Anthem (Album Version)"})}
    by_title = {recording.title: recording for recording in _song_recordings(archive)}
    assert summary.separated == (Separated(by_title["Anthem (Album Version)"], by_title["Anthem (Radio Edit)"]),)


def test_a_recording_taken_into_a_song_the_dj_made_is_not_listed_as_grouped_automatically(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT)
    [grouped] = _import_next(archive, library, _SINGLE, made_up_track("Anthem - Demo", "Artist A")).grouped
    ungroup(archive, grouped.recording.id)
    single_and_demo = frozenset({"Anthem", "Anthem - Demo"})
    import_from_history(archive, FakeMusicLibrary(), DJ(near_misses={single_and_demo: True}), TODAY)

    summary = _import_next(archive, library, _ALBUM, _SINGLE_WITH_ITS_ISRC)

    assert _songs(archive) == {
        frozenset({"Anthem - Radio Edit"}),
        frozenset({"Anthem (Album Version)", "Anthem - Demo"}),
    }
    assert summary.grouped == ()


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_a_grouping_of_a_recording_that_turns_out_to_be_another_is_not_listed_even_when_its_number_is_reused(
    archive: Archive, one_set: bool
) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _RADIO_EDIT, _ALBUM)
    # The single is the last recording added, so the ballad takes its number once it's gone.
    then: list[Item] = [_SINGLE_WITH_ITS_ISRC, made_up_track("Ballad", "Artist B")]
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE, *then])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE])
        library.add(set_playlist("DD Rock 2025.04.02"), then)

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit", "Anthem (Album Version)"}), frozenset({"Ballad"})}
    assert summary.grouped == ()


def test_a_grouping_with_a_recording_that_turns_out_to_be_another_is_listed_with_that_one(archive: Archive) -> None:
    library = FakeMusicLibrary()
    _import_next(archive, library, _SINGLE)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")

    # The extended mix is grouped with the single, and then the album's recording, which the single turns out to be.
    summary = _import_next(archive, library, extended_mix, _ALBUM, _SINGLE_WITH_ITS_ISRC)

    assert [(found.recording.title, found.with_recording.title) for found in summary.grouped] == [
        ("Anthem (Extended Mix)", "Anthem (Album Version)"),
        ("Anthem (Album Version)", "Anthem (Extended Mix)"),
    ]


def test_a_recording_two_others_turn_out_to_be_is_reported_once_as_taken_out_of_a_song(archive: Archive) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    extended_mix = made_up_track("Anthem (Extended Mix)", "Artist A")
    _import_next(archive, library, extended_mix)

    summary = _import_next(
        archive, library, _SINGLE_WITH_ITS_ISRC, dataclasses.replace(extended_mix, isrc="GBAAA2500001")
    )

    assert _songs(archive) == {frozenset({"Anthem - Radio Edit"}), frozenset({"Anthem (Album Version)"})}
    assert [(found.recording.title, found.from_recording.title) for found in summary.separated] == [
        ("Anthem (Album Version)", "Anthem - Radio Edit")
    ]


@pytest.mark.parametrize("one_set", [True, False], ids=["in one set", "in two sets"])
def test_recordings_taken_apart_that_then_turn_out_to_be_the_same_are_not_reported(
    archive: Archive, one_set: bool
) -> None:
    library = _single_kept_apart_from_the_radio_edit_and_its_song(archive)
    radio_edit = dataclasses.replace(_RADIO_EDIT, isrc="GBAAA2500001")
    if one_set:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC, radio_edit])
    else:
        library.add(set_playlist("DD Rock 2025.04.01"), [_SINGLE_WITH_ITS_ISRC])
        library.add(set_playlist("DD Rock 2025.04.02"), [radio_edit])

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert _songs(archive) == {frozenset({"Anthem (Album Version)"})}
    assert summary.separated == ()


def test_a_near_miss_answered_for_a_recording_merged_into_another_is_not_asked_again(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")])
    )
    import_from_history(archive, library, DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): False}), TODAY)
    # The album's recording is first seen on its own, with its ISRC, and the single's then turns out to be it.
    library.add(
        set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")]
    )
    import_from_history(archive, library, DJ(), TODAY)
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])
    again = DJ()

    import_from_history(archive, library, again, TODAY)

    assert again.asked_near_misses == []


def test_tells_before_each_batch_of_near_misses_after_reading_every_set_playlist(archive: Archive) -> None:
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    reported: list[Reading | AskingNearMisses] = []
    dj = DJ()

    import_from_history(archive, library, dj, TODAY, progress=reported.append)

    asking = [now for now in reported if isinstance(now, AskingNearMisses)]
    assert reported[-len(asking) :] == asking
    assert len(asking) == len(dj.asked_near_misses) > 1
    assert {now.so_far.performed for now in asking} == {12}


def _local_file(title: str) -> Track:
    return dataclasses.replace(made_up_track(title), id=None, artists=(Artist(None, None),), local=True)


def test_the_song_a_local_file_was_linked_away_from_is_gone(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), _local_file("anthem (my edit)")]),
        ("DD Rock 2025.01.14", [_local_file("ballad (my edit)")]),
    )
    import_from_history(archive, library, DJ(), TODAY)
    anthem, linked, other = _song_recordings(archive)

    link_local_file(archive, linked.id, anthem.song)

    with pytest.raises(SongNotFound):
        link_local_file(archive, other.id, linked.song)


def test_the_song_of_a_recording_merged_into_another_is_gone(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    album = dataclasses.replace(single, id="album-anthem", isrc="GBAAA2500001")
    library = _library(
        ("DD Rock 2025.01.07", [single, _local_file("anthem (my edit)")]), ("DD Rock 2025.01.14", [album])
    )
    import_from_history(archive, library, DJ(), TODAY)
    merged, local, _ = _song_recordings(archive)
    ungroup(archive, merged.id)
    [merged_song] = {recording.song for recording in _song_recordings(archive) if recording.id == merged.id}
    library.add(set_playlist("DD Rock 2025.01.21"), [dataclasses.replace(single, isrc="GBAAA2500001")])

    import_from_history(archive, library, DJ(), TODAY)

    with pytest.raises(SongNotFound):
        link_local_file(archive, local.id, merged_song)


def test_near_misses_are_asked_about_by_the_first_recordings_identity_and_then_the_seconds(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Ballad", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Ballad - Demo", "Artist A")]),
        ("DD Rock 2025.01.28", [made_up_track("Anthem - Demo", "Artist A")]),
    )
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [frozenset({"Anthem", "Anthem - Demo"}), frozenset({"Ballad", "Ballad - Demo"})]


def test_a_near_miss_the_dj_grouped_stays_grouped_when_its_recording_turns_out_to_be_another(archive: Archive) -> None:
    single = made_up_track("Anthem", "Artist A")
    library = _library(
        ("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")])
    )
    import_from_history(archive, library, DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True}), TODAY)
    # The album's recording is first seen with its ISRC under another title, and the single's then turns out to be it.
    album = dataclasses.replace(single, id="album-anthem", title="Anthem (Album)", isrc="GBAAA2500001")
    library.add(set_playlist("DD Rock 2025.01.21"), [album])
    library.add(set_playlist("DD Rock 2025.01.28"), [dataclasses.replace(single, isrc="GBAAA2500001")])
    again = DJ(near_misses={frozenset({"Anthem (Album)", "Anthem"}): None})

    import_from_history(archive, library, again, TODAY)

    anthem, demo = _song_recordings(archive)
    assert (anthem.title, demo.title) == ("Anthem (Album)", "Anthem - Demo")
    assert anthem.song == demo.song
    assert frozenset({"Anthem - Demo", "Anthem (Album)"}) not in again.asked_pairs()


def test_near_misses_settled_by_an_earlier_batch_are_not_asked(archive: Archive) -> None:
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 12))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert [len(question.pairs) for question in dj.asked_near_misses] == [10, 1]
    assert len({recording.song for recording in _song_recordings(archive)}) == 1
    # Each pair is shown with the songs as they are when it's asked.
    [last] = dj.asked_near_misses[-1].pairs
    assert last.first.song == _song_recordings(archive)[0].song


def test_a_near_miss_between_songs_an_earlier_batch_kept_apart_is_not_asked(archive: Archive) -> None:
    # The first batch asks about Anthem with each of Anthem 1 to 10: all one song but the last, which is so kept apart
    # from the rest too.
    titles = ["Anthem", *(f"Anthem {number}" for number in range(1, 11))]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): "Anthem 10" not in pair for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs() == [frozenset({"Anthem", title}) for title in titles[1:]]


def test_a_near_miss_shows_each_recording_with_its_details(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001", duration_ms=201000)
    demo = dataclasses.replace(made_up_track("Anthem - Demo", "Artist A"), release_date="1999-05")
    library = _library(("DD Rock 2025.01.07", [single]), ("DD Rock 2025.01.14", [demo]))
    dj = DJ()

    import_from_history(archive, library, dj, TODAY)

    [[pair]] = [question.pairs for question in dj.asked_near_misses]
    assert [pair.first, pair.second] == _song_recordings(archive)


def test_a_near_miss_asked_after_an_earlier_batch_grouped_its_recordings_shows_their_songs_as_they_are_then(
    archive: Archive,
) -> None:
    # Anthem and Anthem 1 to 10 are near-misses with each other, and Anthem 10 (Demo) and Anthem 1 (Demo) only with
    # those they're demos of, and with each other. The first batch asks about Anthem with each of the ten.
    titles = ["Anthem", "Anthem 10 (Demo)", *(f"Anthem {number}" for number in range(1, 11)), "Anthem 1 (Demo)"]
    library = FakeMusicLibrary()
    for number, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    import_from_history(archive, library, dj, TODAY)

    first, second = dj.asked_near_misses[:2]
    anthem_song = first.pairs[0].first.song
    shown = {recording.title: recording.song for pair in second.pairs for recording in (pair.first, pair.second)}
    assert (shown["Anthem 1"], shown["Anthem 10"]) == (anthem_song, anthem_song)


def test_a_near_miss_left_for_later_is_asked_once_however_its_songs_are_grouped_meanwhile(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem Q", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Q Anthem", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem", "Artist A")]),
    )
    dj = DJ(near_misses={frozenset({"Q Anthem", "Anthem"}): True})

    summary = import_from_history(archive, library, dj, TODAY)

    assert dj.asked_pairs().count(frozenset({"Anthem Q", "Anthem"})) == 1
    assert summary.near_misses_for_later == 1


def test_a_recording_taken_out_of_its_song_was_grouped(archive: Archive) -> None:
    [grouped] = import_from_history(archive, _anthem_and_its_radio_edit(), DJ(), TODAY).grouped

    assert ungroup(archive, grouped.recording.id).was_grouped


@pytest.mark.parametrize(("b_and_c", "song_count"), [(True, 1), (False, 2)])
def test_a_near_miss_left_for_later_that_later_answers_settle_is_not_counted_as_left(
    archive: Archive, b_and_c: bool, song_count: int
) -> None:
    # A and B are left for later; A is the same song as C, and B the same as C or not: either way A and B are settled.
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem A", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem B", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem C", "Artist A")]),
    )
    dj = DJ(near_misses={frozenset({"Anthem A", "Anthem C"}): True, frozenset({"Anthem B", "Anthem C"}): b_and_c})

    summary = import_from_history(archive, library, dj, TODAY)

    assert len({recording.song for recording in _song_recordings(archive)}) == song_count
    assert summary.near_misses_for_later == 0


def test_a_recording_grouped_after_an_isrc_merge_in_the_same_set_joins_the_merged_recordings_song(
    archive: Archive,
) -> None:
    # Anthem is first seen without its ISRC, and again with one that a duet of it already has, so the two are merged.
    anthem = made_up_track("Anthem", "Artist A")
    duet = dataclasses.replace(
        made_up_track("Anthem", "Artist A", "Artist B"), id="recording-duet", isrc="GBAAA2500001"
    )
    library = _library(
        ("DD Rock 2025.01.07", [anthem, duet]),
        (
            "DD Rock 2025.01.14",
            [
                made_up_track("Anthem - Radio Edit", "Artist A"),
                dataclasses.replace(anthem, isrc="GBAAA2500001"),
                made_up_track("Anthem (Extended Mix)", "Artist A"),
            ],
        ),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    assert summary.performed == 2
    _, merged, extended_mix = sets(archive, TODAY)[1].tracks
    assert isinstance(merged, Recording)
    assert isinstance(extended_mix, Recording)
    assert extended_mix.song == merged.song


def test_a_near_miss_said_to_be_one_song_that_other_answers_keep_apart_is_listed_as_overruled(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Instrumental)", "Artist A")]),
    )
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem - Demo"}): True,
            frozenset({"Anthem - Demo", "Anthem (Instrumental)"}): False,
            frozenset({"Anthem", "Anthem (Instrumental)"}): True,
        }
    )

    summary = import_from_history(archive, library, dj, TODAY)

    anthem, demo, instrumental = _song_recordings(archive)
    assert anthem.song == demo.song != instrumental.song
    assert [(pair.first.title, pair.second.title) for pair in summary.overruled] == [
        ("Anthem", "Anthem (Instrumental)")
    ]


def test_a_near_miss_overruled_in_an_earlier_batch_is_in_what_is_told_before_the_next(archive: Archive) -> None:
    # Ctrl-C at a later batch prints what was told last, so the DJ still hears about the near-miss overruled before it.
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A")]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem - Demo", "Artist A")]),
        ("DD Rock 2025.01.21", [made_up_track("Anthem (Instrumental)", "Artist A")]),
    )
    for number in range(1, 13):
        library.add(set_playlist(f"DD Rock 2025.02.{number:02}"), [made_up_track(f"Ballad {number}", "Artist B")])
    dj = DJ(
        near_misses={
            frozenset({"Anthem", "Anthem - Demo"}): True,
            frozenset({"Anthem - Demo", "Anthem (Instrumental)"}): False,
            frozenset({"Anthem", "Anthem (Instrumental)"}): True,
        }
    )
    reported: list[Reading | AskingNearMisses] = []

    import_from_history(archive, library, dj, TODAY, progress=reported.append)

    asking = [now for now in reported if isinstance(now, AskingNearMisses)]
    assert len(asking) == len(dj.asked_near_misses) > 1
    assert [(pair.first.title, pair.second.title) for pair in asking[-1].so_far.overruled] == [
        ("Anthem", "Anthem (Instrumental)")
    ]


def test_no_near_miss_is_overruled_when_the_answers_agree(archive: Archive) -> None:
    dj = DJ(near_misses={frozenset({"Anthem", "Anthem - Demo"}): True})

    summary = import_from_history(archive, _anthem_and_its_demo(), dj, TODAY)

    assert summary.overruled == ()


def test_a_local_file_played_again_is_the_same_recording(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [_local_file("anthem (my edit)")]),
        ("DD Rock 2025.01.14", [_local_file("anthem (my edit)")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (found.tracks[0] for found in sets(archive, TODAY))
    assert first == second


@pytest.mark.parametrize(
    "other",
    [
        _local_file("ballad (my edit)"),
        dataclasses.replace(_local_file("anthem (my edit)"), duration_ms=180000),
        dataclasses.replace(_local_file("anthem (my edit)"), artists=(Artist("Me", None),)),
    ],
    ids=["another title", "another length", "another artist"],
)
def test_a_local_file_with_other_details_is_another_recording(archive: Archive, other: Track) -> None:
    library = _library(("DD Rock 2025.01.07", [_local_file("anthem (my edit)")]), ("DD Rock 2025.01.14", [other]))

    import_from_history(archive, library, DJ(), TODAY)

    assert len(_song_recordings(archive)) == 2


def test_a_streamed_track_with_no_id_is_not_a_local_file(archive: Archive) -> None:
    radio_edit = dataclasses.replace(made_up_track("Anthem - Radio Edit", "Artist A"), id=None)
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist B")]),
        ("DD Rock 2025.01.14", [radio_edit]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    anthem, ballad, streamed = _song_recordings(archive)
    assert not streamed.local
    assert summary.grouped == (Grouped(streamed, anthem),)
    with pytest.raises(ValueError, match="local file"):
        link_local_file(archive, streamed.id, ballad.song)


def _streamed(identifier: str | None, isrc: str | None) -> Track:
    return dataclasses.replace(made_up_track("Duet", "Artist A", "Artist B"), id=identifier, isrc=isrc)


def test_a_streamed_track_with_no_id_is_matched_by_its_isrc(archive: Archive) -> None:
    known = _streamed("recording-duet", "GBAAA2500001")
    retitled = dataclasses.replace(known, id=None, title="Duet (Album Version)")
    another = dataclasses.replace(known, id=None, isrc="GBAAA2500002")
    library = _library(("DD Rock 2025.01.07", [known]), ("DD Rock 2025.01.14", [retitled, another]))

    import_from_history(archive, library, DJ(), TODAY)

    [first], [second, third] = (_recordings(found) for found in sets(archive, TODAY))
    assert first == second
    assert third is not None
    # The same details don't make it the same recording when its ISRC says otherwise.
    assert third.isrc == "GBAAA2500002"


@pytest.mark.parametrize("isrc", [None, " "], ids=["no ISRC", "blank ISRC"])
@pytest.mark.parametrize(
    "known",
    [
        _streamed("recording-duet", "GBAAA2500001"),
        _streamed("recording-duet", None),
        _streamed(None, "GBAAA2500001"),
        _streamed(None, None),
    ],
    ids=["ID and ISRC", "ID", "ISRC", "neither"],
)
def test_a_streamed_track_with_no_id_or_isrc_is_matched_by_its_details(
    archive: Archive, known: Track, isrc: str | None
) -> None:
    library = _library(("DD Rock 2025.01.07", [known]), ("DD Rock 2025.01.14", [_streamed(None, isrc)]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert first == second


@pytest.mark.parametrize(
    "known",
    [
        dataclasses.replace(_streamed("known", None), title="Duet - Live"),
        dataclasses.replace(_streamed("known", None), duration_ms=200001),
        dataclasses.replace(_streamed("known", None), artists=(Artist("Artist A", None), Artist("Artist C", None))),
        dataclasses.replace(_streamed("known", None), artists=(Artist("Artist B", None), Artist("Artist A", None))),
        dataclasses.replace(_streamed(None, None), local=True),
    ],
    ids=["another title", "another length", "another artist", "artists in another order", "a local file"],
)
def test_a_streamed_track_with_no_id_or_isrc_and_other_details_is_a_new_recording(
    archive: Archive, known: Track
) -> None:
    library = _library(("DD Rock 2025.01.07", [known]), ("DD Rock 2025.01.14", [_streamed(None, None)]))

    import_from_history(archive, library, DJ(), TODAY)

    assert len(_song_recordings(archive)) == 2


def test_a_streamed_track_with_no_id_or_isrc_is_the_first_added_of_several_recordings_with_its_details(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [_streamed("original", "GBAAA2500002")]),
        ("DD Rock 2025.01.14", [_streamed("remake", "GBAAA2500001")]),
        ("DD Rock 2025.01.21", [_streamed(None, None)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    original, remake, played = (_recordings(found)[0] for found in sets(archive, TODAY))
    assert original != remake
    assert played == original


def test_a_streamed_track_with_an_id_not_seen_before_is_not_matched_by_its_details(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [_streamed("original", None)]), ("DD Rock 2025.01.14", [_streamed("remake", None)])
    )

    import_from_history(archive, library, DJ(), TODAY)

    assert len(_song_recordings(archive)) == 2


def test_a_local_file_with_a_streamed_recordings_details_is_another_recording(archive: Archive) -> None:
    local = dataclasses.replace(_streamed(None, None), local=True)
    library = _library(("DD Rock 2025.01.07", [_streamed(None, None)]), ("DD Rock 2025.01.14", [local, local]))

    import_from_history(archive, library, DJ(), TODAY)

    assert [recording.local for recording in _song_recordings(archive)] == [False, True]


def test_undoing_a_grouping_backs_up_the_archive_first(archive: Archive) -> None:
    [grouped] = import_from_history(archive, _anthem_and_its_radio_edit(), DJ(), TODAY).grouped

    ungroup(archive, grouped.recording.id)

    *_, before_ungrouping = _backups(archive)
    with contextlib.closing(sqlite3.connect(before_ungrouping)) as backup:
        [[songs]] = backup.execute("SELECT count(DISTINCT song_id) FROM recordings").fetchall()
    assert songs == 1
    assert len(_backups(archive)) == 2


def test_undoing_a_recording_that_is_its_own_song_makes_no_backup(archive: Archive) -> None:
    import_from_history(archive, _anthem_and_its_demo(), DJ(), TODAY)

    ungroup(archive, _song_recordings(archive)[0].id)

    assert len(_backups(archive)) == 1


def test_near_misses_all_said_to_be_one_song_are_none_of_them_overruled(archive: Archive) -> None:
    titles = ["Anthem", "Anthem - Demo", "Anthem (Instrumental)"]
    library = FakeMusicLibrary()
    for day, title in enumerate(titles, 1):
        library.add(set_playlist(f"DD Rock 2025.01.0{day}"), [made_up_track(title, "Artist A")])
    dj = DJ(near_misses={frozenset(pair): True for pair in itertools.combinations(titles, 2)})

    summary = import_from_history(archive, library, dj, TODAY)

    assert len({recording.song for recording in _song_recordings(archive)}) == 1
    assert summary.overruled == ()


def test_a_streamed_track_with_a_local_files_details_is_another_recording(archive: Archive) -> None:
    local = _local_file("anthem (my edit)")
    streamed = dataclasses.replace(local, id="recording-streamed", local=False)
    library = _library(("DD Rock 2025.01.07", [streamed]), ("DD Rock 2025.01.14", [local]))

    import_from_history(archive, library, DJ(), TODAY)

    assert [recording.local for recording in _song_recordings(archive)] == [False, True]
