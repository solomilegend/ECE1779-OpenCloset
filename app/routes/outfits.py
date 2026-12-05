"""Today's outfit: view, generate on demand, and wear it.

The worker generates scheduled outfits; this route runs the engine in the web pod only
when the user asks before (or instead of) the scheduled run.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from sqlalchemy import select

from app import lifecycle, metrics, queues
from app.auth import DB, CurrentUser
from app.models import Outfit, OutfitItem
from app.web import flash, redirect, render

router = APIRouter()


def todays_outfit(db: DB, user) -> Outfit | None:
    return db.scalar(
        select(Outfit).where(Outfit.user_id == user.user_id, Outfit.date == queues.local_today(user))
    )


@router.get("/outfit")
def show_outfit(request: Request, db: DB, user: CurrentUser):
    outfit = todays_outfit(db, user)
    template = "_outfit.html" if request.headers.get("hx-request") else "outfit.html"
    return render(request, template, user=user, outfit=outfit, today=queues.local_today(user))


@router.post("/outfit")
def generate(
    request: Request, db: DB, user: CurrentUser, regenerate: Annotated[bool, Form()] = False
):
    try:
        outfit = queues.claim_outfit_for_user(db, user, queues.local_today(user), regenerate)
    except queues.OutfitBusy:
        flash(request, "Your outfit is being prepared; it will appear here in a moment.")
        return redirect("/outfit")
    if outfit is not None:
        try:
            outfit = queues.generate_outfit(db, outfit.outfit_id, different_from_current=regenerate)
        except Exception:
            db.rollback()
            queues.fail_outfit(db, outfit.outfit_id, queues.MAX_ATTEMPTS)
            raise
        if outfit.source:
            metrics.OUTFITS_GENERATED.labels(outfit.source, "web").inc()
    return redirect("/outfit")


@router.post("/outfit/{outfit_id}/wear")
def wear_outfit(request: Request, db: DB, user: CurrentUser, outfit_id: int):
    """Wear every item of the outfit in one transaction; it can only be worn once."""
    outfit = db.scalar(
        select(Outfit)
        .where(Outfit.outfit_id == outfit_id, Outfit.user_id == user.user_id)
        .with_for_update(of=Outfit)
    )
    if outfit is None:
        raise HTTPException(status_code=404, detail="Outfit not found")
    if outfit.status != "done":
        raise HTTPException(status_code=409, detail="This outfit isn't ready yet.")
    if outfit.worn_at is not None:
        raise HTTPException(status_code=409, detail="You already wore this outfit.")

    item_ids = db.scalars(select(OutfitItem.item_id).where(OutfitItem.outfit_id == outfit_id)).all()
    now = datetime.now(UTC)
    messages, skipped = [], []
    for item_id in sorted(item_ids):  # fixed lock order avoids deadlocks
        item = lifecycle.lock_item(db, user.user_id, item_id)
        if item is None:
            continue
        try:
            result = lifecycle.wear(db, item, now)
        except lifecycle.InvalidTransition:
            skipped.append(item.name)
            continue
        if result.to_hamper:
            messages.append(result.message)
    outfit.worn_at = now
    db.commit()

    flash(request, "Enjoy your day! Wear counts updated.")
    for message in messages:
        flash(request, message)
    if skipped:
        flash(request, f"Skipped (no longer wearable): {', '.join(skipped)}.")
    return redirect("/outfit")
