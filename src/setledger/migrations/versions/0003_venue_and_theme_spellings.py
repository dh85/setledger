"""Venue and theme spellings: other spellings of a venue's name, such as a typo or a former name, or of a theme, that
the DJ has said are that venue or theme.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "venue_spellings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("venue_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["venue_id"], ["venues.id"], name=op.f("fk_venue_spellings_venue_id_venues")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_venue_spellings")),
        sa.UniqueConstraint("name", name=op.f("uq_venue_spellings_name")),
    )
    op.create_table(
        "theme_spellings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("theme_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["theme_id"], ["themes.id"], name=op.f("fk_theme_spellings_theme_id_themes")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_theme_spellings")),
        sa.UniqueConstraint("name", name=op.f("uq_theme_spellings_name")),
    )
