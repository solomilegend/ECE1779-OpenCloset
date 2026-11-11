from fastapi.testclient import TestClient

from tests.conftest import register


def test_pages_require_login(client):
    for path in ("/items", "/items/new", "/settings", "/items/1"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/login"


def test_htmx_request_gets_hx_redirect(client):
    r = client.get("/photos/1/status", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401
    assert r.headers["hx-redirect"] == "/login"


def test_register_logs_in(client):
    r = register(client, "New@Example.com ")
    assert r.status_code == 200
    assert r.url.path == "/items"
    assert "Welcome to OpenCloset" in r.text


def test_duplicate_email_is_rejected_case_insensitively(client):
    register(client, "dup@example.com")
    client.post("/logout")
    r = register(client, "DUP@example.com")
    assert r.status_code == 409
    assert "already exists" in r.text


def test_register_validates_input(client):
    assert register(client, "not-an-email").status_code == 400
    assert register(client, "short@example.com", "short").status_code == 400


def test_login_and_logout(client):
    register(client, "me@example.com", "correct-horse")
    client.post("/logout")
    assert client.get("/items", follow_redirects=False).status_code == 303

    bad = client.post("/login", data={"email": "me@example.com", "password": "wrong-password"})
    assert bad.status_code == 401
    unknown = client.post("/login", data={"email": "nobody@example.com", "password": "whatever1"})
    assert unknown.status_code == 401

    ok = client.post("/login", data={"email": "ME@example.com", "password": "correct-horse"})
    assert ok.status_code == 200 and ok.url.path == "/items"


def test_password_is_hashed(client):
    from sqlalchemy import text

    from app.db import get_engine

    register(client, "h@example.com", "plaintext-pw")
    with get_engine().connect() as conn:
        stored = conn.scalar(text("SELECT password_hash FROM users"))
    assert stored.startswith("$argon2id$")
    assert "plaintext-pw" not in stored


def test_tampered_session_cookie_is_ignored(client):
    register(client)
    client.cookies.set("opencloset_session", "forged-value")
    assert client.get("/items", follow_redirects=False).status_code == 303


def test_settings_round_location(logged_in):
    r = logged_in.post(
        "/settings",
        data={"lat": "43.66123", "lon": "-79.39577", "timezone": "America/Toronto", "morning_hour": "6"},
    )
    assert r.status_code == 200
    assert 'value="43.7"' in r.text and 'value="-79.4"' in r.text
    assert '<option value="6" selected>' in r.text


def test_settings_reject_bad_values(logged_in):
    base = {"lat": "", "lon": "", "timezone": "America/Toronto", "morning_hour": "7"}
    assert logged_in.post("/settings", data={**base, "timezone": "Mars/Base"}).status_code == 400
    assert logged_in.post("/settings", data={**base, "lat": "95", "lon": "0"}).status_code == 400
    assert logged_in.post("/settings", data={**base, "lat": "43"}).status_code == 400


def test_cross_origin_post_is_blocked(client: TestClient):
    r = client.post(
        "/login",
        data={"email": "x@example.com", "password": "password123"},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
