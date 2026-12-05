import base64
import io
import json
from email.parser import BytesParser
from email.policy import default as email_policy
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from PIL import Image
from sqlalchemy import text

from app import discord, notify, queues, worker
from app.db import _session_factory, get_engine
from tests.conftest import register
from tests.test_engine import dress
from app.images import GAP, LABEL_H, TILE, outfit_collage
from tests.conftest import make_image
from tests.test_items import add_item, item_id_from, scalar
from tests.test_worker import png_cutout


def parse_multipart(request: httpx.Request):
    """Split a multipart/form-data body into payload_json and uploaded files."""
    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    message = BytesParser(policy=email_policy).parsebytes(raw)
    payload, files = None, {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "payload_json":
            payload = json.loads(part.get_content())
        else:
            files[name] = (part.get_filename(), part.get_payload(decode=True))
    return payload, files


class FakeDiscord:
    """Serves the Discord REST endpoints OpenCloset uses; records what happened."""

    def __init__(self):
        self.dm_status = 200          # set to 403/500/429 to simulate failures
        self.dm_error_code = 50007
        self.messages: list[str] = []
        self.calls: list[str] = []
        self.guild_adds: list[str] = []
        self.revoked: list[str] = []
        self.images: list[dict[str, tuple[str, bytes]]] = []  # field -> (filename, bytes)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, auth = request.url.path.removeprefix("/api"), request.headers.get("authorization", "")
        self.calls.append(f"{request.method} {path}")
        basic = "Basic " + base64.b64encode(b"client-id:client-secret").decode()
        if path == "/oauth2/token":
            assert auth == basic
            form = parse_qs(request.content.decode())
            assert form["code"] == ["good-code"] and form["grant_type"] == ["authorization_code"]
            return httpx.Response(200, json={"access_token": "user-token", "token_type": "Bearer"})
        if path == "/oauth2/token/revoke":
            assert auth == basic
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200, json={})
        if path == "/users/@me":
            assert auth == "Bearer user-token"
            return httpx.Response(200, json={"id": "111", "username": "andy", "global_name": "Andy"})
        if path == "/guilds/guild-1/members/111":
            assert auth == "Bot bot-token" and json.loads(request.content) == {"access_token": "user-token"}
            self.guild_adds.append("111")
            return httpx.Response(201, json={})
        if path == "/users/@me/channels":
            assert auth == "Bot bot-token"
            return httpx.Response(200, json={"id": f"dm-{json.loads(request.content)['recipient_id']}"})
        if path.startswith("/channels/dm-") and path.endswith("/messages"):
            if self.dm_status == 403:
                return httpx.Response(403, json={"message": "Cannot send messages to this user",
                                                 "code": self.dm_error_code})
            if self.dm_status == 429:
                return httpx.Response(429, json={"message": "You are being rate limited.",
                                                 "retry_after": 0.01})
            if self.dm_status != 200:
                return httpx.Response(self.dm_status, json={"message": "Internal Server Error"})
            if request.headers["content-type"].startswith("multipart/form-data"):
                payload, files = parse_multipart(request)
                self.images.append(files)
            else:
                payload = json.loads(request.content)
            self.messages.append(payload["content"])
            return httpx.Response(200, json={"id": "m1"})
        return httpx.Response(404, json={"message": f"no fake for {path}"})


@pytest.fixture
def fake():
    fake = FakeDiscord()
    discord._transport = httpx.MockTransport(fake)
    return fake


def start_link(client) -> str:
    r = client.post("/settings/discord/link", follow_redirects=False)
    assert r.status_code == 303
    url = urlsplit(r.headers["location"])
    params = parse_qs(url.query)
    assert url.netloc == "discord.com" and params["scope"] == ["identify guilds.join"]
    assert params["redirect_uri"] == ["http://testserver/settings/discord/callback"]
    return params["state"][0]


def link(client) -> None:
    state = start_link(client)
    client.get(f"/settings/discord/callback?code=good-code&state={state}")


# --- Linking -------------------------------------------------------------------------------

def test_link_flow(logged_in, fake):
    state = start_link(logged_in)
    r = logged_in.get(f"/settings/discord/callback?code=good-code&state={state}")
    assert "Linked to Discord as Andy" in r.text and "Linked as <strong>Andy</strong>" in r.text
    assert scalar("SELECT discord_user_id || ' ' || discord_username FROM users") == "111 Andy"
    assert fake.guild_adds == ["111"]                  # added to the server so DMs are possible
    assert fake.revoked == ["user-token"]              # the user's token is not kept
    assert "OpenCloset is linked" in fake.messages[0]  # welcome DM proves DMs work
    assert scalar("SELECT discord_dm_error IS NULL FROM users") is True


