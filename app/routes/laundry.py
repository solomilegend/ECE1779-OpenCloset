"""Lifecycle actions on items and the laundry page.

Invalid transitions (e.g. wearing an item that is in the wash) return 409.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Request
from sqlalchemy import select

from app import lifecycle
from app.auth import DB, CurrentUser
from app.models import Item
from app.web import flash, redirect, render

router = APIRouter()

Action = Literal["wear", "hamper", "wash", "finish"]


def safe_next(next_url: str, default: str) -> str:
    """Only allow redirects back into this site (no //evil.example)."""
    if next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return default


@router.post("/items/{item_id}/lifecycle/{action}")
def item_action(
    request: Request,
    db: DB,
    user: CurrentUser,
    item_id: int,
    action: Action,
    next: Annotated[str, Form()] = "",
):
    item = lifecycle.lock_item(db, user.user_id, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    try:
        result = lifecycle.ACTIONS[action](db, item)
    except lifecycle.InvalidTransition as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    flash(request, result.message)
    return redirect(safe_next(next, f"/items/{item_id}"))


@router.get("/laundry")
def laundry(request: Request, db: DB, user: CurrentUser):
    items = db.scalars(
        select(Item)
        .where(Item.user_id == user.user_id, Item.state.in_(("in_hamper", "washing")))
        .order_by(Item.category, Item.name)
    ).all()
    return render(
        request,
        "laundry.html",
        user=user,
        hamper=[i for i in items if i.state == "in_hamper"],
        washing=[i for i in items if i.state == "washing"],
    )


def _bulk(db: DB, user_id: int, state: str, transition) -> int:
    """Apply a transition to every item of the user in `state`, in one transaction."""
    items = db.scalars(
        select(Item)
        .where(Item.user_id == user_id, Item.state == state)
        .with_for_update(of=Item)
        .execution_options(populate_existing=True)
    ).all()
    for item in items:
        transition(db, item)
    db.commit()
    return len(items)


@router.post("/laundry/wash")
def wash_all(request: Request, db: DB, user: CurrentUser):
    n = _bulk(db, user.user_id, "in_hamper", lifecycle.start_wash)
    flash(request, f"Started a wash with {n} item{'s' if n != 1 else ''}." if n else "The hamper is empty.")
    return redirect("/laundry")


@router.post("/laundry/finish")
def finish_all(request: Request, db: DB, user: CurrentUser):
    n = _bulk(db, user.user_id, "washing", lifecycle.finish_wash)
    flash(request, f"{n} item{'s are' if n != 1 else ' is'} clean again." if n else "Nothing is in the wash.")
    return redirect("/laundry")
