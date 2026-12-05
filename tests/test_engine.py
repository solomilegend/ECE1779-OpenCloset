import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import engine, weather
from app.config import get_settings
from app.engine import Candidate
from tests.test_items import add_item, item_id_from, scalar

COLD = {"temp_min": 2, "temp_max": 8, "feels_like_min": -1, "feels_like_max": 6,
        "precip_probability": 10, "precip_mm": 0, "summary": "overcast", "weather_code": 3}
WARM = {**COLD, "temp_min": 20, "temp_max": 27, "feels_like_min": 21, "feels_like_max": 28,
        "summary": "clear"}


def cand(item_id, slot, days=None, name=None, wears_left=1):
    category = {"top": "shirt", "bottom": "jeans", "shoes": "shoes", "outerwear": "coat"}[slot]
    worn = datetime.now(UTC) - timedelta(days=days) if days is not None else None
    return Candidate(item_id, name or f"{slot}{item_id}", category, slot, "navy", "wool",
                     days, wears_left, worn)


WARDROBE = [cand(1, "top", 1), cand(2, "top", 9), cand(3, "bottom"), cand(4, "shoes", 2),
            cand(5, "outerwear", 3)]


# --- Filter, slots, validation, fallback ---------------------------------------------------

def test_candidates_only_wearable_items(logged_in):
    keep = item_id_from(add_item(logged_in, category="jeans", name="Jeans"))
    tee = item_id_from(add_item(logged_in, category="t_shirt", name="Tee"))
    logged_in.post(f"/items/{tee}/lifecycle/wear")  # threshold 1 -> hamper
    user_id = scalar("SELECT user_id FROM users")
    from app.db import _session_factory
    with _session_factory()() as db:
        ids = [c.item_id for c in engine.load_candidates(db, user_id)]
    assert ids == [keep]


def test_required_slots_and_missing_items():
    assert engine.required_slots(WARDROBE, WARM) == ["top", "bottom", "shoes"]
    assert engine.required_slots(WARDROBE, COLD) == ["top", "bottom", "shoes", "outerwear"]
    wet = {**WARM, "precip_probability": 80}
    assert "outerwear" in engine.required_slots(WARDROBE, wet)
    # Cold, but no outerwear available: not required (the explanation says so instead).
    assert engine.required_slots(WARDROBE[:4], COLD) == ["top", "bottom", "shoes"]
    with pytest.raises(engine.NoOutfit, match="no clean shoes"):
        engine.required_slots([c for c in WARDROBE if c.slot != "shoes"], WARM)


@pytest.mark.parametrize("ids,problem", [
    ([1, 3, 4], None),
    ([1, 3, 4, 5], None),          # optional outerwear is fine
    ([1, 3], "missing required slots: shoes"),
    ([1, 2, 3, 4], "more than one top"),
    ([1, 3, 4, 99], "not in the candidate list"),
    ([1, 1, 3, 4], "chosen twice"),
    ("1,3,4", "list of integers"),
])
def test_validate(ids, problem):
    result = engine.validate(ids, WARDROBE, ["top", "bottom", "shoes"])
    assert (result is None) if problem is None else (problem in result)


def test_fallback_picks_least_recently_worn_per_slot():
    choice = engine.fallback(WARDROBE, COLD, ["top", "bottom", "shoes", "outerwear"])
    assert choice.source == "fallback"
    assert choice.item_ids == [2, 3, 4, 5]  # top 2 (9 days) beats top 1 (1 day)
    assert "so the outerwear5 on top" in choice.explanation
    assert "Feels like -1–6 °C" in choice.explanation


def test_prompt_has_no_names_or_location():
    prompt = engine.build_prompt(
        [cand(1, "top", name="Grandma's secret sweater")], COLD, ["top"]
    )
    assert "Grandma" not in prompt and "lat" not in prompt
    data = json.loads(prompt[prompt.index("{\"forecast\""):])
    assert data["candidates"][0] == {
        "id": 1, "category": "Shirt", "slot": "top", "colour": "navy", "material": "wool",
        "days_since_worn": None, "wears_left_before_wash": 1,
    }