def test_callback_rejects_wrong_or_missing_state(logged_in, fake):
    start_link(logged_in)
    r = logged_in.get("/settings/discord/callback?code=good-code&state=forged")
    assert "expired or was not started here" in r.text
    # The state is single-use: replaying the right one later fails too.
    r = logged_in.get("/settings/discord/callback?code=good-code&state=anything")
    assert "expired" in r.text
    assert scalar("SELECT discord_user_id FROM users") is None
    assert fake.calls == []


def test_cancelled_on_discord(logged_in, fake):
    state = start_link(logged_in)
    r = logged_in.get(f"/settings/discord/callback?error=access_denied&state={state}")
    assert "cancelled" in r.text and scalar("SELECT discord_user_id FROM users") is None


def test_linked_but_dms_blocked_is_flagged(logged_in, fake):
    fake.dm_status = 403
    link(logged_in)
    page = logged_in.get("/settings").text
    assert scalar("SELECT discord_user_id FROM users") == "111"
    assert "DM failed: HTTP 403: Cannot send messages to this user (code 50007)" in page


def test_unlink(logged_in, fake):
    link(logged_in)
    r = logged_in.post("/settings/discord/unlink")
    assert "Discord unlinked" in r.text and "Link Discord" in r.text
    assert scalar("SELECT discord_user_id FROM users") is None


def test_linking_needs_login(client):
    r = client.post("/settings/discord/link", follow_redirects=False)
    assert r.headers["location"] == "/login"


# --- Morning DMs ---------------------------------------------------------------------------

def daily_run_at_local_tz():
    """Queue the daily outfit without changing the user's time zone."""
    with _session_factory()() as db:
        return queues.enqueue_daily(db, datetime.now(UTC))


def daily_run(email="a@example.com"):
    with get_engine().begin() as conn:  # make the morning hour "arrived" for the test user
        conn.execute(text("UPDATE users SET timezone = 'UTC', morning_hour = 0 WHERE email = :e"),
                     {"e": email})
    with _session_factory()() as db:
        return queues.enqueue_daily(db, datetime.now(UTC))


def test_daily_outfit_is_dmed_with_laundry_reminder(logged_in, fake):
    dress(logged_in)
    tee = item_id_from(add_item(logged_in, category="t_shirt", name="Old tee"))
    logged_in.post(f"/items/{tee}/lifecycle/wear")  # -> hamper
    link(logged_in)
    fake.messages.clear()

    assert daily_run() == 1
    worker.run_once(png_cutout)  # generates the outfit and sends the DM in the same pass
    [message] = fake.messages
    assert message.startswith("**Today's outfit**")
    assert "• Grey jeans (Jeans" in message and "Least recently worn" in message
    assert "🧺 Laundry: 1 item in the hamper (Old tee)" in message
    assert message.endswith("https://opencloset.test/outfit")
    assert scalar("SELECT notified_at IS NOT NULL FROM outfits") is True
    assert "Sent to you on Discord" in logged_in.get("/outfit").text

    assert worker.run_once(png_cutout) is False  # sent exactly once
    assert len(fake.messages) == 1


def test_failed_outfit_is_dmed_too(logged_in, fake):
    add_item(logged_in, category="t_shirt", name="Tee")  # no bottoms or shoes
    link(logged_in)
    fake.messages.clear()
    daily_run()
    worker.run_once(png_cutout)
    assert fake.messages[0].startswith("**No outfit today**") and "no clean" in fake.messages[0]


def test_on_demand_outfits_are_not_dmed(logged_in, fake):
    dress(logged_in)
    link(logged_in)
    fake.messages.clear()
    logged_in.post("/outfit")
    assert daily_run() == 0  # today's outfit already exists
    assert worker.run_once(png_cutout) is False and fake.messages == []


def test_users_without_discord_are_skipped(logged_in, fake):
    dress(logged_in)
    daily_run()
    worker.run_once(png_cutout)
    assert scalar("SELECT status FROM outfits") == "done"
    assert fake.calls == [] and scalar("SELECT notify_attempts FROM outfits") == 0


def test_temporary_failure_retries_without_regenerating(logged_in, fake):
    dress(logged_in)
    link(logged_in)
    fake.messages.clear()
    daily_run()
    fake.dm_status = 500
    worker.run_once(png_cutout)
    explanation = scalar("SELECT explanation FROM outfits")
    assert scalar("SELECT notify_attempts FROM outfits") == 1
    assert scalar("SELECT notify_after > now() FROM outfits") is True  # backing off
    assert worker.run_once(png_cutout) is False  # not due yet

    fake.dm_status = 200
    with get_engine().begin() as conn:  # the backoff has passed
        conn.execute(text("UPDATE outfits SET notify_after = now() - interval '1 minute'"))
    assert worker.run_once(png_cutout) is True
    assert len(fake.messages) == 1 and scalar("SELECT notified_at IS NOT NULL FROM outfits") is True
    assert scalar("SELECT explanation FROM outfits") == explanation  # same outfit
    assert scalar("SELECT attempts FROM outfits") == 1               # generated once


