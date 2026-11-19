"""Shared helpers for HTML routes."""

from pathlib import Path

from fastapi import Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.catalog import CATEGORIES, SLOTS

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(CATEGORIES=CATEGORIES, SLOTS=SLOTS)


def render(request: Request, name: str, status_code: int = 200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    """303 so the browser follows a POST with a GET."""
    return RedirectResponse(url, status_code=303)


def flash(request: Request, message: str) -> None:
    request.session.setdefault("flash", []).append(message)


def pop_flashes(request: Request) -> list[str]:
    return request.session.pop("flash", [])


templates.env.globals["pop_flashes"] = pop_flashes


def discord_enabled() -> bool:
    from app.config import get_settings

    return get_settings().discord_enabled


templates.env.globals["discord_enabled"] = discord_enabled
