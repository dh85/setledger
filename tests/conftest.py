import os
import shutil
import webbrowser
from collections.abc import Iterator
from pathlib import Path

import platformdirs
import pytest
from apple_music_json import AppleLogin
from hypothesis import settings
from support import SpotifyLogin

from setledger.storage import Archive, open_archive

pytest_plugins = ["mutation_runs"]

# For scripts/random_sequences.py: what Hypothesis does on CI, such as showing how to run a failed case again, except that
# it tries new cases rather than the same ones every time.
settings.register_profile("new-cases", settings.get_profile("ci"), derandomize=False)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep every test away from real credentials, the real token caches and archive, and the browser."""
    for variable in [name for name in os.environ if name.startswith(("SPOTIPY_", "APPLE_"))]:
        monkeypatch.delenv(variable)
    # On Windows, platformdirs asks the shell for the cache folder and ignores LOCALAPPDATA; only its override counts.
    for variable in (
        "HOME",
        "USERPROFILE",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "LOCALAPPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
    ):
        monkeypatch.setenv(variable, str(tmp_path))
    cache = platformdirs.user_cache_path("setledger")
    assert cache.is_relative_to(tmp_path), f"the token cache would be {cache}, outside the test's folder"
    data = platformdirs.user_data_path("setledger")
    assert data.is_relative_to(tmp_path), f"the archive would be in {data}, outside the test's folder"
    config = platformdirs.user_config_path("setledger")
    assert config.is_relative_to(tmp_path), f"the settings would be in {config}, outside the test's folder"

    def no_browser(*_: object, **__: object) -> bool:
        raise AssertionError("a test tried to open a browser")

    monkeypatch.setattr(webbrowser, "open", no_browser)
    return tmp_path


@pytest.fixture
def login(monkeypatch: pytest.MonkeyPatch) -> SpotifyLogin:
    return SpotifyLogin(monkeypatch)


@pytest.fixture
def apple_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppleLogin:
    return AppleLogin(monkeypatch, tmp_path)


@pytest.fixture(scope="session")
def migrated_archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An empty archive at the latest schema, migrated once per test session (once per xdist worker).

    Migrating from 0001 is most of what opening a new archive costs, so tests copy this one rather than migrate their
    own. The migration tests in tests/storage/test_migrations.py still build theirs from scratch or from earlier
    revisions.
    """
    path = tmp_path_factory.mktemp("migrated") / "archive.db"
    with open_archive(path):
        pass
    return path


@pytest.fixture
def new_archive(migrated_archive: Path, tmp_path: Path) -> Path:
    """The path of a new, empty archive at the latest schema in the test's own folder, which it may change freely."""
    path = tmp_path / "archive.db"
    shutil.copyfile(migrated_archive, path)
    return path


@pytest.fixture
def archive(new_archive: Path) -> Iterator[Archive]:
    """A new, empty archive, open."""
    with open_archive(new_archive) as opened:
        yield opened
