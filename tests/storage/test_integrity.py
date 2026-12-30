"""What the archive refuses to hold, and refusing to migrate one that already breaks its rules."""

import contextlib
import re
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from support import archive_at, tables
from support import backups_in as _backups

from setledger.storage import StorageError, open_archive


def test_the_archive_refuses_a_track_in_a_set_it_does_not_hold(tmp_path: Path) -> None:
    with (
        open_archive(tmp_path / "archive.db") as archive,
        archive.engine.connect() as connection,
        pytest.raises(IntegrityError, match="FOREIGN KEY"),
    ):
        connection.execute(text("INSERT INTO tracks (set_id, position, kind) VALUES (1, 0, 'unknown')"))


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
            for table in tables(database) - {"alembic_version"}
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
