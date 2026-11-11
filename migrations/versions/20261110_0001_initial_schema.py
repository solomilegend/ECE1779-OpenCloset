"""Initial schema: users, photos, items, wear and wash events, outfits.

Revision ID: 0001
Revises:
Create Date: 2026-11-10 18:45:34.201997
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0001'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('users',
    sa.Column('user_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('password_hash', sa.Text(), nullable=False),
    sa.Column('lat', sa.Double(), nullable=True),
    sa.Column('lon', sa.Double(), nullable=True),
    sa.Column('timezone', sa.String(length=64), server_default='America/Toronto', nullable=False),
    sa.Column('morning_hour', sa.SmallInteger(), server_default='7', nullable=False),
    sa.Column('discord_user_id', sa.String(length=32), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('lat IS NULL OR lat BETWEEN -90 AND 90', name=op.f('ck_users_lat')),
    sa.CheckConstraint('lon IS NULL OR lon BETWEEN -180 AND 180', name=op.f('ck_users_lon')),
    sa.CheckConstraint('morning_hour BETWEEN 0 AND 23', name=op.f('ck_users_morning_hour')),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_users')),
    sa.UniqueConstraint('email', name=op.f('uq_users_email'))
    )
    op.create_table('outfits',
    sa.Column('outfit_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
    sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('weather', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=True),
    sa.Column('model', sa.String(length=64), nullable=True),
    sa.Column('explanation', sa.Text(), nullable=True),
    sa.Column('notified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("source IS NULL OR source IN ('gemini', 'fallback')", name=op.f('ck_outfits_source')),
    sa.CheckConstraint("status IN ('pending', 'processing', 'done', 'failed')", name=op.f('ck_outfits_status')),
    sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], name=op.f('fk_outfits_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('outfit_id', name=op.f('pk_outfits')),
    sa.UniqueConstraint('user_id', 'date', name=op.f('uq_outfits_user_id_date'))
    )
    op.create_index('ix_outfits_queue', 'outfits', ['created_at'], unique=False, postgresql_where="status IN ('pending', 'processing')")
    op.create_table('photos',
    sa.Column('photo_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('original', sa.LargeBinary(), nullable=False),
    sa.Column('cutout', sa.LargeBinary(), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='queued', nullable=False),
    sa.Column('attempts', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('queued', 'processing', 'done', 'failed')", name=op.f('ck_photos_status')),
    sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], name=op.f('fk_photos_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('photo_id', name=op.f('pk_photos'))
    )
    op.create_index('ix_photos_queue', 'photos', ['created_at'], unique=False, postgresql_where="status IN ('queued', 'processing')")
    op.create_index(op.f('ix_photos_user_id'), 'photos', ['user_id'], unique=False)
    # Photos are already-compressed JPEG/PNG: store them out of line without
    # wasting CPU on TOAST compression.
    op.execute("ALTER TABLE photos ALTER COLUMN original SET STORAGE EXTERNAL")
    op.execute("ALTER TABLE photos ALTER COLUMN cutout SET STORAGE EXTERNAL")
    op.create_table('items',
    sa.Column('item_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('category', sa.String(length=32), nullable=False),
    sa.Column('material', sa.String(length=50), server_default='', nullable=False),
    sa.Column('colour', sa.String(length=50), server_default='', nullable=False),
    sa.Column('state', sa.String(length=16), server_default='clean', nullable=False),
    sa.Column('wears_since_wash', sa.SmallInteger(), server_default='0', nullable=False),
    sa.Column('wear_threshold', sa.SmallInteger(), nullable=False),
    sa.Column('last_worn_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('photo_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("state IN ('clean', 'worn', 'in_hamper', 'washing')", name=op.f('ck_items_state')),
    sa.CheckConstraint('wear_threshold BETWEEN 1 AND 50', name=op.f('ck_items_wear_threshold')),
    sa.CheckConstraint('wears_since_wash >= 0', name=op.f('ck_items_wears_since_wash')),
    sa.ForeignKeyConstraint(['photo_id'], ['photos.photo_id'], name=op.f('fk_items_photo_id_photos'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['users.user_id'], name=op.f('fk_items_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('item_id', name=op.f('pk_items'))
    )
    op.create_index(op.f('ix_items_user_id'), 'items', ['user_id'], unique=False)
    op.create_table('outfit_items',
    sa.Column('outfit_id', sa.BigInteger(), nullable=False),
    sa.Column('item_id', sa.BigInteger(), nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['items.item_id'], name=op.f('fk_outfit_items_item_id_items'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['outfit_id'], ['outfits.outfit_id'], name=op.f('fk_outfit_items_outfit_id_outfits'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('outfit_id', 'item_id', name=op.f('pk_outfit_items'))
    )
    op.create_index(op.f('ix_outfit_items_item_id'), 'outfit_items', ['item_id'], unique=False)
    op.create_table('wash_events',
    sa.Column('event_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('item_id', sa.BigInteger(), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['items.item_id'], name=op.f('fk_wash_events_item_id_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('event_id', name=op.f('pk_wash_events'))
    )
    op.create_index(op.f('ix_wash_events_item_id'), 'wash_events', ['item_id'], unique=False)
    op.create_table('wear_events',
    sa.Column('event_id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('item_id', sa.BigInteger(), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['item_id'], ['items.item_id'], name=op.f('fk_wear_events_item_id_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('event_id', name=op.f('pk_wear_events'))
    )
    op.create_index(op.f('ix_wear_events_item_id'), 'wear_events', ['item_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_wear_events_item_id'), table_name='wear_events')
    op.drop_table('wear_events')
    op.drop_index(op.f('ix_wash_events_item_id'), table_name='wash_events')
    op.drop_table('wash_events')
    op.drop_index(op.f('ix_outfit_items_item_id'), table_name='outfit_items')
    op.drop_table('outfit_items')
    op.drop_index(op.f('ix_items_user_id'), table_name='items')
    op.drop_table('items')
    op.drop_index(op.f('ix_photos_user_id'), table_name='photos')
    op.drop_index('ix_photos_queue', table_name='photos', postgresql_where="status IN ('queued', 'processing')")
    op.drop_table('photos')
    op.drop_index('ix_outfits_queue', table_name='outfits', postgresql_where="status IN ('pending', 'processing')")
    op.drop_table('outfits')
    op.drop_table('users')
