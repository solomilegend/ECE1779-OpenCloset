"""Outfit recommendation engine (proposal section 2.5).

Code runs before and after the LLM call:

1. Filter   candidates are the user's clean items and worn items below their threshold.
2. Prompt   Gemini gets compact JSON: item id, category, slot, colour, material, days since
            worn and wears left, plus the forecast. No photos, item names or location.
3. Validate every id must be a candidate, one item per required slot (top, bottom, shoes,
            plus outerwear when cold or wet). An invalid answer is retried once.
4. Fallback if the retry fails, or Gemini is unconfigured, unavailable or over quota, pick
            the least recently worn candidate per slot (source = "fallback").
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import weather as weather_mod
from app.catalog import CATEGORIES
from app.config import get_settings
from app.lifecycle import WEARABLE
from app.models import Item

log = logging.getLogger(__name__)

BASE_SLOTS = ("top", "bottom", "shoes")
GEMINI_TIMEOUT_S = 20


class NoOutfit(Exception):
    """The wardrobe has no wearable item for a required slot."""


class GeminiUnavailable(Exception):
    """Network error or HTTP error from Gemini (404 retired model, 400/403 bad key, 429 quota)."""


class GeminiNotConfigured(GeminiUnavailable):
    """No GEMINI_API_KEY: the fallback is the intended behaviour, not an error."""


def _describe_http_error(exc: httpx.HTTPError) -> str:
    """'HTTP 404 Not Found: <Google's error message>' or the transport error. Never the key."""
    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text[:300]
        return f"HTTP {response.status_code} {response.reason_phrase}: {message}"
    return f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True)
class Candidate:
    item_id: int
    name: str  # shown to the user in fallback explanations; never sent to Gemini
    category: str
    slot: str
    colour: str
    material: str
    days_since_worn: int | None
    wears_left: int | None  # None: no wear threshold (e.g. shoes, outerwear), washed when the user decides
    last_worn_at: datetime | None

    def for_prompt(self) -> dict[str, Any]:
        return {
            "id": self.item_id,
            "category": CATEGORIES[self.category].label,
            "slot": self.slot,
            "colour": self.colour or None,
            "material": self.material or None,
            "days_since_worn": self.days_since_worn,
            "wears_left_before_wash": self.wears_left,
        }


@dataclass(frozen=True)
class Choice:
    item_ids: list[int]
    explanation: str
    source: str  # "gemini" or "fallback"
    model: str | None = None


# --- 1. Filter -----------------------------------------------------------------------------

def load_candidates(db: Session, user_id: int, now: datetime | None = None) -> list[Candidate]:
    now = now or datetime.now(UTC)
    items = db.scalars(
        select(Item).where(
            Item.user_id == user_id,
            Item.state.in_(WEARABLE),
            # A NULL threshold means "never automatically": always wearable while clean/worn.
            or_(Item.wear_threshold.is_(None), Item.wears_since_wash < Item.wear_threshold),
        )
    ).all()
    return [
        Candidate(
            item_id=i.item_id,
            name=i.name,
            category=i.category,
            slot=CATEGORIES[i.category].slot,
            colour=i.colour,
            material=i.material,
            days_since_worn=(now - i.last_worn_at).days if i.last_worn_at else None,
            wears_left=None if i.wear_threshold is None else i.wear_threshold - i.wears_since_wash,
            last_worn_at=i.last_worn_at,
        )
        for i in items
        if i.category in CATEGORIES
    ]


def required_slots(candidates: list[Candidate], forecast: dict | None) -> list[str]:
    """Slots the outfit must fill. Raises NoOutfit if a base slot has no candidate."""
    have = {c.slot for c in candidates}
    missing = [s for s in BASE_SLOTS if s not in have]
    if missing:
        raise NoOutfit(
            "No outfit today: you have no clean "
            + " or ".join({"top": "tops", "bottom": "bottoms", "shoes": "shoes"}[s] for s in missing)
            + ". Add some or finish a wash."
        )
    slots = list(BASE_SLOTS)
    if weather_mod.needs_outerwear(forecast) and "outerwear" in have:
        slots.append("outerwear")
    return slots