# --- Gemini orchestration ------------------------------------------------------------------

@pytest.fixture
def gemini(monkeypatch):
    """Replace the Gemini call with scripted answers; records the prompts."""
    calls = []

    def script(*answers):
        def fake(prompt):
            calls.append(prompt)
            answer = answers[len(calls) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(engine, "ask_gemini", fake)
        return calls

    return script


def test_valid_gemini_answer_is_used(gemini):
    calls = gemini({"item_ids": [1, 3, 4, 5], "explanation": "Navy on navy, wool for the chill."})
    choice = engine.choose(WARDROBE, COLD)
    assert (choice.source, choice.item_ids) == ("gemini", [1, 3, 4, 5])
    assert choice.explanation == "Navy on navy, wool for the chill."
    assert len(calls) == 1


def test_invalid_answer_is_retried_once_with_the_problem(gemini):
    calls = gemini({"item_ids": [1, 3, 4], "explanation": "No coat"},  # cold: coat required
                   {"item_ids": [1, 3, 4, 5], "explanation": "Fixed"})
    choice = engine.choose(WARDROBE, COLD)
    assert choice.source == "gemini" and len(calls) == 2
    assert "missing required slots: outerwear" in calls[1]


def test_two_invalid_answers_fall_back(gemini):
    calls = gemini({"item_ids": [42], "explanation": "?"}, ValueError("unreadable response"))
    choice = engine.choose(WARDROBE, WARM)
    assert choice.source == "fallback" and len(calls) == 2


def test_unavailable_gemini_falls_back_without_retry(gemini):
    calls = gemini(engine.GeminiUnavailable("429 Too Many Requests"))
    assert engine.choose(WARDROBE, WARM).source == "fallback"
    assert len(calls) == 1


def test_ask_gemini_request_and_parsing(monkeypatch):
    monkeypatch.setattr(engine, "get_settings", lambda: replace(get_settings(), gemini_api_key="k"))
    seen = {}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, headers=headers, body=json)
        text = '{"item_ids": [1, 3, 4], "explanation": "ok"}'
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(engine.httpx, "post", fake_post)
    assert engine.ask_gemini("prompt") == {"item_ids": [1, 3, 4], "explanation": "ok"}
    assert seen["url"].endswith(":generateContent") and seen["headers"]["x-goog-api-key"] == "k"
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert seen["body"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
    assert "/models/gemini-3.8-flash:" in seen["url"]  # the default model

    monkeypatch.setattr(engine.httpx, "post", lambda *a, **k: httpx.Response(
        429, request=httpx.Request("POST", "http://x")))
    with pytest.raises(engine.GeminiUnavailable, match="HTTP 429"):
        engine.ask_gemini("prompt")


def test_gemini_http_error_includes_googles_message(monkeypatch):
    monkeypatch.setattr(engine, "get_settings", lambda: replace(get_settings(), gemini_api_key="k"))
    retired = {"error": {"code": 404, "status": "NOT_FOUND",
                         "message": "This model models/gemini-2.5-flash is no longer available."}}
    monkeypatch.setattr(engine.httpx, "post", lambda *a, **k: httpx.Response(
        404, json=retired, request=httpx.Request("POST", "http://x")))
    with pytest.raises(engine.GeminiUnavailable) as info:
        engine.ask_gemini("prompt")
    assert str(info.value) == (
        "HTTP 404 Not Found: This model models/gemini-2.5-flash is no longer available."
    )
    assert "k" not in str(info.value).split(":")[0]  # the key is never part of the message


def test_unavailable_gemini_logs_a_warning(gemini, caplog):
    gemini(engine.GeminiUnavailable("HTTP 404 Not Found: model retired"))
    with caplog.at_level("INFO", logger="app.engine"):
        assert engine.choose(WARDROBE, WARM).source == "fallback"
    [record] = [r for r in caplog.records if r.name == "app.engine"]
    assert record.levelname == "WARNING"
    assert "HTTP 404 Not Found: model retired" in record.getMessage()
    assert "gemini-3.8-flash" in record.getMessage()


def test_missing_key_is_not_a_warning(caplog):
    with caplog.at_level("INFO", logger="app.engine"):
        assert engine.choose(WARDROBE, WARM).source == "fallback"
    assert [r.levelname for r in caplog.records if r.name == "app.engine"] == ["INFO"]


def test_ask_gemini_without_key_is_unavailable():
    with pytest.raises(engine.GeminiUnavailable):
        engine.ask_gemini("prompt")


# --- Outfit pages --------------------------------------------------------------------------

def dress(client):
    ids = {}
    for name, category in [("White tee", "t_shirt"), ("Grey jeans", "jeans"),
                           ("Sneakers", "shoes"), ("Wool coat", "coat")]:
        ids[name] = item_id_from(add_item(client, category=category, name=name))
    return ids


def test_on_demand_outfit_with_fallback(logged_in):
    ids = dress(logged_in)
    assert "No outfit yet today" in logged_in.get("/outfit").text
    r = logged_in.post("/outfit")
    assert r.status_code == 200
    assert "rule-based fallback" in r.text and "Grey jeans" in r.text
    assert scalar("SELECT status || ':' || source FROM outfits") == "done:fallback"
    # No location: no weather, so no coat required.
    assert scalar("SELECT count(*) FROM outfit_items") == 3
    assert scalar(f"SELECT count(*) FROM outfit_items WHERE item_id = {ids['Wool coat']}") == 0

    # Asking again without regenerate keeps today's outfit (one per day).
    logged_in.post("/outfit")
    assert scalar("SELECT count(*) FROM outfits") == 1


def test_cold_weather_adds_outerwear(logged_in, monkeypatch):
    dress(logged_in)
    logged_in.post("/settings", data={"timezone": "America/Toronto", "morning_hour": "7",
                                      "lat": "43.65", "lon": "-79.38"})
    monkeypatch.setattr(weather, "fetch_daily", lambda *a: COLD)
    r = logged_in.post("/outfit")
    assert "Wool coat" in r.text and "Feels like -1–6 °C" in r.text
    assert scalar("SELECT weather->>'summary' FROM outfits") == "overcast"


def test_missing_shoes_marks_outfit_failed(logged_in):
    add_item(logged_in, category="t_shirt", name="Tee")
    add_item(logged_in, category="jeans", name="Jeans")
    r = logged_in.post("/outfit")
    assert "no clean shoes" in r.text
    assert scalar("SELECT status FROM outfits") == "failed"


def test_wear_outfit_once(logged_in):
    dress(logged_in)
    logged_in.post("/outfit")
    outfit_id = scalar("SELECT outfit_id FROM outfits")
    r = logged_in.post(f"/outfit/{outfit_id}/wear")
    assert r.status_code == 200 and "Worn today" in r.text
    assert "White tee reached 1 wear and went to the hamper" in r.text
    assert scalar("SELECT count(*) FROM wear_events") == 3
    assert logged_in.post(f"/outfit/{outfit_id}/wear").status_code == 409
    assert scalar("SELECT count(*) FROM wear_events") == 3


def test_regenerate_replaces_items(logged_in, gemini):
    ids = dress(logged_in)
    extra = item_id_from(add_item(logged_in, category="shirt", name="Blue shirt"))
    gemini({"item_ids": [ids["White tee"], ids["Grey jeans"], ids["Sneakers"]], "explanation": "A"},
           {"item_ids": [extra, ids["Grey jeans"], ids["Sneakers"]], "explanation": "B"})
    logged_in.post("/outfit")
    r = logged_in.post("/outfit", data={"regenerate": "true"})
    assert "Picked by Gemini" in r.text and "Blue shirt" in r.text
    assert scalar(f"SELECT count(*) FROM outfit_items WHERE item_id = {ids['White tee']}") == 0


def test_other_users_outfit_is_hidden(client):
    from tests.conftest import register
    register(client, "a@example.com")
    dress(client)
    client.post("/outfit")
    outfit_id = scalar("SELECT outfit_id FROM outfits")
    client.post("/logout")
    register(client, "b@example.com")
    assert client.post(f"/outfit/{outfit_id}/wear").status_code == 404
    assert "No outfit yet today" in client.get("/outfit").text


def test_shoes_without_threshold_stay_candidates(logged_in):
    shoes = item_id_from(add_item(logged_in, category="shoes", name="Sneakers"))
    for _ in range(25):
        logged_in.post(f"/items/{shoes}/lifecycle/wear")
    user_id = scalar("SELECT user_id FROM users")
    from app.db import _session_factory
    with _session_factory()() as db:
        [c] = engine.load_candidates(db, user_id)
    assert (c.item_id, c.wears_left) == (shoes, None)
    assert '"wears_left_before_wash": null' in engine.build_prompt([c], None, ["shoes"])
    assert engine.fallback([c], None, ["shoes"]).item_ids == [shoes]


# --- "Suggest another" gives a different outfit --------------------------------------------

def test_fallback_avoids_previous_items_but_keeps_only_options():
    # WARDROBE: tops 1 and 2, one bottom (3), one pair of shoes (4).
    first = engine.fallback(WARDROBE, WARM, ["top", "bottom", "shoes"])
    assert first.item_ids == [2, 3, 4]
    again = engine.fallback(WARDROBE, WARM, ["top", "bottom", "shoes"], avoid=first.item_ids)
    assert again.item_ids == [1, 3, 4]  # new top; bottom and shoes are the only options


def test_identical_answer_is_invalid_only_when_an_alternative_exists():
    slots = ["top", "bottom", "shoes"]
    assert "same outfit" in engine.validate([1, 3, 4], WARDROBE, slots, avoid=[1, 3, 4])
    assert engine.validate([2, 3, 4], WARDROBE, slots, avoid=[1, 3, 4]) is None
    only = [cand(1, "top"), cand(3, "bottom"), cand(4, "shoes")]
    assert engine.validate([1, 3, 4], only, slots, avoid=[1, 3, 4]) is None  # nothing else to wear


def test_regenerate_prompt_names_the_previous_outfit(gemini):
    calls = gemini({"item_ids": [1, 3, 4], "explanation": "Same again"},
                   {"item_ids": [2, 3, 4], "explanation": "Something new"})
    choice = engine.choose(WARDROBE, WARM, avoid=[1, 3, 4])
    assert choice.item_ids == [2, 3, 4] and choice.source == "gemini"
    assert "different outfit than the previous one (ids [1, 3, 4])" in calls[0]
    assert "same outfit as before" in calls[1]


def test_gemini_repeating_itself_falls_back_to_a_different_outfit(gemini):
    gemini({"item_ids": [1, 3, 4], "explanation": "A"}, {"item_ids": [1, 3, 4], "explanation": "A"})
    choice = engine.choose(WARDROBE, WARM, avoid=[1, 3, 4])
    assert choice.source == "fallback" and choice.item_ids == [2, 3, 4]


def test_suggest_another_button_changes_the_outfit(logged_in):
    dress(logged_in)
    add_item(logged_in, category="shirt", name="Blue shirt")
    add_item(logged_in, category="trousers", name="Chinos")
    logged_in.post("/outfit")
    items = "SELECT string_agg(item_id::text, ',' ORDER BY item_id) FROM outfit_items"
    first = scalar(items)
    logged_in.post("/outfit", data={"regenerate": "true"})
    second = scalar(items)
    assert first != second
    assert scalar("SELECT count(*) FROM outfits") == 1  # still one outfit for today
