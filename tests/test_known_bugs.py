"""Open bugs, each as a strict xfail naming its issue, so fixing one makes its test pass and fail the run."""

import dataclasses
import shutil
from pathlib import Path

import pytest
from support import DJ, TODAY, FakeMusicLibrary, every_set, made_up_track, set_playlist, songs

from setledger.music_library import SourceError
from setledger.operations import import_from_history, ungroup
from setledger.storage import Archive, open_archive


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


@pytest.mark.xfail(
    raises=AssertionError, reason="#195: an import run again groups two recordings a merge left not kept apart"
)
def test_an_import_stopped_after_a_merge_and_run_again_gives_the_same_songs(archive: Archive, tmp_path: Path) -> None:
    single, album, radio_edit, remaster = (
        made_up_track(title, "Artist A")
        for title in ("Anthem", "Anthem (Album Version)", "Anthem - Radio Edit", "Anthem - Remastered")
    )
    library = FakeMusicLibrary()
    library.add(set_playlist("DD Rock 2025.01.07"), [single, remaster])
    [grouped] = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    library.add(set_playlist("DD Rock 2025.01.14"), [album, radio_edit])
    _, grouped = import_from_history(archive, library, DJ(), TODAY).grouped
    ungroup(archive, grouped.recording.id)
    shutil.copyfile(archive.path, tmp_path / "stopped.db")
    # As in the test above, the single leaves the album's song, and nothing keeps the album and the remaster apart.
    library.add(
        set_playlist("DD Rock 2025.01.21"),
        [dataclasses.replace(track, isrc="GBAAA2500001") for track in (single, radio_edit)],
    )
    last = set_playlist("DD Rock 2025.01.28")
    library.add(last, [made_up_track("Ballad", "Artist A")])
    import_from_history(archive, library, DJ(), TODAY)

    with open_archive(tmp_path / "stopped.db") as stopped:
        library.reading_errors[last.id] = SourceError("could not reach the provider")
        with pytest.raises(SourceError):
            import_from_history(stopped, library, DJ(), TODAY)
        library.reading_errors.clear()
        import_from_history(stopped, library, DJ(), TODAY)

        assert songs(stopped) == songs(archive)
