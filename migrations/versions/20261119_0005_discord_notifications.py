"""Discord linking details and the outfit notification queue.

users: discord_username (shown in Settings), discord_dm_error ("DM failed" flag).
outfits: notify (DM this outfit: set by the daily run), notify_attempts, notify_after (retry
backoff); notified_at already exists and marks a successful DM.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("discord_username", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("discord_dm_error", sa.Text(), nullable=True))
    op.add_column("outfits", sa.Column("notify", sa.Boolean(), server_default="false", nullable=False))
    op.add_column(
        "outfits", sa.Column("notify_attempts", sa.SmallInteger(), server_default="0", nullable=False)
    )
    op.add_column("outfits", sa.Column("notify_after", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_outfits_notify_queue",
        "outfits",
        ["notify_after"],
        unique=False,
        postgresql_where="notify AND notified_at IS NULL AND status IN ('done', 'failed')",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_outfits_notify_queue",
        table_name="outfits",
        postgresql_where="notify AND notified_at IS NULL AND status IN ('done', 'failed')",
    )
    op.drop_column("outfits", "notify_after")
    op.drop_column("outfits", "notify_attempts")
    op.drop_column("outfits", "notify")
    op.drop_column("users", "discord_dm_error")
    op.drop_column("users", "discord_username")
