"""FastAPI application for the web role. Run with: uvicorn app.main:app"""

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.auth import LoginRequired
from app.config import get_settings
from app.routes import accounts, items, ops, photos
from app.web import render

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SESSION_MAX_AGE = 14 * 24 * 3600


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="OpenCloset", docs_url=None, redoc_url=None, openapi_url=None)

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

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    for module in (ops, accounts, items, photos):
        app.include_router(module.router)
    return app


app = create_app()
