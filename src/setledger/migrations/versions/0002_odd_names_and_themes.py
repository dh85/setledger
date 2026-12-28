"""Odd names: the DJ's answers about playlists whose names looked like sets' but didn't fit, corrected names waiting to
be pushed to the provider, and the themes the DJ has confirmed.

The themes of sets already archived were imported before themes were confirmed, so they count as confirmed.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "odd_names",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("venue", sa.String(), nullable=True),
        sa.Column("set_date", sa.Date(), nullable=True),
        sa.Column("theme", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_odd_names")),
        sa.UniqueConstraint("provider", "provider_id", name=op.f("uq_odd_names_provider_provider_id")),
    )
    with op.batch_alter_table("playlists") as playlists:
        playlists.add_column(sa.Column("name_to_push", sa.String(), nullable=True))
    op.create_table(
        "themes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_themes")),
        sa.UniqueConstraint("name", name=op.f("uq_themes_name")),
    )
    op.execute("INSERT INTO themes (name) SELECT DISTINCT theme FROM sets WHERE theme IS NOT NULL ORDER BY theme")
