"""Wardrobe items and their photos.

Every query is scoped by the logged-in user's id; another user's item is a 404.
"""

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import DB, CurrentUser
from app.catalog import CATEGORIES, MAX_THRESHOLD
from app.config import get_settings
from app.images import InvalidImage, prepare_upload
from app.models import Item, Photo, User
from app.web import flash, redirect, render

router = APIRouter()


def get_owned_item(db: Session, user: User, item_id: int) -> Item:
    item = db.scalar(select(Item).where(Item.item_id == item_id, Item.user_id == user.user_id))
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


@dataclass
class ItemForm:
    name: str
    category: str
    colour: str
    material: str
    wear_threshold: str

    @classmethod
    def blank(cls) -> "ItemForm":
        return cls(name="", category="t_shirt", colour="", material="", wear_threshold="")

    @classmethod
    def from_item(cls, item: Item) -> "ItemForm":
        threshold = "" if item.wear_threshold is None else str(item.wear_threshold)
        return cls(item.name, item.category, item.colour, item.material, threshold)

    def validate(self) -> tuple[str | None, int | None]:
        """Return (error, threshold). A blank threshold means the category default, which is
        None (never washed automatically) for shoes."""
        self.name = self.name.strip()
        self.colour = self.colour.strip()
        self.material = self.material.strip()
        if not self.name or len(self.name) > 100:
            return "Give the item a name of up to 100 characters.", None
        if self.category not in CATEGORIES:
            return "Choose a category from the list.", None
        if len(self.colour) > 50 or len(self.material) > 50:
            return "Colour and material must be at most 50 characters.", None
        if not self.wear_threshold.strip():
            return None, CATEGORIES[self.category].default_threshold
        try:
            threshold = int(self.wear_threshold)
        except ValueError:
            return "Wears before washing must be a whole number.", None
        if not 1 <= threshold <= MAX_THRESHOLD:
            return f"Wears before washing must be between 1 and {MAX_THRESHOLD}.", None
        return None, threshold


async def read_photo(upload: UploadFile | None) -> bytes | None:
    """Read and shrink an uploaded photo. None when no file was chosen."""
    if upload is None or not upload.filename:
        return None
    limit = get_settings().max_upload_bytes
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise InvalidImage(f"Photos must be smaller than {limit // (1024 * 1024)} MB.")
    if not data:
        return None
    return prepare_upload(data)


def attach_photo(db: Session, user: User, item: Item, jpeg: bytes) -> None:
    """Store a new photo for the item (queued for background removal) and drop the old one."""
    old = item.photo
    photo = Photo(user_id=user.user_id, original=jpeg)
    db.add(photo)
    db.flush()
    item.photo_id = photo.photo_id
    item.photo = photo
    if old is not None:
        db.delete(old)


@router.get("/")
def home(request: Request):
    return redirect("/items" if request.session.get("uid") else "/login")


@router.get("/items")
def list_items(request: Request, db: DB, user: CurrentUser, category: str = ""):
    query = select(Item).where(Item.user_id == user.user_id)
    if category in CATEGORIES:
        query = query.where(Item.category == category)
    items = db.scalars(query.order_by(Item.category, Item.name)).all()
    return render(request, "items.html", user=user, items=items, category=category)


@router.get("/items/new")
def new_item_form(request: Request, user: CurrentUser):
    return render(request, "item_form.html", user=user, item=None, form=ItemForm.blank(), error=None)


@router.post("/items")
async def create_item(
    request: Request,
    db: DB,
    user: CurrentUser,
    name: Annotated[str, Form()],
    category: Annotated[str, Form()],
    colour: Annotated[str, Form()] = "",
    material: Annotated[str, Form()] = "",
    wear_threshold: Annotated[str, Form()] = "",
    photo: UploadFile | None = None,
):
    form = ItemForm(name, category, colour, material, wear_threshold)
    error, threshold = form.validate()
    jpeg = None
    if not error:
        try:
            jpeg = await read_photo(photo)
        except InvalidImage as exc:
            error = str(exc)
    if error:
        return render(request, "item_form.html", 400, user=user, item=None, form=form, error=error)

    item = Item(
        user_id=user.user_id,
        name=form.name,
        category=form.category,
        colour=form.colour,
        material=form.material,
        wear_threshold=threshold,
    )
    db.add(item)
    if jpeg is not None:
        attach_photo(db, user, item, jpeg)
    db.commit()
    flash(request, f"Added {item.name}.")
    return redirect(f"/items/{item.item_id}")


@router.get("/items/{item_id}")
def show_item(request: Request, db: DB, user: CurrentUser, item_id: int):
    item = get_owned_item(db, user, item_id)
    return render(request, "item.html", user=user, item=item)


@router.get("/items/{item_id}/edit")
def edit_item_form(request: Request, db: DB, user: CurrentUser, item_id: int):
    item = get_owned_item(db, user, item_id)
    return render(
        request, "item_form.html", user=user, item=item, form=ItemForm.from_item(item), error=None
    )


@router.post("/items/{item_id}")
async def update_item(
    request: Request,
    db: DB,
    user: CurrentUser,
    item_id: int,
    name: Annotated[str, Form()],
    category: Annotated[str, Form()],
    colour: Annotated[str, Form()] = "",
    material: Annotated[str, Form()] = "",
    wear_threshold: Annotated[str, Form()] = "",
    photo: UploadFile | None = None,
):
    item = get_owned_item(db, user, item_id)
    form = ItemForm(name, category, colour, material, wear_threshold)
    error, threshold = form.validate()
    jpeg = None
    if not error:
        try:
            jpeg = await read_photo(photo)
        except InvalidImage as exc:
            error = str(exc)
    if error:
        return render(request, "item_form.html", 400, user=user, item=item, form=form, error=error)

    item.name = form.name
    item.category = form.category
    item.colour = form.colour
    item.material = form.material
    item.wear_threshold = threshold
    if jpeg is not None:
        attach_photo(db, user, item, jpeg)
    db.commit()
    flash(request, "Saved.")
    return redirect(f"/items/{item.item_id}")


@router.post("/items/{item_id}/delete")
def delete_item(request: Request, db: DB, user: CurrentUser, item_id: int):
    item = get_owned_item(db, user, item_id)
    if item.photo is not None:
        db.delete(item.photo)
    db.delete(item)
    db.commit()
    flash(request, f"Deleted {item.name}.")
    return redirect("/items")
