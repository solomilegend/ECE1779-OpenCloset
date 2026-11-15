"""Jackets and coats default to no wear threshold (the user decides when to wash them).

Data-only: existing jackets/coats still on the old defaults (jacket 10, coat 15) are switched
to no threshold; values a user typed in are kept.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE items SET wear_threshold = NULL "
        "WHERE (category = 'jacket' AND wear_threshold = 10) "
        "OR (category = 'coat' AND wear_threshold = 15)"
    )


def downgrade() -> None:
    op.execute("UPDATE items SET wear_threshold = 10 WHERE category = 'jacket' AND wear_threshold IS NULL")
    op.execute("UPDATE items SET wear_threshold = 15 WHERE category = 'coat' AND wear_threshold IS NULL")
