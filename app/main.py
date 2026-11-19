"""FastAPI application for the web role. Run with: uvicorn app.main:app"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import metrics
from app.auth import LoginRequired
from app.config import get_settings
from app.db import get_engine
from app.routes import accounts, discord_link, internal, items, laundry, ops, outfits, photos
from app.web import render

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SESSION_MAX_AGE = 14 * 24 * 3600


def create_app() -> FastAPI:
    settings = get_settings()
    # uvicorn configures only its own loggers; without this, app warnings (e.g. Gemini errors)
    # would be printed without level or logger name. No-op if logging is already configured.
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        metrics.register_database_collector(get_engine, settings.db_volume_bytes)
        server = metrics.start_server(settings.metrics_port)
        yield
        if server is not None:
            server.shutdown()

    app = FastAPI(
        title="OpenCloset", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        # CSRF defence on top of SameSite=Lax cookies: a browser always sends Origin
        # on cross-site POSTs, so reject any whose host differs from ours.
        if request.method in UNSAFE_METHODS and not request.url.path.startswith("/internal/"):
            origin = request.headers.get("origin")
            if origin and origin != "null" and urlsplit(origin).netloc != request.headers.get("host"):
                return PlainTextResponse("Cross-origin request blocked", status_code=403)
        return await call_next(request)

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="opencloset_session",
        max_age=SESSION_MAX_AGE,
        same_site="lax",
        https_only=settings.secure_cookies,
    )

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        if request.headers.get("hx-request"):
            return PlainTextResponse("", status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code in (404, 409) and "text/html" in request.headers.get("accept", ""):
            return render(request, "error.html", exc.status_code, status=exc.status_code, detail=exc.detail)
        return PlainTextResponse(str(exc.detail), status_code=exc.status_code, headers=exc.headers)

    # Registered last so it is the outermost middleware and times the whole request.
    app.middleware("http")(metrics.track_requests)

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    for module in (ops, internal, accounts, discord_link, items, laundry, outfits, photos):
        app.include_router(module.router)
    return app


app = create_app()