def test_permanent_failure_stops_and_flags_settings(logged_in, fake):
    dress(logged_in)
    link(logged_in)
    daily_run()
    fake.dm_status = 403
    worker.run_once(png_cutout)
    assert scalar("SELECT notify_attempts FROM outfits") == notify.MAX_ATTEMPTS
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE outfits SET notify_after = now() - interval '1 hour'"))
    assert worker.run_once(png_cutout) is False  # never retried
    assert "DM failed" in logged_in.get("/settings").text


def test_rate_limit_is_waited_out(logged_in, fake, monkeypatch):
    slept = []
    monkeypatch.setattr(discord.time, "sleep", slept.append)
    fake.dm_status = 429
    with pytest.raises(discord.DiscordError, match="HTTP 429"):
        discord.send_dm("111", "hi")  # waits once, then gives up for the queue to retry
    assert slept == [0.01]
    assert fake.calls.count("POST /channels/dm-111/messages") == 2


def test_other_users_outfits_go_to_their_own_discord(client, fake):
    register(client, "a@example.com")
    dress(client)
    link(client)
    client.post("/logout")
    register(client, "b@example.com")  # not linked
    dress(client)
    fake.messages.clear()
    fake.calls.clear()
    daily_run("a@example.com")
    daily_run("b@example.com")
    worker.run_once(png_cutout)
    worker.run_once(png_cutout)
    assert len(fake.messages) == 1
    assert fake.calls.count("POST /users/@me/channels") == 1


# --- Photos in the DM ----------------------------------------------------------------------

def test_collage_layout():
    jpeg = outfit_collage([(make_image(800, 600), "Navy coat"), (make_image(300, 900), "Jeans"),
                           (make_image(50, 50, mode="RGBA"), "A very long item name that will not fit")])
    img = Image.open(io.BytesIO(jpeg))
    assert img.format == "JPEG"
    assert img.size == (GAP + 3 * (TILE + GAP), GAP + TILE + LABEL_H + GAP)


def test_daily_dm_includes_the_outfit_photos(logged_in, fake):
    for name, category in [("White tee", "t_shirt"), ("Grey jeans", "jeans"), ("Sneakers", "shoes")]:
        add_item(logged_in, category=category, name=name, photo=make_image(400, 300))
    while worker.run_once(png_cutout):  # finish the background removals
        pass
    link(logged_in)
    fake.messages.clear()
    daily_run()
    worker.run_once(png_cutout)

    [files] = fake.images
    filename, data = files["files[0]"]
    assert filename.startswith("outfit-") and filename.endswith(".jpg")
    collage = Image.open(io.BytesIO(data))
    assert collage.format == "JPEG" and collage.width == GAP + 3 * (TILE + GAP)  # one tile per item
    assert fake.messages[0].startswith("**Today's outfit**")


def test_dm_without_photos_is_text_only(logged_in, fake):
    dress(logged_in)  # items without photos
    link(logged_in)
    fake.messages.clear()
    daily_run()
    worker.run_once(png_cutout)
    assert len(fake.messages) == 1 and fake.images == []


def test_linking_later_sends_only_todays_outfit(logged_in, fake):
    dress(logged_in)
    daily_run()                      # today's outfit, queued for a DM, but not linked yet
    worker.run_once(png_cutout)      # generated; nothing sent
    with get_engine().begin() as conn:  # an older daily outfit that was never sent either
        conn.execute(text(
            "INSERT INTO outfits (user_id, date, status, source, explanation, notify) "
            "SELECT user_id, (now() AT TIME ZONE timezone)::date - 1, 'done', 'fallback', 'old', true "
            "FROM users"))
    link(logged_in)
    fake.messages.clear()
    while worker.run_once(png_cutout):
        pass
    assert len(fake.messages) == 1 and fake.messages[0].startswith("**Today's outfit**")
    assert scalar("SELECT count(*) FROM outfits WHERE notified_at IS NOT NULL") == 1
    assert scalar("SELECT notified_at IS NULL FROM outfits WHERE explanation = 'old'") is True


def test_today_is_the_users_local_date(logged_in, fake):
    """Late evening in Toronto is already tomorrow in UTC; the user's outfit is still sent."""
    dress(logged_in)
    link(logged_in)
    fake.messages.clear()
    with get_engine().begin() as conn:
        conn.execute(text("UPDATE users SET timezone = 'Pacific/Kiritimati', morning_hour = 0"))  # UTC+14
    daily_run_at_local_tz()
    worker.run_once(png_cutout)
    assert len(fake.messages) == 1
