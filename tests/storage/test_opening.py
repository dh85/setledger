"""Opening the archive: where it lives, and refusing a file that isn't one or can't be read."""

import re
from pathlib import Path

import platformdirs
import pytest
from support import TODAY, tables

from setledger.operations import sets
from setledger.storage import Archive, StorageError, open_archive


def test_the_archive_lives_in_the_user_data_folder(isolated_environment: Path) -> None:
    with open_archive() as archive:
        pass

    assert archive.path == platformdirs.user_data_path("setledger") / "archive.db"
    assert {found.name for found in archive.path.parent.iterdir()} == {"archive.db", "archive.db.lock"}
    assert archive.path.is_relative_to(isolated_environment)
    assert "sets" in tables(archive.path)


def test_a_file_that_is_not_an_archive_is_a_storage_error_naming_it(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    database.write_text("not a database", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(database))):
        open_archive(database)

    assert database.read_text(encoding="utf-8") == "not a database"


def test_an_archive_in_a_folder_whose_name_looks_like_part_of_a_url_is_opened_there(tmp_path: Path) -> None:
    # "#" and "%41" mean something in a URL. Windows doesn't allow "?" in a name, so it's left out.
    folder = tmp_path / "odd#folder%41"
    folder.mkdir()

    with open_archive(folder / "archive.db"):
        pass

    assert [found.name for found in tmp_path.iterdir()] == ["odd#folder%41"]
    assert "sets" in tables(folder / "archive.db")


def test_a_data_folder_that_cannot_be_made_is_a_storage_error_naming_it() -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(folder))):
        open_archive()


def test_an_archive_that_stops_being_readable_is_a_storage_error(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        sets(archive, TODAY)
