"""What a set playlist holds: unavailable items, episodes, music videos, a song twice and a lead artist twice."""

import dataclasses
from datetime import date

import pytest
from support import DJ, TODAY, every_set, made_up_track
from support import library as _library

from setledger import domain
from setledger.domain import Recording, UnknownTrack
from setledger.music_library import Artist, Episode, MusicVideo, UnavailableItem
from setledger.operations import (
    HoldsMusicVideos,
    KeepEpisode,
    LeadArtistTwice,
    ReplaceUnavailable,
    SongTwice,
    import_from_history,
)
from setledger.storage import Archive


def test_an_item_that_is_not_a_track_keeps_its_position(archive: Archive) -> None:
    library = _library(
        (
            "DD Rock 2025.01.07",
            [made_up_track("Intro"), UnavailableItem(), Episode("A podcast episode"), made_up_track("Outro")],
        )
    )

    import_from_history(archive, library, DJ(), TODAY)

    [found] = every_set(archive, TODAY)
    assert [_described(track) for track in found.tracks] == [
        "Intro",
        "unknown track",
        "episode: A podcast episode",
        "Outro",
    ]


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

    [found] = every_set(archive, TODAY)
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

    [found] = every_set(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Outro"]
    assert summary.left_out_as_mistakes == ("DD Rock 2025.01.07",)


def test_an_episode_the_dj_keeps_keeps_its_position(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), Episode("A podcast episode"), made_up_track("Outro")])
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = every_set(archive, TODAY)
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

    [found] = every_set(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Anthem", "Anthem"]
    assert summary.left_out_as_mistakes == ()


def test_a_position_the_dj_calls_a_mistake_for_a_song_twice_is_left_out(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem, made_up_track("Ballad"), anthem, made_up_track("Outro")]))

    summary = import_from_history(archive, library, DJ(songs_twice={"DD Rock 2025.01.07": frozenset({3})}), TODAY)

    [found] = every_set(archive, TODAY)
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
    assert len(every_set(archive, TODAY)) == 2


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

    [found] = every_set(archive, TODAY)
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

    assert every_set(archive, TODAY) == []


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

    [found] = every_set(archive, TODAY)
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

    [found] = every_set(archive, TODAY)
    assert found.tracks[1] == UnknownTrack()
    assert summary.performed == 1
    assert summary.with_unknown_tracks == ("DD Rock 2025.01.07",)


def test_a_set_playlist_whose_unavailable_items_the_dj_will_replace_waits_for_the_next_import(
    archive: Archive,
) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))

    summary = import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert every_set(archive, TODAY) == []
    assert (summary.performed, summary.to_replace) == (0, ("DD Rock 2025.01.07",))


def test_the_set_playlists_after_one_left_to_replace_are_still_imported(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [UnavailableItem()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)

    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 14)]


def test_a_set_playlist_is_imported_once_the_dj_has_replaced_its_unavailable_items(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), UnavailableItem()]))
    import_from_history(archive, library, DJ(replaces=frozenset({"DD Rock 2025.01.07"})), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Intro"), made_up_track("Replacement")]
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    [found] = every_set(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Replacement"]
    assert (summary.performed, dj.asked_to_replace) == (1, [])


def test_a_set_playlist_with_no_unavailable_items_asks_nothing_about_them(archive: Archive) -> None:
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", [made_up_track("Anthem")])), dj, TODAY)

    assert dj.asked_to_replace == []


def test_a_set_playlist_holding_music_videos_is_left_out_and_reported_by_their_positions(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Intro"), MusicVideo(), made_up_track("Song"), MusicVideo()]),
        ("DD Rock 2025.01.14", [made_up_track("Anthem")]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    # Counted from 1, as the DJ sees them in the playlist.
    assert summary.with_music_videos == (HoldsMusicVideos("DD Rock 2025.01.07", positions=(2, 4)),)
    assert summary.performed == 1
    assert [found.set_date for found in every_set(archive, TODAY)] == [date(2025, 1, 14)]


def test_nothing_is_asked_about_a_set_playlist_holding_a_music_video(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    items = [anthem, MusicVideo(), UnavailableItem(), Episode("A podcast episode"), anthem]
    dj = DJ()

    import_from_history(archive, _library(("DD Rock 2025.01.07", items)), dj, TODAY)

    assert (dj.asked_to_replace, dj.asked_episodes, dj.asked_songs_twice) == ([], [], [])


def test_a_set_playlist_is_imported_once_the_dj_has_swapped_in_the_song_for_its_music_video(archive: Archive) -> None:
    library = _library(("DD Rock 2025.01.07", [made_up_track("Intro"), MusicVideo()]))
    import_from_history(archive, library, DJ(), TODAY)
    library.playlist_items["playlist-DD Rock 2025.01.07"] = [made_up_track("Intro"), made_up_track("Song")]

    summary = import_from_history(archive, library, DJ(), TODAY)

    [found] = every_set(archive, TODAY)
    assert [_described(track) for track in found.tracks] == ["Intro", "Song"]
    assert (summary.performed, summary.with_music_videos) == (1, ())


def test_two_recordings_of_one_song_in_a_performed_set_are_a_song_twice(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Anthem - Radio Edit", "Artist A")])
    )
    dj = DJ()

    summary = import_from_history(archive, library, dj, TODAY)

    assert [(question.title, question.positions) for question in dj.asked_songs_twice] == [("Anthem", (1, 2))]
    assert summary.lead_artists_twice == ()
