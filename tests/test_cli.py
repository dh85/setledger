import pytest

from spotify_playlist import main


def test_without_a_playlist_it_exits_with_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])

    assert exit_info.value.code == 2
    assert "playlist" in capsys.readouterr().err
