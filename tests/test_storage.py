"""Opening the archive: where it lives, its migrations and backups, and its schema."""

import contextlib
import re
import sqlite3
from datetime import date
from pathlib import Path

import platformdirs
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import URL, Connection, Table, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.schema import SchemaItem
from support import TODAY, archive_at, archive_from_before_songs

import setledger
from setledger.domain import Recording, UnknownTrack
from setledger.operations import sets
from setledger.storage import Archive, StorageError, open_archive
from setledger.storage.models import Base


def _backups(folder: Path) -> list[Path]:
    """The backups in the folder named exactly `backups`, oldest first."""
    return sorted(backup for found in folder.iterdir() if found.name == "backups" for backup in found.iterdir())


def _tables(database: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _checks(connection: Connection) -> set[tuple[str, str | None, str]]:
    """Each check in the schema: its table, its name and its rule."""
    schema = inspect(connection)
    return {
        (table, check["name"], check["sqltext"])
        for table in schema.get_table_names()
        for check in schema.get_check_constraints(table)
    }


def test_the_archive_lives_in_the_user_data_folder(isolated_environment: Path) -> None:
    with open_archive() as archive:
        pass

    assert archive.path == platformdirs.user_data_path("setledger") / "archive.db"
    assert [found.name for found in archive.path.parent.iterdir()] == ["archive.db"]
    assert archive.path.is_relative_to(isolated_environment)
    assert "sets" in _tables(archive.path)


def test_a_new_archive_is_migrated_without_a_backup(tmp_path: Path) -> None:
    with open_archive(tmp_path / "archive.db"):
        pass

    assert "sets" in _tables(tmp_path / "archive.db")
    assert _backups(tmp_path) == []


def test_an_archive_from_before_a_migration_is_backed_up_and_then_migrated(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE kept_from_before (note TEXT)")
        connection.commit()

    with open_archive(database):
        pass

    [backup] = _backups(tmp_path)
    assert _tables(backup) == {"kept_from_before"}
    assert {"kept_from_before", "sets"} <= _tables(database)


def test_the_themes_of_sets_archived_before_themes_were_confirmed_count_as_confirmed(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    config = Config()
    config.set_main_option("script_location", str(Path(setledger.__file__).parent / "migrations"))
    engine = create_engine(URL.create("sqlite", database=str(database)))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0001")
    engine.dispose()
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("INSERT INTO venues (id, name) VALUES (1, 'DD Rock')")
        connection.executemany(
            "INSERT INTO sets (venue_id, set_date, theme) VALUES (1, ?, ?)",
            [("2024-12-24", "Xmas"), ("2025-12-23", "Xmas"), ("2025-01-07", None)],
        )
        connection.commit()

    with open_archive(database) as archive:
        assert archive.theme_names() == {"Xmas"}


def test_a_position_archived_as_unavailable_reads_as_an_unknown_track(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    config = Config()
    config.set_main_option("script_location", str(Path(setledger.__file__).parent / "migrations"))
    engine = create_engine(URL.create("sqlite", database=str(database)))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0003")
    engine.dispose()
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("INSERT INTO venues (id, name) VALUES (1, 'DD Rock')")
        connection.execute("INSERT INTO sets (id, venue_id, set_date) VALUES (1, 1, '2025-01-07')")
        connection.execute("INSERT INTO tracks (set_id, position, kind) VALUES (1, 0, 'unavailable')")
        connection.commit()

    with open_archive(database) as archive:
        [found] = archive.sets(date(2026, 12, 28))

    assert found.tracks == (UnknownTrack(),)
    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT kind FROM tracks").fetchall() == [("unknown",)]


def test_an_archive_already_up_to_date_is_opened_without_a_backup(tmp_path: Path) -> None:
    with open_archive(tmp_path / "archive.db"):
        pass

    with open_archive(tmp_path / "archive.db"):
        pass

    assert _backups(tmp_path) == []


def test_the_models_and_the_latest_migration_agree(tmp_path: Path) -> None:
    with open_archive(tmp_path / "archive.db") as archive, archive.engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        migrated = _checks(connection)
    models = create_engine("sqlite://")
    with models.begin() as connection:
        Base.metadata.create_all(connection)
        modelled = _checks(connection)
    models.dispose()

    assert differences == []
    # Alembic's comparison leaves checks out.
    assert migrated == modelled


def test_a_file_that_is_not_an_archive_is_a_storage_error_naming_it(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    database.write_text("not a database", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(database))):
        open_archive(database)

    assert database.read_text(encoding="utf-8") == "not a database"


def test_an_archive_from_a_newer_setledger_is_a_storage_error_and_is_left_alone(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    with open_archive(database):
        pass
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("UPDATE alembic_version SET version_num = 'from-a-newer-setledger'")
        connection.commit()

    with pytest.raises(StorageError, match=re.escape(str(database))):
        open_archive(database)

    assert _backups(tmp_path) == []
    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchall() == [("from-a-newer-setledger",)]


def test_an_archive_in_a_folder_whose_name_looks_like_part_of_a_url_is_opened_there(tmp_path: Path) -> None:
    # "#" and "%41" mean something in a URL. Windows doesn't allow "?" in a name, so it's left out.
    folder = tmp_path / "odd#folder%41"
    folder.mkdir()

    with open_archive(folder / "archive.db"):
        pass

    assert [found.name for found in tmp_path.iterdir()] == ["odd#folder%41"]
    assert "sets" in _tables(folder / "archive.db")


def test_a_migration_stopped_part_way_leaves_nothing_and_runs_again_next_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "archive.db"
    create_table = Operations.create_table
    created: list[str] = []

    def stopped_on_the_third_table(self: Operations, name: str, *columns: SchemaItem) -> Table:
        # The DJ presses Ctrl-C while the schema is being made.
        created.append(name)
        if len(created) == 3:
            raise KeyboardInterrupt
        return create_table(self, name, *columns)

    monkeypatch.setattr(Operations, "create_table", stopped_on_the_third_table)
    with pytest.raises(KeyboardInterrupt):
        open_archive(database)
    monkeypatch.undo()

    assert _tables(database) == set()
    with open_archive(database):
        pass
    assert "sets" in _tables(database)


def test_the_archive_refuses_a_track_in_a_set_it_does_not_hold(tmp_path: Path) -> None:
    with (
        open_archive(tmp_path / "archive.db") as archive,
        archive.engine.connect() as connection,
        pytest.raises(IntegrityError, match="FOREIGN KEY"),
    ):
        connection.execute(text("INSERT INTO tracks (set_id, position, kind) VALUES (1, 0, 'unknown')"))


def test_a_data_folder_that_cannot_be_made_is_a_storage_error_naming_it() -> None:
    folder = platformdirs.user_data_path("setledger")
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("a file where the data folder goes", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(folder))):
        open_archive()


def test_each_recording_archived_before_songs_is_its_own_song_and_one_with_no_provider_id_is_a_local_file(
    tmp_path: Path,
) -> None:
    database = tmp_path / "archive.db"
    archive_from_before_songs(database)

    with open_archive(database) as archive:
        [found] = archive.sets(date(2026, 12, 28))

    assert [(track.title, track.local) for track in found.tracks if isinstance(track, Recording)] == [
        ("Anthem", False),
        ("Anthem - Radio Edit", False),
        ("Anthem", True),
    ]
    assert len({track.song for track in found.tracks if isinstance(track, Recording)}) == 3


def test_an_archive_referring_to_something_it_does_not_hold_is_not_migrated(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_at(database, "0004")
    with contextlib.closing(sqlite3.connect(database)) as connection:
        # sqlite3 doesn't enforce foreign keys unless asked to, so a set at a venue the archive doesn't hold goes in.
        connection.execute("INSERT INTO sets (id, venue_id, set_date) VALUES (1, 9, '2025-01-07')")
        connection.commit()

    with pytest.raises(StorageError, match="refers to something it doesn't hold"):
        open_archive(database)

    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchall() == [("0004",)]
    assert len(_backups(tmp_path)) == 1


def test_foreign_keys_are_enforced_once_an_older_archive_is_migrated(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_at(database, "0004")

    with (
        open_archive(database) as archive,
        archive.engine.connect() as connection,
        pytest.raises(IntegrityError, match="FOREIGN KEY"),
    ):
        connection.execute(text("INSERT INTO tracks (set_id, position, kind) VALUES (1, 0, 'unknown')"))


_WITHIN_THE_RULES = """
    INSERT INTO venues (id, name) VALUES (1, 'DD Rock');
    INSERT INTO sets (id, venue_id, set_date) VALUES (1, 1, '2025-01-07');
    INSERT INTO artists (id, name) VALUES (1, 'Artist A');
    INSERT INTO songs (id) VALUES (1), (2);
    INSERT INTO recordings (id, song_id, title, isrc, duration_ms, local) VALUES
        (1, 1, 'Anthem', 'GBAAA0000001', 200000, 0), (2, 2, 'Silence', NULL, 0, 0), (3, 1, 'Anthem', NULL, NULL, 1);
    INSERT INTO recording_ids (recording_id, provider, provider_id) VALUES (1, 'fake', 'anthem'), (2, 'fake', 'silence');
    INSERT INTO credits (recording_id, position, artist_id) VALUES (1, 0, 1), (2, 0, 1), (3, 0, 1);
    INSERT INTO kept_apart (recording_id, other_recording_id) VALUES (1, 2);
    INSERT INTO tracks (set_id, position, kind, recording_id, episode_title) VALUES
        (1, 0, 'track', 1, NULL), (1, 1, 'episode', NULL, 'Episode One'), (1, 2, 'episode', NULL, NULL),
        (1, 3, 'unknown', NULL, NULL), (1, 4, 'track', 3, NULL);
    INSERT INTO odd_names (provider, provider_id, name, venue, set_date, theme) VALUES
        ('fake', 'not-a-set', 'Mix 07.01.2025', NULL, NULL, NULL),
        ('fake', 'a-set', 'DD Rock 14.01.2025', 'DD Rock', '2025-01-14', NULL),
        ('fake', 'a-themed-set', 'DD Rock Xmas 23.12.2025', 'DD Rock', '2025-12-23', 'Xmas');
"""
"""Rows covering everything the database's checks allow."""


def _fill(database: Path, rows: str) -> None:
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.executescript(rows)


def _contents(database: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table, except the schema's version."""
    with contextlib.closing(sqlite3.connect(database)) as connection:
        return {
            table: connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in _tables(database) - {"alembic_version"}
        }


_TRACK = "INSERT INTO tracks (set_id, position, kind, recording_id, episode_title) VALUES"
_ODD_NAME = "INSERT INTO odd_names (provider, provider_id, name, venue, set_date, theme) VALUES ('fake', 'odd', 'Odd',"

_AGAINST_THE_RULES = [
    pytest.param(f"{_TRACK} (1, -1, 'unknown', NULL, NULL)", "ck_tracks_position", id="track at a negative position"),
    pytest.param(f"{_TRACK} (1, 9, 'unavailable', NULL, NULL)", "ck_tracks_kind", id="unheard-of kind"),
    pytest.param(f"{_TRACK} (1, 9, 'track', NULL, NULL)", "ck_tracks_kind", id="track with no recording"),
    pytest.param(f"{_TRACK} (1, 9, 'track', 1, 'Episode')", "ck_tracks_kind", id="track with an episode title"),
    pytest.param(f"{_TRACK} (1, 9, 'episode', 1, 'Episode')", "ck_tracks_kind", id="episode with a recording"),
    pytest.param(f"{_TRACK} (1, 9, 'unknown', 1, NULL)", "ck_tracks_kind", id="unknown track with a recording"),
    pytest.param(f"{_TRACK} (1, 9, 'unknown', NULL, 'Episode')", "ck_tracks_kind", id="unknown track with a title"),
    pytest.param(
        "INSERT INTO credits (recording_id, position, artist_id) VALUES (1, -1, 1)",
        "ck_credits_position",
        id="credit at a negative position",
    ),
    pytest.param(
        "INSERT INTO recordings (song_id, title, duration_ms, local) VALUES (1, 'Anthem', -1, 0)",
        "ck_recordings_duration_ms",
        id="negative duration",
    ),
    pytest.param(
        "INSERT INTO kept_apart (recording_id, other_recording_id) VALUES (3, 1)",
        "ck_kept_apart_lower_first",
        id="kept apart with the higher ID first",
    ),
    pytest.param(
        "INSERT INTO kept_apart (recording_id, other_recording_id) VALUES (1, 1)",
        "ck_kept_apart_lower_first",
        id="kept apart from itself",
    ),
    pytest.param(f"{_ODD_NAME} 'DD Rock', NULL, NULL)", "ck_odd_names_venue_and_set_date", id="venue with no set date"),
    pytest.param(f"{_ODD_NAME} NULL, '2025-01-07', NULL)", "ck_odd_names_venue_and_set_date", id="set date, no venue"),
    pytest.param(f"{_ODD_NAME} NULL, NULL, 'Xmas')", "ck_odd_names_theme", id="theme with no venue"),
]
"""Each a row that breaks one rule, and the check that refuses it."""


@pytest.mark.parametrize("made_at", ["head", "0005"], ids=["new", "migrated"])
@pytest.mark.parametrize(("row", "check"), _AGAINST_THE_RULES)
def test_the_archive_refuses_a_row_that_cannot_be_right(tmp_path: Path, made_at: str, row: str, check: str) -> None:
    database = tmp_path / "archive.db"
    archive_at(database, made_at)
    _fill(database, _WITHIN_THE_RULES)

    with (
        open_archive(database) as archive,
        archive.engine.connect() as connection,
        pytest.raises(IntegrityError, match=rf"CHECK constraint failed: {check}\b"),
    ):
        connection.execute(text(row))


def test_an_archive_within_the_rules_is_migrated_with_its_contents_unchanged(tmp_path: Path) -> None:
    database = tmp_path / "archive.db"
    archive_at(database, "0005")
    _fill(database, _WITHIN_THE_RULES)
    before = _contents(database)

    with open_archive(database):
        pass

    assert _contents(database) == before


@pytest.mark.parametrize(("row", "check"), _AGAINST_THE_RULES)
def test_an_archive_that_already_breaks_a_rule_is_not_migrated(tmp_path: Path, row: str, check: str) -> None:
    database = tmp_path / "archive.db"
    archive_at(database, "0005")
    _fill(database, _WITHIN_THE_RULES + row)
    before = _contents(database)

    with pytest.raises(StorageError, match=rf"{re.escape(str(database))}.*{check}\b"):
        open_archive(database)

    assert _contents(database) == before
    with contextlib.closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchall() == [("0005",)]
    [backup] = _backups(tmp_path)
    assert _contents(backup) == before


def test_an_archive_that_stops_being_readable_is_a_storage_error(archive: Archive) -> None:
    archive.close()
    archive.path.write_text("not a database any more", encoding="utf-8")

    with pytest.raises(StorageError, match=re.escape(str(archive.path))):
        sets(archive, TODAY)
