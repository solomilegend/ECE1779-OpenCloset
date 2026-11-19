"""Tests run against a real Postgres database named by TEST_DATABASE_URL.

The database is migrated with Alembic once per run and emptied before each test.
"""

import io
import os

import httpx

import pytest
from PIL import Image
from sqlalchemy import create_engine, text

TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://opencloset:dev@localhost:55432/opencloset_test"
)
os.environ["DATABASE_URL"] = TEST_DB
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-123"
os.environ["METRICS_PORT"] = "0"  # no metrics server in tests
os.environ.pop("GEMINI_API_KEY", None)  # tests never call the real Gemini API
os.environ["DAILY_RUN_SECRET"] = "test-daily-run-secret"
# Fake Discord app; tests/test_discord.py serves the API with httpx.MockTransport.
os.environ.update({
    "DISCORD_CLIENT_ID": "client-id", "DISCORD_CLIENT_SECRET": "client-secret",
    "DISCORD_BOT_TOKEN": "bot-token", "DISCORD_GUILD_ID": "guild-1",
    "DISCORD_API_URL": "https://discord.test/api", "PUBLIC_URL": "https://opencloset.test",
})

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import get_engine, normalize_url  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(__file__))


def _ensure_database(url: str) -> None:
    base, _, name = normalize_url(url).rpartition("/")
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name})
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated_db():
    _ensure_database(TEST_DB)
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def clean_tables():
    from app import discord, weather

    weather.clear_cache()
    discord._transport = httpx.MockTransport(  # no test may reach the real Discord
        lambda request: httpx.Response(599, json={"message": "unexpected Discord call"}))
    with get_engine().begin() as conn:
        conn.execute(text(
            "TRUNCATE users, photos, items, wear_events, wash_events, outfits, outfit_items "
            "RESTART IDENTITY CASCADE"
        ))
    yield


@pytest.fixture
def client():
    from app.main import app

    return TestClient(app)


def register(client: TestClient, email: str = "a@example.com", password: str = "password123"):
    return client.post("/register", data={"email": email, "password": password})


@pytest.fixture
def logged_in(client):
    register(client)
    return client


def make_image(width=1600, height=1200, fmt="PNG", mode="RGB") -> bytes:
    img = Image.new(mode, (width, height), "navy" if mode == "RGB" else (0, 0, 128, 128))
    out = io.BytesIO()
    img.save(out, format=fmt)
    return out.getvalue()
