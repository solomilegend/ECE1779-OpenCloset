"""Postgres-backed job queues: photo cutouts (photos table) and outfits (outfits table).

A job is claimed in a short transaction with SELECT ... FOR UPDATE SKIP LOCKED: concurrent
workers skip rows another transaction has locked, so no two take the same job and no
message broker is needed. The claim sets status = 'processing', bumps attempts and records
claimed_at, then commits; the slow work (rembg, Gemini) runs outside any transaction.
A job left in 'processing' for longer than STALE_AFTER (its worker crashed or was
rescheduled) is claimable again. After MAX_ATTEMPTS a job is marked 'failed'.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import engine as rec
from app import weather
from app.models import Outfit, OutfitItem, Photo, User

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=5)


def _claimable(model, waiting: str):
    stale = func.now() - STALE_AFTER
    return or_(
        model.status == waiting,
        (model.status == "processing") & (model.claimed_at < stale),
    )


# --- Photos --------------------------------------------------------------------------------

def claim_photo(db: Session) -> tuple[int, int] | None:
    """Claim the oldest queued photo. Returns (photo_id, attempts) or None."""
    row = db.execute(
        select(Photo.photo_id)
        .where(_claimable(Photo, "queued"))
        .order_by(Photo.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        db.rollback()
        return None
    attempts = db.scalar(
        update(Photo)
        .where(Photo.photo_id == row.photo_id)
        .values(status="processing", attempts=Photo.attempts + 1, claimed_at=func.now())
        .returning(Photo.attempts)
    )
    db.commit()
    return row.photo_id, attempts


def load_original(db: Session, photo_id: int) -> bytes | None:
    data = db.scalar(select(Photo.original).where(Photo.photo_id == photo_id))
    db.commit()  # end the read transaction before the slow cutout
    return data


def finish_photo(db: Session, photo_id: int, cutout: bytes) -> None:
    db.execute(
        update(Photo)
        .where(Photo.photo_id == photo_id)
        .values(cutout=cutout, status="done", claimed_at=None)
    )
    db.commit()


def fail_photo(db: Session, photo_id: int, attempts: int) -> str:
    """Requeue the photo, or mark it failed after MAX_ATTEMPTS. Returns the new status."""
    status = "failed" if attempts >= MAX_ATTEMPTS else "queued"
    db.execute(
        update(Photo).where(Photo.photo_id == photo_id).values(status=status, claimed_at=None)
    )
    db.commit()
    return status


# --- Outfits -------------------------------------------------------------------------------

def local_today(user: User, now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(user.timezone)).date()


def claim_outfit(db: Session) -> tuple[int, int] | None:
    """Claim the oldest pending outfit (enqueued by the daily run). Returns (outfit_id, attempts)."""
    row = db.execute(
        select(Outfit.outfit_id)
        .where(_claimable(Outfit, "pending"))
        .order_by(Outfit.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if row is None:
        db.rollback()
        return None
    attempts = db.scalar(
        update(Outfit)
        .where(Outfit.outfit_id == row.outfit_id)
        .values(status="processing", attempts=Outfit.attempts + 1, claimed_at=func.now())
        .returning(Outfit.attempts)
    )
    db.commit()
    return row.outfit_id, attempts


def enqueue_daily(db: Session, now: datetime) -> int:
    """Daily run: queue today's outfit for every user whose local morning hour has arrived.

    One idempotent statement. "Today" and "the hour" are computed in each user's own time zone.
    Users who already have an outfit for their local date (from an earlier run or an on-demand
    request) are skipped by UNIQUE(user_id, date), so hourly calls, retries and a late
    catch-up run never create duplicates. Users with no clothes are skipped.
    These outfits have notify = true, so the worker DMs them once generated (app/notify.py).
    Returns the number of outfits queued.
    """
    queued = db.execute(
        text("""
            INSERT INTO outfits (user_id, date, status, notify)
            SELECT u.user_id, (CAST(:now AS timestamptz) AT TIME ZONE u.timezone)::date, 'pending', true
            FROM users u
            WHERE extract(hour FROM CAST(:now AS timestamptz) AT TIME ZONE u.timezone) >= u.morning_hour
              AND EXISTS (SELECT 1 FROM items i WHERE i.user_id = u.user_id)
            ON CONFLICT (user_id, date) DO NOTHING
            RETURNING outfit_id
        """),
        {"now": now},
    ).all()
    db.commit()
    return len(queued)


class OutfitBusy(Exception):
    """Another process (usually the worker) is generating this outfit right now."""


def claim_outfit_for_user(db: Session, user: User, day: date, regenerate: bool) -> Outfit | None:
    """On-demand path for the web pod.

    Creates today's row if needed (UNIQUE(user_id, date) keeps it to one), then claims it.
    Returns the claimed outfit to generate, or None when today's outfit is already done
    and regenerate is False. Raises OutfitBusy when it is being generated elsewhere.
    """
    db.execute(
        insert(Outfit)
        .values(user_id=user.user_id, date=day, status="pending")
        .on_conflict_do_nothing(index_elements=["user_id", "date"])
    )
    outfit = db.scalar(
        select(Outfit)
        .where(Outfit.user_id == user.user_id, Outfit.date == day)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    in_progress = outfit.status == "processing" and outfit.claimed_at is not None and (
        outfit.claimed_at > datetime.now(UTC) - STALE_AFTER
    )
    if in_progress:
        db.rollback()
        raise OutfitBusy
    if outfit.status == "done" and not regenerate:
        db.rollback()
        return None
    outfit.status = "processing"
    outfit.attempts += 1
    outfit.claimed_at = datetime.now(UTC)
    db.commit()
    return outfit


def generate_outfit(db: Session, outfit_id: int, different_from_current: bool = False) -> Outfit:
    """Run the engine for a claimed outfit and store the result.

    Reads the candidates and forecast, ends the transaction (no transaction is held during
    the Gemini call), then writes the outfit items, explanation and status in one transaction.
    """
    outfit = db.get(Outfit, outfit_id)
    user = db.get(User, outfit.user_id)
    candidates = rec.load_candidates(db, user.user_id)
    # "Suggest another": the items being replaced, so the engine picks something different.
    avoid = list(db.scalars(select(OutfitItem.item_id).where(OutfitItem.outfit_id == outfit_id))) \
        if different_from_current else None
    db.commit()

    forecast = weather.get_forecast(user.lat, user.lon, user.timezone, outfit.date)
    try:
        choice = rec.choose(candidates, forecast, avoid)
    except rec.NoOutfit as exc:
        choice = None
        explanation = str(exc)

    outfit = db.scalar(
        select(Outfit).where(Outfit.outfit_id == outfit_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    db.execute(delete(OutfitItem).where(OutfitItem.outfit_id == outfit_id))
    outfit.weather = forecast
    outfit.claimed_at = None
    outfit.worn_at = None
    if choice is None:
        outfit.status, outfit.source, outfit.model, outfit.explanation = "failed", None, None, explanation
    else:
        outfit.status = "done"
        outfit.source, outfit.model, outfit.explanation = choice.source, choice.model, choice.explanation
        db.add_all(OutfitItem(outfit_id=outfit_id, item_id=i) for i in choice.item_ids)
    db.commit()
    return outfit


def fail_outfit(db: Session, outfit_id: int, attempts: int) -> str:
    """Requeue after an unexpected error, or mark failed after MAX_ATTEMPTS."""
    status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
    values = {"status": status, "claimed_at": None}
    if status == "failed":
        values["explanation"] = "Something went wrong while preparing this outfit. Try again."
    db.execute(update(Outfit).where(Outfit.outfit_id == outfit_id).values(**values))
    db.commit()
    return status
