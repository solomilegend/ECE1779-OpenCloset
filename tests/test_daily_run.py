import importlib.util
import io
import json
import os
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app import queues, worker
from app.config import get_settings
from app.db import _session_factory, get_engine
from app.routes import internal
from tests.conftest import ROOT, register
from tests.test_engine import dress
from tests.test_items import add_item, scalar
from tests.test_worker import png_cutout

SECRET = {"X-Daily-Run-Secret": "test-daily-run-secret"}


def set_user(email, timezone, morning_hour):
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE users SET timezone = :tz, morning_hour = :h WHERE email = :e"),
                     {"tz": timezone, "h": morning_hour, "e": email})


def enqueue_at(iso: str) -> int:
    with _session_factory()() as db:
        return queues.enqueue_daily(db, datetime.fromisoformat(iso))


# --- Endpoint ------------------------------------------------------------------------------

def test_requires_the_shared_secret(client):
    assert client.post("/internal/daily-run").status_code == 401
    assert client.post("/internal/daily-run", headers={"X-Daily-Run-Secret": "wrong"}).status_code == 401


def test_disabled_without_a_configured_secret(client, monkeypatch):
    monkeypatch.setattr(internal, "get_settings", lambda: replace(get_settings(), daily_run_secret=None))
    assert client.post("/internal/daily-run", headers=SECRET).status_code == 503


def test_cross_site_origin_header_does_not_block_internal_calls(client):
    r = client.post("/internal/daily-run", headers={**SECRET, "Origin": "https://elsewhere.example"})
    assert r.status_code == 202


def test_daily_run_queues_then_worker_generates(logged_in):
    dress(logged_in)
    set_user("a@example.com", "UTC", 0)  # morning hour always arrived
    r = logged_in.post("/internal/daily-run", headers=SECRET)
    assert r.status_code == 202 and r.json()["queued"] == 1
    assert scalar("SELECT status FROM outfits") == "pending"

    # Repeated calls (hourly runs, retries) never duplicate.
    assert logged_in.post("/internal/daily-run", headers=SECRET).json()["queued"] == 0

    assert worker.run_once(png_cutout) is True
    assert scalar("SELECT status || ':' || source FROM outfits") == "done:fallback"
    assert "Grey jeans" in logged_in.get("/outfit").text


# --- Who gets an outfit, and for which date ------------------------------------------------

def test_only_users_whose_local_morning_has_arrived(client):
    for email, tz, hour in [("toronto@example.com", "America/Toronto", 7),
                            ("tokyo@example.com", "Asia/Tokyo", 7),
                            ("empty@example.com", "UTC", 0)]:
        register(client, email)
        if email != "empty@example.com":
            add_item(client)  # users without clothes are skipped
        client.post("/logout")
        set_user(email, tz, hour)

    # 11:30 UTC = 06:30 in Toronto (not yet), 20:30 in Tokyo (yes).
    assert enqueue_at("2026-11-17T11:30:00+00:00") == 1
    assert scalar("SELECT u.email || ' ' || o.date FROM outfits o JOIN users u USING (user_id)") == (
        "tokyo@example.com 2026-11-17")

    # 12:30 UTC = 07:30 in Toronto: its morning has arrived; Tokyo already has today's outfit.
    assert enqueue_at("2026-11-17T12:30:00+00:00") == 1
    # 15:30 UTC = 00:30 on Nov 18 in Tokyo, but before 07:00 there: nothing new.
    assert enqueue_at("2026-11-17T15:30:00+00:00") == 0
    # 22:30 UTC = 07:30 on Nov 18 in Tokyo: the next local day's outfit.
    assert enqueue_at("2026-11-17T22:30:00+00:00") == 1
    dates = scalar("SELECT string_agg(u.email || ' ' || o.date, ', ' ORDER BY o.outfit_id) "
                   "FROM outfits o JOIN users u USING (user_id)")
    assert dates == ("tokyo@example.com 2026-11-17, toronto@example.com 2026-11-17, "
                     "tokyo@example.com 2026-11-18")


def test_on_demand_outfit_is_not_replaced(logged_in):
    dress(logged_in)
    set_user("a@example.com", "UTC", 0)
    logged_in.post("/outfit")  # the user asked early
    assert enqueue_at(datetime.now(UTC).isoformat()) == 0
    assert scalar("SELECT count(*) FROM outfits") == 1


# --- The DigitalOcean Function code --------------------------------------------------------

def load_function():
    path = os.path.join(ROOT, "functions", "packages", "opencloset", "daily-run", "__main__.py")
    spec = importlib.util.spec_from_file_location("daily_run_function", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode())
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def function(monkeypatch):
    monkeypatch.setenv("DAILY_RUN_URL", "https://opencloset.example/internal/daily-run")
    monkeypatch.setenv("DAILY_RUN_SECRET", "s3cret")
    return load_function()


def test_function_posts_with_the_secret(function, monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout):
        seen.update(url=request.full_url, method=request.get_method(),
                    secret=request.get_header("X-daily-run-secret"), timeout=timeout)
        return FakeResponse(202, {"queued": 3, "at": "2026-11-17T12:00:00+00:00"})

    monkeypatch.setattr(function.urllib.request, "urlopen", fake_urlopen)
    result = function.main({})
    assert result == {"body": {"status": 202, "queued": 3, "at": "2026-11-17T12:00:00+00:00"}}
    assert seen == {"url": "https://opencloset.example/internal/daily-run", "method": "POST",
                    "secret": "s3cret", "timeout": 20}


def test_function_fails_loudly(function, monkeypatch):
    def unauthorized(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(b"Invalid daily-run secret"))

    monkeypatch.setattr(function.urllib.request, "urlopen", unauthorized)
    with pytest.raises(RuntimeError, match="HTTP 401 Invalid daily-run secret"):
        function.main({})

    monkeypatch.delenv("DAILY_RUN_SECRET")
    with pytest.raises(RuntimeError, match="must be set"):
        function.main({})
