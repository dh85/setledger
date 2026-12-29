"""The DJ's settings: the thresholds they can tune, in an optional file the command line and the MCP server share."""

import dataclasses
import tomllib
from dataclasses import dataclass
from pathlib import Path

import platformdirs


@dataclass(frozen=True)
class Settings:
    new_release_months: int = 12
    """How many months back a song's first release can be for it to be a new release."""


class SettingsError(Exception):
    """The settings file can't be read, or a setting makes no sense."""


def default_path() -> Path:
    """The settings file in the user's config folder."""
    return platformdirs.user_config_path("setledger") / "settings.toml"


def load_settings() -> Settings:
    """The DJ's settings, each with its default when the file, or the setting, isn't there."""
    path = default_path()
    try:
        # Notepad can put a byte order mark first, which TOML doesn't allow.
        found = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return Settings()
    except UnicodeDecodeError as error:
        raise SettingsError(f"could not read the settings {path}: it isn't UTF-8 text") from error
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise SettingsError(f"could not read the settings {path}: {error}") from error
    known = {setting.name for setting in dataclasses.fields(Settings)}
    for name, value in found.items():
        if name not in known:
            raise SettingsError(f"the settings {path} have {name}, which isn't a setting")
        # TOML's true and false are numbers to Python.
        if type(value) is not int or value < 1:
            raise SettingsError(f"{name} in the settings {path} must be a whole number of at least 1, not {value!r}")
    return Settings(**found)
