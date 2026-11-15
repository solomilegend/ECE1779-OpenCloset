"""Record when an outfit was worn, so wearing it twice is rejected.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outfits", sa.Column("worn_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("outfits", "worn_at")
