import os
import webbrowser
from pathlib import Path

import platformdirs
import pytest
from support import SpotifyLogin


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep every test away from real Spotify credentials, the real token cache and archive, and the browser."""
    for variable in [name for name in os.environ if name.startswith("SPOTIPY_")]:
        monkeypatch.delenv(variable)
    # On Windows, platformdirs asks the shell for the cache folder and ignores LOCALAPPDATA; only its override counts.
    for variable in (
        "HOME",
        "USERPROFILE",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "LOCALAPPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
    ):
        monkeypatch.setenv(variable, str(tmp_path))
    cache = platformdirs.user_cache_path("setledger")
    assert cache.is_relative_to(tmp_path), f"the token cache would be {cache}, outside the test's folder"
    data = platformdirs.user_data_path("setledger")
    assert data.is_relative_to(tmp_path), f"the archive would be in {data}, outside the test's folder"

    def no_browser(*_: object, **__: object) -> bool:
        raise AssertionError("a test tried to open a browser")

    monkeypatch.setattr(webbrowser, "open", no_browser)
    return tmp_path


@pytest.fixture
def login(monkeypatch: pytest.MonkeyPatch) -> SpotifyLogin:
    return SpotifyLogin(monkeypatch)
