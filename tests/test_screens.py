import pytest

from spotify_playlist import main


def test_usage_without_a_playlist(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main([])

    assert capsys.readouterr().err == (
        "usage: spotify-playlist [-h] playlist\n"
        "spotify-playlist: error: the following arguments are required: playlist\n"
    )
