import os
import webbrowser
from pathlib import Path

import pytest
from support import SpotifyLogin


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep every test away from real Spotify credentials, the real token cache and the browser."""
    for variable in [name for name in os.environ if name.startswith("SPOTIPY_")]:
        monkeypatch.delenv(variable)
    for variable in ("HOME", "USERPROFILE", "XDG_CACHE_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(variable, str(tmp_path))

    def no_browser(*_: object, **__: object) -> bool:
        raise AssertionError("a test tried to open a browser")

    monkeypatch.setattr(webbrowser, "open", no_browser)
    return tmp_path


@pytest.fixture
def login(monkeypatch: pytest.MonkeyPatch) -> SpotifyLogin:
    return SpotifyLogin(monkeypatch)
