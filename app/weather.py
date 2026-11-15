"""Daily forecasts from Open-Meteo (free, no API key), cached per location per hour.

The cache lives in each process (each web pod and the worker). Locations are already
rounded to about 10 km, so neighbouring users share entries, and Open-Meteo's free tier
is far above what a few processes refreshing hourly need.
A failed request returns None: recommendations still work without weather.
"""

import logging
import threading
from datetime import UTC, date, datetime
from typing import Any

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)

DAILY = (
    "temperature_2m_max,temperature_2m_min,apparent_temperature_max,"
    "apparent_temperature_min,precipitation_probability_max,precipitation_sum,weather_code"
)

# Outerwear is required when the day feels colder than this or rain/snow is likely.
COLD_FEELS_LIKE_C = 15
WET_PRECIP_PROBABILITY = 50
WET_PRECIP_MM = 1.0

_cache: dict[tuple, dict[str, Any] | None] = {}
_lock = threading.Lock()


def _summary(code: int | None) -> str:
    """Short description of a WMO weather code."""
    if code is None:
        return "unknown"
    for codes, text in (
        ((0,), "clear"),
        ((1, 2), "partly cloudy"),
        ((3,), "overcast"),
        ((45, 48), "fog"),
        (tuple(range(51, 58)), "drizzle"),
        (tuple(range(61, 68)), "rain"),
        (tuple(range(71, 78)), "snow"),
        ((80, 81, 82), "rain showers"),
        ((85, 86), "snow showers"),
        ((95, 96, 99), "thunderstorms"),
    ):
        if code in codes:
            return text
    return "unknown"


def needs_outerwear(forecast: dict[str, Any] | None) -> bool:
    if not forecast:
        return False
    return (
        forecast["feels_like_min"] < COLD_FEELS_LIKE_C
        or (forecast["precip_probability"] or 0) >= WET_PRECIP_PROBABILITY
        or (forecast["precip_mm"] or 0) >= WET_PRECIP_MM
    )


def fetch_daily(lat: float, lon: float, timezone: str, day: date) -> dict[str, Any] | None:
    """Request one day's forecast. Raises httpx errors; use get_forecast for the cached call."""
    response = httpx.get(
        get_settings().open_meteo_url,
        params={
            "latitude": lat,
            "longitude": lon,
            "daily": DAILY,
            "timezone": timezone,
            "start_date": day.isoformat(),
            "end_date": day.isoformat(),
        },
        timeout=10,
    )
    response.raise_for_status()
    daily = response.json()["daily"]

    def first(key: str):
        values = daily.get(key) or [None]
        return values[0]

    if first("temperature_2m_max") is None:
        return None
    code = first("weather_code")
    return {
        "date": day.isoformat(),
        "temp_min": round(first("temperature_2m_min")),
        "temp_max": round(first("temperature_2m_max")),
        "feels_like_min": round(first("apparent_temperature_min")),
        "feels_like_max": round(first("apparent_temperature_max")),
        "precip_probability": first("precipitation_probability_max"),
        "precip_mm": first("precipitation_sum"),
        "weather_code": code,
        "summary": _summary(code),
    }


def get_forecast(lat: float | None, lon: float | None, timezone: str, day: date) -> dict[str, Any] | None:
    """Cached forecast for the user's (rounded) location, or None if unknown/unavailable."""
    if lat is None or lon is None:
        return None
    hour = datetime.now(UTC).strftime("%Y%m%d%H")
    key = (lat, lon, timezone, day, hour)
    with _lock:
        if key in _cache:
            return _cache[key]
    try:
        forecast = fetch_daily(lat, lon, timezone, day)
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        log.warning("Open-Meteo request failed for %s,%s: %s", lat, lon, exc)
        return None  # not cached: the next request retries
    with _lock:
        # Keep only the current hour's entries.
        for old in [k for k in _cache if k[4] != hour]:
            del _cache[old]
        _cache[key] = forecast
    return forecast


def clear_cache() -> None:
    with _lock:
        _cache.clear()
