"""Checks: the database refuses positions, durations, kinds, kept-apart pairs and odd-name answers that can't be right.

An archive that already breaks one isn't migrated, as repairing it would mean guessing what was played.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("recordings") as recordings:
        recordings.create_check_constraint(op.f("ck_recordings_duration_ms"), "duration_ms >= 0")
    with op.batch_alter_table("kept_apart") as kept_apart:
        kept_apart.create_check_constraint(op.f("ck_kept_apart_lower_first"), "recording_id < other_recording_id")
    with op.batch_alter_table("credits") as credited:
        credited.create_check_constraint(op.f("ck_credits_position"), "position >= 0")
    with op.batch_alter_table("tracks") as tracks:
        tracks.create_check_constraint(op.f("ck_tracks_position"), "position >= 0")
        tracks.create_check_constraint(
            op.f("ck_tracks_kind"),
            "(kind = 'track' AND recording_id IS NOT NULL AND episode_title IS NULL)"
            " OR (kind = 'episode' AND recording_id IS NULL)"
            " OR (kind = 'unknown' AND recording_id IS NULL AND episode_title IS NULL)",
        )
    with op.batch_alter_table("odd_names") as odd_names:
        odd_names.create_check_constraint(
            op.f("ck_odd_names_venue_and_set_date"), "(venue IS NULL) = (set_date IS NULL)"
        )
        odd_names.create_check_constraint(op.f("ck_odd_names_theme"), "theme IS NULL OR venue IS NOT NULL")
