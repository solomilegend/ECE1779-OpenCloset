"""Serving stored photos. Only the owner can fetch a photo."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.auth import DB, CurrentUser
from app.images import media_type
from app.models import Photo
from app.web import render

router = APIRouter()


@router.get("/photos/{photo_id}")
def photo_image(
    db: DB,
    user: CurrentUser,
    photo_id: int,
    variant: Literal["best", "original", "cutout"] = "best",
):
    photo = db.scalar(
        select(Photo)
        .options(undefer(Photo.original), undefer(Photo.cutout))
        .where(Photo.photo_id == photo_id, Photo.user_id == user.user_id)
    )
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    if variant == "original":
        data = photo.original
    elif variant == "cutout":
        if photo.cutout is None:
            raise HTTPException(status_code=404, detail="No cutout yet")
        data = photo.cutout
    else:
        data = photo.cutout or photo.original
    # Photos never change once stored (a new upload makes a new photo_id), but a
    # cutout may appear later, so only the explicit variants are cached long.
    max_age = 86400 if variant != "best" else 60
    return Response(
        data,
        media_type=media_type(data),
        headers={"Cache-Control": f"private, max-age={max_age}"},
    )


@router.get("/photos/{photo_id}/status")
def photo_status(request: Request, db: DB, user: CurrentUser, photo_id: int):
    """HTMX fragment polled while a cutout is pending."""
    photo = db.scalar(
        select(Photo).where(Photo.photo_id == photo_id, Photo.user_id == user.user_id)
    )
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    return render(request, "_photo.html", photo=photo)
