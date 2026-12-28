"""Unknown tracks: a position whose item wasn't available is stored as an unknown track, as the glossary names it.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE tracks SET kind = 'unknown' WHERE kind = 'unavailable'")
