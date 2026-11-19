"""Minimal Discord REST client: OAuth2 account linking and bot DMs.

No bot process or Gateway connection: everything is plain HTTPS calls.
- Linking (OAuth2, scopes identify + guilds.join): exchange the code for a user token, read the
  user's id, add them to the OpenCloset server (a bot can only DM users who share a server with
  it), then revoke the token. No Discord tokens are stored.
- DMs (bot token): open a DM channel, then post the message: two REST calls.

Errors raise DiscordError. `permanent` is True when retrying cannot help (the user blocked DMs or
left the server, unknown user, bad credentials); otherwise the caller may retry later.
"""

import base64
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import get_settings

USER_AGENT = "DiscordBot (https://opencloset.me, 1.0)"
TIMEOUT_S = 10
SCOPES = "identify guilds.join"

# Discord JSON error codes that mean "don't retry this DM".
PERMANENT_CODES = {
    10013,  # Unknown User
    50007,  # Cannot send messages to this user (DMs disabled, blocked, no shared server)
    50278,  # Cannot send messages to this user (app not allowed)
}

# Tests replace this with httpx.MockTransport(handler).
_transport: httpx.BaseTransport | None = None


class DiscordError(Exception):
    def __init__(self, message: str, *, permanent: bool = False, status: int | None = None):
        super().__init__(message)
        self.permanent = permanent
        self.status = status


@dataclass(frozen=True)
class DiscordUser:
    id: str
    username: str


def _request(method: str, path: str, *, auth: str | None = None, retry_429: bool = True,
             **kwargs) -> httpx.Response:
    settings = get_settings()
    headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
    if auth:
        headers["Authorization"] = auth
    with httpx.Client(transport=_transport, timeout=TIMEOUT_S) as client:
        try:
            response = client.request(method, settings.discord_api_url + path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise DiscordError(f"{type(exc).__name__}: {exc}") from exc
    if response.status_code == 429 and retry_429:
        # Rate limited: wait once if Discord asks for a short pause, otherwise let the caller retry.
        retry_after = _json(response).get("retry_after", 5)
        if retry_after <= 5:
            time.sleep(retry_after)
            return _request(method, path, auth=auth, retry_429=False, headers=headers, **kwargs)
    if response.status_code >= 400:
        body = _json(response)
        code = body.get("code")
        message = body.get("message") or body.get("error_description") or body.get("error") or response.text[:200]
        permanent = code in PERMANENT_CODES or response.status_code in (401, 403, 404)
        raise DiscordError(f"HTTP {response.status_code}: {message}" + (f" (code {code})" if code else ""),
                           permanent=permanent, status=response.status_code)
    return response


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _bot() -> str:
    return f"Bot {get_settings().discord_bot_token}"


def _client_basic() -> str:
    """HTTP Basic auth with the application's client id and secret (OAuth2 token endpoints)."""
    settings = get_settings()
    pair = f"{settings.discord_client_id}:{settings.discord_client_secret}".encode()
    return "Basic " + base64.b64encode(pair).decode()


# --- OAuth2 linking ------------------------------------------------------------------------

def authorize_url(redirect_uri: str, state: str) -> str:
    params = httpx.QueryParams({
        "response_type": "code",
        "client_id": get_settings().discord_client_id,
        "scope": SCOPES,
        "redirect_uri": redirect_uri,
        "state": state,
        "prompt": "consent",
    })
    return f"https://discord.com/oauth2/authorize?{params}"


def exchange_code(code: str, redirect_uri: str) -> str:
    """Return the user's access token for the authorization code."""
    response = _request(
        "POST", "/oauth2/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        auth=_client_basic(),
    )
    return response.json()["access_token"]


def get_user(access_token: str) -> DiscordUser:
    data = _request("GET", "/users/@me", auth=f"Bearer {access_token}").json()
    name = data.get("global_name") or data.get("username") or data["id"]
    return DiscordUser(id=str(data["id"]), username=name[:64])


def add_to_guild(user_id: str, access_token: str) -> None:
    """Add the user to the OpenCloset server (no-op if already a member)."""
    _request("PUT", f"/guilds/{get_settings().discord_guild_id}/members/{user_id}",
             auth=_bot(), json={"access_token": access_token})


def revoke(access_token: str) -> None:
    """Best effort: we never keep the user's token."""
    try:
        _request("POST", "/oauth2/token/revoke", data={"token": access_token}, auth=_client_basic())
    except DiscordError:
        pass


# --- DMs -----------------------------------------------------------------------------------

def send_dm(user_id: str, content: str, image: tuple[str, bytes] | None = None) -> None:
    """Open (or reuse) the DM channel with the user and post the message.

    image: optional (filename, JPEG bytes) uploaded with the message as an attachment, which
    Discord shows inline. Uploading (rather than linking) is needed because photos are only
    served to their logged-in owner.
    """
    channel = _request("POST", "/users/@me/channels", auth=_bot(),
                       json={"recipient_id": user_id}).json()
    payload = {"content": content[:2000], "allowed_mentions": {"parse": []}}
    path = f"/channels/{channel['id']}/messages"
    if image is None:
        _request("POST", path, auth=_bot(), json=payload)
        return
    filename, data = image
    payload["attachments"] = [{"id": 0, "filename": filename}]
    _request("POST", path, auth=_bot(), data={"payload_json": json.dumps(payload)},
             files={"files[0]": (filename, data, "image/jpeg")})
