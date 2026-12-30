"""Which tracks the import takes as one recording, and the details it keeps of each."""

import dataclasses

import pytest
from support import DJ, TODAY, every_set, local_file, made_up_track, song_recordings
from support import library as _library
from support import recordings as _recordings

from setledger.music_library import Artist, Track
from setledger.operations import Grouped, ImportSummary, import_from_history, link_local_file
from setledger.storage import Archive


def test_a_recording_on_two_releases_is_one_recording_matched_by_its_isrc(archive: Archive) -> None:
    single = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="single-anthem", isrc="GBAAA2500001")
    album = dataclasses.replace(single, id="album-anthem")
    library = _library(("DD Rock 2025.01.07", [single]), ("Pepsi Blues 2025.01.08", [album]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first == second
    assert first is not None
    assert first.isrc == "GBAAA2500001"


def test_a_recording_with_no_isrc_is_matched_by_its_provider_id(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    library = _library(("DD Rock 2025.01.07", [anthem]), ("Pepsi Blues 2025.01.08", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first == second


def test_different_recordings_stay_apart(archive: Archive) -> None:
    original = dataclasses.replace(made_up_track("Anthem", "Artist A"), id="original-anthem", isrc="GBAAA2500001")
    remake = dataclasses.replace(original, id="remade-anthem", isrc="GBAAA2500002")
    library = _library(("DD Rock 2025.01.07", [original]), ("Pepsi Blues 2025.01.08", [remake]))

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id


def test_artists_are_matched_by_provider_id_and_kept_in_credited_order(archive: Archive) -> None:
    duet = made_up_track("Duet", "Artist A", "Artist B")
    solo = made_up_track("Solo", "Artist B")
    same_name = dataclasses.replace(made_up_track("Other"), artists=(Artist("Artist B", "another-artist-id"),))
    library = _library(("DD Rock 2025.01.07", [duet, solo, same_name]))

    import_from_history(archive, library, DJ(), TODAY)

    [found] = every_set(archive, TODAY)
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

    [found] = every_set(archive, TODAY)
    first, second = _recordings(found)
    assert first is not None
    assert second is not None
    assert [artist.name for artist in first.artists] == ["My Band", None]
    # Two local files are two recordings, and nothing is guessed about their artists from their names.
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_a_recording_keeps_its_details(archive: Archive) -> None:
    anthem = dataclasses.replace(
        made_up_track("Anthem", "Artist A"), isrc="GBAAA2500001", duration_ms=245000, release_date="2025-03"
    )
    library = _library(("DD Rock 2025.01.07", [anthem]))

    import_from_history(archive, library, DJ(), TODAY)

    [recording] = _recordings(every_set(archive, TODAY)[0])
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

    released = [_recordings(found)[0].release_date for found in every_set(archive, TODAY)]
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

    recordings = [_recordings(found)[0] for found in every_set(archive, TODAY)]
    assert len({recording.id for recording in recordings}) == 1
    assert recordings[0].release_date == "1991"


def test_the_same_id_from_another_provider_is_another_recording_and_artist(archive: Archive) -> None:
    anthem = made_up_track("Anthem", "Artist A")
    import_from_history(archive, _library(("DD Rock 2025.01.07", [anthem])), DJ(), TODAY)
    elsewhere = _library(("DD Rock 2025.01.14", [anthem]))
    elsewhere.provider = "another-provider"

    import_from_history(archive, elsewhere, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.artists[0] != second.artists[0]


def test_a_recording_first_seen_without_its_isrc_keeps_one_identity_once_the_isrc_appears(archive: Archive) -> None:
    without = made_up_track("Anthem", "Artist A")
    with_isrc = dataclasses.replace(without, isrc="GBAAA2500001")
    album = dataclasses.replace(with_isrc, id="album-anthem")
    library = _library(
        ("DD Rock 2025.01.07", [without]), ("DD Rock 2025.01.14", [with_isrc]), ("DD Rock 2025.01.21", [album])
    )

    import_from_history(archive, library, DJ(), TODAY)

    recordings = [_recordings(found)[0] for found in every_set(archive, TODAY)]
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

    played = [_recordings(found)[0] for found in every_set(archive, TODAY)]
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

    [anthem] = song_recordings(archive)
    assert anthem.isrc == "GBAAA2500001"
    assert [_recordings(found) for found in every_set(archive, TODAY)] == [[anthem]] * 6


@pytest.mark.parametrize("written", ["gbaaa2500001", " GBAAA2500001 "])
def test_an_isrc_matches_however_it_is_written(archive: Archive, written: str) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), id="single", isrc="GBAAA2500001")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Anthem"), id="album", isrc=written)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first == second


def test_an_empty_isrc_matches_nothing(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [dataclasses.replace(made_up_track("Anthem"), isrc="")]),
        ("DD Rock 2025.01.14", [dataclasses.replace(made_up_track("Other Song"), isrc="")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert first is not None
    assert second is not None
    assert first.id != second.id
    assert first.isrc is None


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

    archived = every_set(archive, TODAY)
    anthems = [_recordings(found)[0] for found in archived]
    assert len({anthem.id for anthem in anthems if anthem}) == 1
    assert {anthem.isrc for anthem in anthems if anthem} == {"GBAAA2500001"}
    assert [track.title for track in _recordings(archived[0])] == ["Anthem", "Other Song"]


def test_a_local_file_played_again_is_the_same_recording(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [local_file("anthem (my edit)")]),
        ("DD Rock 2025.01.14", [local_file("anthem (my edit)")]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    first, second = (found.tracks[0] for found in every_set(archive, TODAY))
    assert first == second


@pytest.mark.parametrize(
    "other",
    [
        local_file("ballad (my edit)"),
        dataclasses.replace(local_file("anthem (my edit)"), duration_ms=180000),
        dataclasses.replace(local_file("anthem (my edit)"), artists=(Artist("Me", None),)),
    ],
    ids=["another title", "another length", "another artist"],
)
def test_a_local_file_with_other_details_is_another_recording(archive: Archive, other: Track) -> None:
    library = _library(("DD Rock 2025.01.07", [local_file("anthem (my edit)")]), ("DD Rock 2025.01.14", [other]))

    import_from_history(archive, library, DJ(), TODAY)

    assert len(song_recordings(archive)) == 2


def test_a_streamed_track_with_no_id_is_not_a_local_file(archive: Archive) -> None:
    radio_edit = dataclasses.replace(made_up_track("Anthem - Radio Edit", "Artist A"), id=None)
    library = _library(
        ("DD Rock 2025.01.07", [made_up_track("Anthem", "Artist A"), made_up_track("Ballad", "Artist B")]),
        ("DD Rock 2025.01.14", [radio_edit]),
    )

    summary = import_from_history(archive, library, DJ(), TODAY)

    anthem, ballad, streamed = song_recordings(archive)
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

    [first], [second, third] = (_recordings(found) for found in every_set(archive, TODAY))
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

    first, second = (_recordings(found)[0] for found in every_set(archive, TODAY))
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

    assert len(song_recordings(archive)) == 2


def test_a_streamed_track_with_no_id_or_isrc_is_the_first_added_of_several_recordings_with_its_details(
    archive: Archive,
) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [_streamed("original", "GBAAA2500002")]),
        ("DD Rock 2025.01.14", [_streamed("remake", "GBAAA2500001")]),
        ("DD Rock 2025.01.21", [_streamed(None, None)]),
    )

    import_from_history(archive, library, DJ(), TODAY)

    original, remake, played = (_recordings(found)[0] for found in every_set(archive, TODAY))
    assert original != remake
    assert played == original


def test_a_streamed_track_with_an_id_not_seen_before_is_not_matched_by_its_details(archive: Archive) -> None:
    library = _library(
        ("DD Rock 2025.01.07", [_streamed("original", None)]), ("DD Rock 2025.01.14", [_streamed("remake", None)])
    )

    import_from_history(archive, library, DJ(), TODAY)

    assert len(song_recordings(archive)) == 2


def test_a_local_file_with_a_streamed_recordings_details_is_another_recording(archive: Archive) -> None:
    local = dataclasses.replace(_streamed(None, None), local=True)
    library = _library(("DD Rock 2025.01.07", [_streamed(None, None)]), ("DD Rock 2025.01.14", [local, local]))

    import_from_history(archive, library, DJ(), TODAY)

    assert [recording.local for recording in song_recordings(archive)] == [False, True]


def test_a_streamed_track_with_a_local_files_details_is_another_recording(archive: Archive) -> None:
    local = local_file("anthem (my edit)")
    streamed = dataclasses.replace(local, id="recording-streamed", local=False)
    library = _library(("DD Rock 2025.01.07", [streamed]), ("DD Rock 2025.01.14", [local]))

    import_from_history(archive, library, DJ(), TODAY)

    assert [recording.local for recording in song_recordings(archive)] == [False, True]
