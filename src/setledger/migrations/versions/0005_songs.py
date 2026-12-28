"""Songs: every recording is of a song, a local file is marked as one, and the DJ can keep two recordings' songs apart.

Each recording archived before songs is its own song: the next import groups those that are one song automatically.
A recording archived with no provider ID is a local file, since only local files come without one.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "songs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_songs")),
    )
    with op.batch_alter_table("recordings") as recordings:
        recordings.add_column(sa.Column("song_id", sa.Integer(), nullable=True))
        recordings.add_column(sa.Column("local", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("INSERT INTO songs (id) SELECT id FROM recordings")
    op.execute(
        "UPDATE recordings SET song_id = id,"
        " local = NOT EXISTS (SELECT 1 FROM recording_ids WHERE recording_ids.recording_id = recordings.id)"
    )
    with op.batch_alter_table("recordings") as recordings:
        recordings.alter_column("song_id", existing_type=sa.Integer(), nullable=False)
        recordings.alter_column("local", existing_type=sa.Boolean(), server_default=None)
        recordings.create_foreign_key(op.f("fk_recordings_song_id_songs"), "songs", ["song_id"], ["id"])
    op.create_table(
        "kept_apart",
        sa.Column("recording_id", sa.Integer(), nullable=False),
        sa.Column("other_recording_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["recording_id"], ["recordings.id"], name=op.f("fk_kept_apart_recording_id_recordings")
        ),
        sa.ForeignKeyConstraint(
            ["other_recording_id"], ["recordings.id"], name=op.f("fk_kept_apart_other_recording_id_recordings")
        ),
        sa.PrimaryKeyConstraint("recording_id", "other_recording_id", name=op.f("pk_kept_apart")),
    )
