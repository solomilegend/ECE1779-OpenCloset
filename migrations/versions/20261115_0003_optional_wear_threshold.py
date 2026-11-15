"""Allow items without a wear threshold (never sent to the hamper automatically).

Shoes and boots now default to no threshold: the user puts them in the hamper. Existing
shoes/boots still on the old default of 20 wears are switched to no threshold; values a
user typed in are kept.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_items_wear_threshold"), "items", type_="check")
    op.alter_column("items", "wear_threshold", existing_type=sa.SmallInteger(), nullable=True)
    op.create_check_constraint(
        op.f("ck_items_wear_threshold"),
        "items",
        "wear_threshold IS NULL OR wear_threshold BETWEEN 1 AND 50",
    )
    op.execute(
        "UPDATE items SET wear_threshold = NULL "
        "WHERE category IN ('shoes', 'boots') AND wear_threshold = 20"
    )


def downgrade() -> None:
    op.execute("UPDATE items SET wear_threshold = 20 WHERE wear_threshold IS NULL")
    op.drop_constraint(op.f("ck_items_wear_threshold"), "items", type_="check")
    op.alter_column("items", "wear_threshold", existing_type=sa.SmallInteger(), nullable=False)
    op.create_check_constraint(
        op.f("ck_items_wear_threshold"), "items", "wear_threshold BETWEEN 1 AND 50"
    )
