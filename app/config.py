"""Settings read from environment variables.

The variables here are the contract between the application image and the
platform (Compose, Kustomize). See docs/contract.md.
"""

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    secure_cookies: bool
    max_upload_bytes: int
    # Outfit engine. Without an API key every outfit uses the rule-based fallback.
    gemini_api_key: str | None
    gemini_model: str
    gemini_url: str
    open_meteo_url: str
    # Prometheus metrics are served on their own port so they are not public. 0 disables.
    metrics_port: int
    # Size of the Postgres volume, reported next to the database size.
    db_volume_bytes: int
    # Shared secret for POST /internal/daily-run (DO Function / CronJob). None disables it.
    daily_run_secret: str | None
    # Discord linking and DMs; all four must be set to enable them (see discord_enabled).
    discord_client_id: str | None
    discord_client_secret: str | None
    discord_bot_token: str | None
    discord_guild_id: str | None
    discord_api_url: str
    # Base URL for links in Discord messages, e.g. https://opencloset.me
    public_url: str

    @property
    def discord_enabled(self) -> bool:
        return all((self.discord_client_id, self.discord_client_secret,
                    self.discord_bot_token, self.discord_guild_id))


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _optional(name: str) -> str | None:
    return os.environ.get(name, "").strip() or None


@lru_cache
def get_settings() -> Settings:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not set")
    secret_key = os.environ.get("SECRET_KEY")
    if not secret_key or len(secret_key) < 32:
        raise RuntimeError("SECRET_KEY must be set to at least 32 characters")
    return Settings(
        database_url=database_url,
        secret_key=secret_key,
        secure_cookies=_bool("SECURE_COOKIES", False),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip() or None,
        # gemini-2.5-flash is no longer available to new API keys (HTTP 404).
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        gemini_url=os.environ.get(
            "GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/"),
        open_meteo_url=os.environ.get(
            "OPEN_METEO_URL", "https://api.open-meteo.com/v1/forecast"
        ),
        metrics_port=int(os.environ.get("METRICS_PORT", "9100")),
        db_volume_bytes=int(os.environ.get("DB_VOLUME_BYTES", str(5 * 1024**3))),
        daily_run_secret=os.environ.get("DAILY_RUN_SECRET", "").strip() or None,
        discord_client_id=_optional("DISCORD_CLIENT_ID"),
        discord_client_secret=_optional("DISCORD_CLIENT_SECRET"),
        discord_bot_token=_optional("DISCORD_BOT_TOKEN"),
        discord_guild_id=_optional("DISCORD_GUILD_ID"),
        discord_api_url=os.environ.get("DISCORD_API_URL", "https://discord.com/api/v10").rstrip("/"),
        public_url=os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/"),
    )