# --- 3. Validate ---------------------------------------------------------------------------

def can_differ(candidates: list[Candidate], slots: list[str], avoid: list[int]) -> bool:
    """True if some required slot has a candidate that wasn't in the previous outfit."""
    return any(c.slot in slots and c.item_id not in avoid for c in candidates)


def validate(item_ids: Any, candidates: list[Candidate], slots: list[str],
             avoid: list[int] | None = None) -> str | None:
    """Return a description of what is wrong with the selection, or None if it is valid.

    avoid: the previous outfit's item ids ("Suggest another"); repeating it exactly is invalid
    when the wardrobe allows anything else.
    """
    if not isinstance(item_ids, list) or not all(isinstance(i, int) for i in item_ids):
        return "item_ids must be a list of integers"
    by_id = {c.item_id: c for c in candidates}
    unknown = [i for i in item_ids if i not in by_id]
    if unknown:
        return f"ids {unknown} are not in the candidate list"
    if len(set(item_ids)) != len(item_ids):
        return "an item was chosen twice"
    chosen = [by_id[i].slot for i in item_ids]
    for slot in set(chosen):
        if chosen.count(slot) > 1:
            return f"more than one {slot} was chosen"
    absent = [s for s in slots if s not in chosen]
    if absent:
        return f"missing required slots: {', '.join(absent)}"
    if avoid and set(item_ids) == set(avoid) and can_differ(candidates, slots, avoid):
        return "this is the same outfit as before; the user asked for a different one"
    return None


# --- 2. Prompt (Gemini) --------------------------------------------------------------------

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "item_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        "explanation": {"type": "STRING"},
    },
    "required": ["item_ids", "explanation"],
}


def build_prompt(candidates: list[Candidate], forecast: dict | None, slots: list[str],
                 problem: str | None = None, avoid: list[int] | None = None) -> str:
    data = {
        "forecast": (
            {k: forecast[k] for k in ("temp_min", "temp_max", "feels_like_min", "feels_like_max",
                                      "precip_probability", "precip_mm", "summary")}
            if forecast else None
        ),
        "required_slots": slots,
        "candidates": [c.for_prompt() for c in candidates],
    }
    prompt = (
        "You are a personal stylist choosing today's outfit from a wardrobe.\n"
        "Choose exactly one item for each slot in required_slots, using only candidate ids. "
        "You may add one outerwear item even if it is not required, if it suits the weather. "
        "Prefer colours and materials that go well together and suit the forecast, "
        "and avoid items worn in the last few days when there is a choice.\n"
        'Reply with JSON: {"item_ids": [...], "explanation": "..."}. The explanation is one or '
        "two short sentences for the wearer about colours and weather (temperatures in °C); "
        "do not mention ids.\n\n"
        f"{json.dumps(data, ensure_ascii=False)}"
    )
    if avoid:
        prompt += (
            f"\n\nThe wearer asked for a different outfit than the previous one (ids {sorted(avoid)}). "
            "Change as many items as the wardrobe allows; keep an item only if it is the only "
            "candidate for its slot."
        )
    if problem:
        prompt += f"\n\nYour previous answer was invalid ({problem}). Answer again."
    return prompt


def ask_gemini(prompt: str) -> dict[str, Any]:
    """One Gemini call. Raises GeminiUnavailable on transport/HTTP errors, ValueError on bad JSON."""
    settings = get_settings()
    if not settings.gemini_api_key:
        raise GeminiNotConfigured("GEMINI_API_KEY is not set")
    try:
        response = httpx.post(
            f"{settings.gemini_url}/models/{settings.gemini_model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "responseSchema": RESPONSE_SCHEMA,
                    "temperature": 0.7,
                    # Measured on gemini-3.8-flash (Nov 2026, 3 runs each): accepted, but thinking
                    # is reduced rather than disabled (~230 vs ~580 thinking tokens) and the median
                    # response time drops from 7.5 s to 3.8 s, with every answer still valid.
                    # (thinkingLevel "minimal" is rejected by this model with HTTP 400.)
                    "thinkingConfig": {"thinkingBudget": 0},
                },
            },
            timeout=GEMINI_TIMEOUT_S,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise GeminiUnavailable(_describe_http_error(exc)) from exc
    try:
        text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
        answer = json.loads(text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"unreadable response: {exc}") from exc
    if not isinstance(answer, dict):
        raise ValueError("response is not a JSON object")
    return answer


