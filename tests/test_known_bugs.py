"""Open bugs, each as a strict xfail naming its issue, so fixing one makes its test pass and fail the run."""

import dataclasses

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist

from setledger.operations import import_from_history, ungroup
from setledger.storage import Archive


@pytest.mark.xfail(raises=AssertionError, reason="#195: importing again groups two recordings ungrouped from one song")
def test_importing_again_leaves_two_recordings_ungrouped_from_one_song_as_they_are(archive: Archive) -> None:
    library = FakeMusicLibrary()
    library.add(
        set_playlist("DD Rock 2025.01.07"),
        [made_up_track("Anthem", "Artist A"), made_up_track("Anthem (Extended Mix)", "Artist A")],
    )
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.14"), [made_up_track("Anthem - Radio Edit", "Artist A")])
    # Grouped with Anthem, and never with the extended mix, so ungrouping it keeps it apart only from Anthem.
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    before = every_set(archive, TODAY)

    import_from_history(archive, library, DJ(), TODAY)

    assert every_set(archive, TODAY) == before


@pytest.mark.xfail(
    raises=AssertionError, reason="#195: importing again groups two recordings a merge left not kept apart"
)
def test_importing_again_leaves_recordings_as_they_are_when_a_merge_took_the_one_between_them_out(
    archive: Archive,
) -> None:
    single, album, radio_edit, remaster = (
        made_up_track(title, "Artist A")
        for title in ("Anthem", "Anthem (Album Version)", "Anthem - Radio Edit", "Anthem - Remastered")
    )
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [single, remaster])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # Both join the single's song, which the remaster is kept apart from only by the single.
    library.add(set_playlist("DD Rock 2025.01.14"), [album, radio_edit])
    _, grouped = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    # The single turns out to be the radio edit, kept apart from the album, so it leaves the album's song.
    library.add(
        set_playlist("DD Rock 2025.01.21"),
        [dataclasses.replace(track, isrc="GBAAA2500001") for track in (single, radio_edit)],
    )
    import_from_history(archive, library, DJ(), TODAY)
    before = every_set(archive, TODAY)

    import_from_history(archive, library, DJ(), TODAY)

    assert every_set(archive, TODAY) == before
