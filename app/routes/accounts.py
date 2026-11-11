"""Registration, login, logout and account settings."""

from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from fastapi import APIRouter, Form, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth import (
    DB,
    MIN_PASSWORD_LENGTH,
    CurrentUser,
    hash_password,
    log_in,
    log_out,
    normalize_email,
    verify_password,
)
from app.models import User
from app.web import flash, redirect, render

router = APIRouter()


def _valid_email(email: str) -> bool:
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain and len(email) <= 320 and " " not in email


@router.get("/register")
def register_form(request: Request):
    return render(request, "register.html", email="", error=None)


@router.post("/register")
def register(
    request: Request,
    db: DB,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
):
    email = normalize_email(email)
    error = None
    if not _valid_email(email):
        error = "Enter a valid email address."
    elif len(password) < MIN_PASSWORD_LENGTH:
        error = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
    if error:
        return render(request, "register.html", 400, email=email, error=error)

    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return render(
            request, "register.html", 409, email=email,
            error="An account with that email already exists.",
        )
    log_in(request, user)
    flash(request, "Welcome to OpenCloset. Set your location in Settings for weather-aware outfits.")
    return redirect("/items")


@router.get("/login")
def login_form(request: Request):
    return render(request, "login.html", email="", error=None)


@router.post("/login")
def login(
    request: Request,
    db: DB,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
):
    email = normalize_email(email)
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(user.password_hash if user else None, password):
        return render(
            request, "login.html", 401, email=email, error="Email or password is incorrect."
        )
    log_in(request, user)
    return redirect("/items")


@router.post("/logout")
def logout(request: Request):
    log_out(request)
    return redirect("/login")


def round_coord(value: float) -> float:
    """Round to one decimal place (about 11 km), so exact locations are never stored."""
    return round(value, 1)


@router.get("/settings")
def settings_form(request: Request, user: CurrentUser):
    return render(request, "settings.html", user=user, error=None)


@router.post("/settings")
def save_settings(
    request: Request,
    db: DB,
    user: CurrentUser,
    timezone: Annotated[str, Form()],
    morning_hour: Annotated[int, Form(ge=0, le=23)],
    lat: Annotated[str, Form()] = "",
    lon: Annotated[str, Form()] = "",
):
    error = None
    try:
        ZoneInfo(timezone)
        if timezone not in available_timezones():
            raise ZoneInfoNotFoundError(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        error = "Unknown time zone. Use a name such as America/Toronto."

    new_lat = new_lon = None
    if not error and (lat.strip() or lon.strip()):
        try:
            new_lat, new_lon = float(lat), float(lon)
        except ValueError:
            error = "Enter both latitude and longitude as numbers, or leave both blank."
        else:
            if not (-90 <= new_lat <= 90 and -180 <= new_lon <= 180):
                error = "Latitude must be between -90 and 90 and longitude between -180 and 180."

    if error:
        return render(request, "settings.html", 400, user=user, error=error)

    user.timezone = timezone
    user.morning_hour = morning_hour
    user.lat = round_coord(new_lat) if new_lat is not None else None
    user.lon = round_coord(new_lon) if new_lon is not None else None
    db.commit()
    flash(request, "Settings saved.")
    return redirect("/settings")