# --- 4. Fallback ---------------------------------------------------------------------------

def _weather_sentence(forecast: dict | None, outer: Candidate | None, wanted_outer: bool) -> str:
    if not forecast:
        return "No forecast available (set your location in Settings for weather-aware picks)."
    text = f"Feels like {forecast['feels_like_min']}–{forecast['feels_like_max']} °C, {forecast['summary']}"
    if outer:
        return f"{text}, so the {outer.name} on top."
    if wanted_outer:
        return f"{text}; no clean outerwear is available, so dress warmly."
    return f"{text}."


def fallback(candidates: list[Candidate], forecast: dict | None, slots: list[str],
             avoid: list[int] | None = None) -> Choice:
    """Least recently worn candidate per slot (never-worn first, then the most wears left).

    With avoid ("Suggest another"), each slot prefers items not in the previous outfit and only
    repeats one when it is the slot's only candidate.
    """
    def key(c: Candidate):
        never = c.last_worn_at is None
        wears_left = c.wears_left if c.wears_left is not None else 10**6  # no threshold: plenty
        return (not never, c.last_worn_at or datetime.min.replace(tzinfo=UTC), -wears_left, c.item_id)

    avoid_set = set(avoid or ())

    def pick(slot: str) -> Candidate:
        options = [c for c in candidates if c.slot == slot]
        fresh = [c for c in options if c.item_id not in avoid_set]
        return min(fresh or options, key=key)

    picks = [pick(slot) for slot in slots]
    names = ", ".join(c.name for c in picks if c.slot != "outerwear")
    outer = next((c for c in picks if c.slot == "outerwear"), None)
    wanted_outer = weather_mod.needs_outerwear(forecast)
    explanation = (
        f"Least recently worn clean picks: {names}. "
        + _weather_sentence(forecast, outer, wanted_outer)
    )
    return Choice([c.item_id for c in picks], explanation, "fallback")


# --- Orchestration -------------------------------------------------------------------------

def choose(candidates: list[Candidate], forecast: dict | None,
           avoid: list[int] | None = None) -> Choice:
    """Pick an outfit. Raises NoOutfit when a required slot has no candidate.

    avoid: item ids of the outfit being replaced ("Suggest another"), so the new one differs.
    """
    slots = required_slots(candidates, forecast)
    model = get_settings().gemini_model
    problem = None
    for attempt in (1, 2):  # the first answer plus one retry
        try:
            answer = ask_gemini(build_prompt(candidates, forecast, slots, problem, avoid))
        except GeminiNotConfigured as exc:
            log.info("Gemini not configured, using fallback: %s", exc)
            break
        except GeminiUnavailable as exc:
            # WARNING so a retired model, bad key or exhausted quota shows up in kubectl logs.
            log.warning("Gemini (%s) unavailable, using fallback: %s", model, exc)
            break
        except ValueError as exc:
            problem = str(exc)
        else:
            ids = answer.get("item_ids")
            explanation = answer.get("explanation")
            problem = validate(ids, candidates, slots, avoid)
            if problem is None and not (isinstance(explanation, str) and explanation.strip()):
                problem = "explanation is empty"
            if problem is None:
                return Choice(ids, explanation.strip()[:1000], "gemini", model)
        log.warning("Gemini answer %d invalid: %s", attempt, problem)
    return fallback(candidates, forecast, slots, avoid)
