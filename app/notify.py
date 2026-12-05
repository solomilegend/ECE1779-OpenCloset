"""Discord notifications for daily outfits (the third worker queue).

Outfits queued by the daily run have notify = true. Once the worker has generated one (status
done, or failed with a reason such as "no clean shoes"), it is DMed to the user if they linked
Discord. Each DM shows the outfit's photos as one collage image (background-removed cutouts
where available) and carries a laundry reminder listing what is waiting in the hamper.

A notification is claimed like any other job (FOR UPDATE SKIP LOCKED); the claim bumps
notify_attempts and pushes notify_after a few minutes out as a lease, so a crashed worker's send
is retried later. Sending never regenerates the outfit:
- success           -> notified_at = now, the user's "DM failed" flag is cleared
- temporary failure -> retried after an increasing delay, up to MAX_ATTEMPTS
- permanent failure (DMs blocked, left the server) or attempts exhausted
                    -> stop, and flag "DM failed" on the user's Settings page
Only the outfit for the user's local today is sent, so linking Discord later doesn't deliver
yesterday's outfit, and a DM still retrying after the user's midnight is dropped.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, undefer

from app import discord, metrics
from app.catalog import CATEGORIES, SLOTS
from app.config import get_settings
from app.images import outfit_collage
from app.models import Item, Outfit, Photo, User

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=5)


def backoff(attempts: int) -> timedelta:
    """1, 2, 4, 8 ... minutes after the n-th failed attempt."""
    return timedelta(minutes=2 ** (attempts - 1))


def claim_notification(db: Session) -> tuple[int, int] | None:
    """Claim the next outfit whose DM is due. Returns (outfit_id, attempts) or None."""
    if not get_settings().discord_enabled:
        return None
    row = db.execute(text("""
        SELECT o.outfit_id
        FROM outfits o JOIN users u ON u.user_id = o.user_id
        WHERE o.notify AND o.notified_at IS NULL AND o.status IN ('done', 'failed')
          AND o.notify_attempts < :max_attempts
          AND (o.notify_after IS NULL OR o.notify_after <= now())
          AND u.discord_user_id IS NOT NULL
          -- Only the outfit for the user's own local today: linking Discord later (or a retry
          -- that runs past midnight) never delivers an older outfit.
          AND o.date = (now() AT TIME ZONE u.timezone)::date
        ORDER BY o.notify_after NULLS FIRST, o.outfit_id
        LIMIT 1
        FOR UPDATE OF o SKIP LOCKED
    """), {"max_attempts": MAX_ATTEMPTS}).first()
    if row is None:
        db.rollback()
        return None
    attempts = db.scalar(
        update(Outfit)
        .where(Outfit.outfit_id == row.outfit_id)
        .values(notify_attempts=Outfit.notify_attempts + 1, notify_after=func.now() + LEASE)
        .returning(Outfit.notify_attempts)
    )
    db.commit()
    return row.outfit_id, attempts


def outfit_message(outfit: Outfit, hamper: list[Item], public_url: str) -> str:
    day = outfit.date.strftime("%A, %B %-d")
    lines = []
    if outfit.status == "done":
        lines.append(f"**Today's outfit** · {day}")
        for item in outfit.items:
            detail = ", ".join(p for p in (CATEGORIES[item.category].label, item.colour) if p)
            lines.append(f"• {item.name} ({detail})")
        if outfit.explanation:
            lines.append(f"> {outfit.explanation}")
        w = outfit.weather
        if w:
            lines.append(f"{w['summary'].capitalize()}, {w['temp_min']}–{w['temp_max']} °C "
                         f"(feels like {w['feels_like_min']}–{w['feels_like_max']} °C)")
    else:
        lines.append(f"**No outfit today** · {day}")
        lines.append(outfit.explanation or "Couldn't pick an outfit.")
    if hamper:
        names = ", ".join(i.name for i in hamper[:8]) + (" …" if len(hamper) > 8 else "")
        count = f"{len(hamper)} item{'s' if len(hamper) != 1 else ''}"
        lines.append(f"🧺 Laundry: {count} in the hamper ({names}). Time for a wash?")
    lines.append(f"{public_url}/outfit")
    return "\n".join(lines)


def outfit_image(db: Session, outfit: Outfit) -> tuple[str, bytes] | None:
    """Collage of the outfit's item photos (cutout if ready, else original), or None.

    Items without a photo are left out; a broken image never blocks the DM (text only).
    """
    if outfit.status != "done":
        return None
    items = sorted(outfit.items, key=lambda i: (SLOTS.index(CATEGORIES[i.category].slot), i.name))
    photo_ids = [i.photo_id for i in items if i.photo_id]
    if not photo_ids:
        return None
    photos = {
        p.photo_id: p.cutout or p.original
        for p in db.scalars(select(Photo).options(undefer(Photo.original), undefer(Photo.cutout))
                            .where(Photo.photo_id.in_(photo_ids)))
    }
    tiles = [(photos[i.photo_id], i.name) for i in items if i.photo_id in photos]
    try:
        return f"outfit-{outfit.date.isoformat()}.jpg", outfit_collage(tiles)
    except Exception as exc:  # e.g. an unreadable stored image
        log.warning("outfit %d collage failed, sending text only: %s", outfit.outfit_id, exc)
        return None


def send_outfit_notification(db: Session, outfit_id: int, attempts: int) -> str:
    """DM a claimed outfit. Returns "sent", "retry" or "failed"."""
    outfit = db.get(Outfit, outfit_id)
    user = db.get(User, outfit.user_id)
    hamper = db.scalars(
        select(Item).where(Item.user_id == user.user_id, Item.state == "in_hamper").order_by(Item.name)
    ).all()
    message = outfit_message(outfit, hamper, get_settings().public_url)
    image = outfit_image(db, outfit)
    discord_id = user.discord_user_id
    db.commit()  # no transaction is held during the HTTP calls

    try:
        discord.send_dm(discord_id, message, image)
    except discord.DiscordError as exc:
        give_up = exc.permanent or attempts >= MAX_ATTEMPTS
        values = {"notify_after": func.now() + backoff(attempts)}
        if give_up:
            values["notify_attempts"] = MAX_ATTEMPTS
        db.execute(update(Outfit).where(Outfit.outfit_id == outfit_id).values(**values))
        if give_up:
            db.execute(update(User).where(User.user_id == user.user_id)
                       .values(discord_dm_error=str(exc)[:500]))
        db.commit()
        result = "failed" if give_up else "retry"
        log.warning("Discord DM for outfit %d attempt %d %s: %s", outfit_id, attempts, result, exc)
        metrics.DISCORD_DMS.labels("outfit", result).inc()
        return result

    db.execute(update(Outfit).where(Outfit.outfit_id == outfit_id)
               .values(notified_at=datetime.now(UTC), notify_after=None))
    db.execute(update(User).where(User.user_id == user.user_id).values(discord_dm_error=None))
    db.commit()
    log.info("Discord DM sent for outfit %d", outfit_id)
    metrics.DISCORD_DMS.labels("outfit", "sent").inc()
    return "sent"
