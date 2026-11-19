"""ORM models. The Alembic migrations in migrations/versions are the source of truth
for the schema; these models must match them (tests/test_schema.py checks this)."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.catalog import ITEM_STATES, JOB_STATUSES, MAX_THRESHOLD, OUTFIT_SOURCES, OUTFIT_STATUSES

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _id() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(), primary_key=True)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("morning_hour BETWEEN 0 AND 23", name="morning_hour"),
        CheckConstraint("lat IS NULL OR lat BETWEEN -90 AND 90", name="lat"),
        CheckConstraint("lon IS NULL OR lon BETWEEN -180 AND 180", name="lon"),
    )

    user_id: Mapped[int] = _id()
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    lat: Mapped[float | None] = mapped_column(Double)
    lon: Mapped[float | None] = mapped_column(Double)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="America/Toronto"
    )
    morning_hour: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="7")
    discord_user_id: Mapped[str | None] = mapped_column(String(32))
    discord_username: Mapped[str | None] = mapped_column(String(64))
    # Last DM failure shown in Settings ("DM failed"); cleared by the next successful DM.
    discord_dm_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class Photo(Base):
    """Uploaded photo. status makes this table the background-removal queue.

    The image columns are deferred so listing items never loads image bytes.
    """

    __tablename__ = "photos"
    __table_args__ = (
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        Index("ix_photos_queue", "created_at", postgresql_where="status IN ('queued', 'processing')"),
    )

    photo_id: Mapped[int] = _id()
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    original: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    cutout: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class Item(Base):
    __tablename__ = "items"
    __table_args__ = (
        CheckConstraint(_in("state", ITEM_STATES), name="state"),
        # NULL = never sent to the hamper automatically (shoes and outerwear by default).
        CheckConstraint(
            f"wear_threshold IS NULL OR wear_threshold BETWEEN 1 AND {MAX_THRESHOLD}",
            name="wear_threshold",
        ),
        CheckConstraint("wears_since_wash >= 0", name="wears_since_wash"),
    )

    item_id: Mapped[int] = _id()
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    material: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    colour: Mapped[str] = mapped_column(String(50), nullable=False, server_default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="clean")
    wears_since_wash: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    wear_threshold: Mapped[int | None] = mapped_column(SmallInteger)
    last_worn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    photo_id: Mapped[int | None] = mapped_column(
        ForeignKey("photos.photo_id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created()

    photo: Mapped[Photo | None] = relationship(lazy="joined", innerjoin=False)


class WearEvent(Base):
    __tablename__ = "wear_events"

    event_id: Mapped[int] = _id()
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), nullable=False, index=True
    )
    occurred_at: Mapped[datetime] = _created()


class WashEvent(Base):
    __tablename__ = "wash_events"

    event_id: Mapped[int] = _id()
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), nullable=False, index=True
    )
    occurred_at: Mapped[datetime] = _created()


class Outfit(Base):
    """A user's outfit for one local date. status makes this table the outfit queue."""

    __tablename__ = "outfits"
    __table_args__ = (
        UniqueConstraint("user_id", "date"),
        CheckConstraint(_in("status", OUTFIT_STATUSES), name="status"),
        CheckConstraint(f"source IS NULL OR {_in('source', OUTFIT_SOURCES)}", name="source"),
        Index("ix_outfits_queue", "created_at", postgresql_where="status IN ('pending', 'processing')"),
        Index(
            "ix_outfits_notify_queue",
            "notify_after",
            postgresql_where="notify AND notified_at IS NULL AND status IN ('done', 'failed')",
        ),
    )

    outfit_id: Mapped[int] = _id()
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    weather: Mapped[dict | None] = mapped_column(JSONB)
    source: Mapped[str | None] = mapped_column(String(16))
    model: Mapped[str | None] = mapped_column(String(64))
    explanation: Mapped[str | None] = mapped_column(Text)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the user wears the whole outfit, so it is only counted once.
    worn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Discord notification queue: outfits from the daily run are DMed once generated.
    # notified_at (above) marks success; failed sends retry after notify_after.
    notify: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    notify_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    notify_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()

    items: Mapped[list["Item"]] = relationship(
        secondary="outfit_items", order_by="Item.category", viewonly=True
    )


class OutfitItem(Base):
    __tablename__ = "outfit_items"

    outfit_id: Mapped[int] = mapped_column(
        ForeignKey("outfits.outfit_id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("items.item_id", ondelete="CASCADE"), primary_key=True, index=True
    )
