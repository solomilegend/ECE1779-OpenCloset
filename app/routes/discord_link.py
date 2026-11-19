"""Link and unlink a Discord account (OAuth2 authorization code flow).

1. POST /settings/discord/link stores a random `state` in the signed session cookie and
   redirects to Discord's consent page (scopes: identify, guilds.join).
2. Discord redirects back to GET /settings/discord/callback?code=...&state=...; the state must
   match the session (CSRF protection). The code is exchanged for a user token, used to read
   the Discord id and add the user to the OpenCloset server (so the bot may DM them), and then
   revoked. Only the Discord id and display name are stored.
3. A welcome DM checks that DMs actually work; a failure is shown as "DM failed" in Settings.
The redirect URI is built from the request (https://opencloset.me/... behind the Load Balancer,
http://localhost:8000/... in Compose) and must be registered in the Discord application.
"""

import logging
import secrets

from fastapi import APIRouter, Request

from app import discord, metrics
from app.auth import DB, CurrentUser
from app.config import get_settings
from app.web import flash, redirect

log = logging.getLogger(__name__)

router = APIRouter(prefix="/settings/discord")


def _not_configured(request: Request):
    flash(request, "Discord isn't configured on this server.")
    return redirect("/settings")


@router.post("/link")
def link(request: Request, user: CurrentUser):
    if not get_settings().discord_enabled:
        return _not_configured(request)
    state = secrets.token_urlsafe(24)
    redirect_uri = str(request.url_for("discord_callback"))
    request.session["discord_oauth"] = {"state": state, "redirect_uri": redirect_uri}
    return redirect(discord.authorize_url(redirect_uri, state))


@router.get("/callback", name="discord_callback")
def callback(request: Request, db: DB, user: CurrentUser,
             code: str = "", state: str = "", error: str = ""):
    if not get_settings().discord_enabled:
        return _not_configured(request)
    pending = request.session.pop("discord_oauth", None)
    if not pending or not state or not secrets.compare_digest(state, pending["state"]):
        flash(request, "Discord linking expired or was not started here. Please try again.")
        return redirect("/settings")
    if error or not code:
        flash(request, "Discord linking was cancelled.")
        return redirect("/settings")

    try:
        token = discord.exchange_code(code, pending["redirect_uri"])
    except discord.DiscordError as exc:
        log.warning("Discord code exchange failed: %s", exc)
        flash(request, "Couldn't link Discord. Please try again.")
        return redirect("/settings")
    try:
        account = discord.get_user(token)
        problem = None
        try:
            discord.add_to_guild(account.id, token)
        except discord.DiscordError as exc:
            problem = f"Couldn't add you to the OpenCloset Discord server: {exc}"
    except discord.DiscordError as exc:
        log.warning("Discord user lookup failed: %s", exc)
        flash(request, "Couldn't read your Discord account. Please try again.")
        return redirect("/settings")
    finally:
        discord.revoke(token)

    user.discord_user_id = account.id
    user.discord_username = account.username
    if problem is None:
        try:
            discord.send_dm(account.id, (
                "✅ **OpenCloset is linked.** You'll get your outfit here every morning at "
                f"{user.morning_hour:02d}:00 ({user.timezone}), with laundry reminders."))
            metrics.DISCORD_DMS.labels("welcome", "sent").inc()
        except discord.DiscordError as exc:
            problem = str(exc)
            metrics.DISCORD_DMS.labels("welcome", "failed").inc()
    user.discord_dm_error = problem[:500] if problem else None
    db.commit()

    if problem:
        log.warning("Discord linked for user %d but DMs fail: %s", user.user_id, problem)
        flash(request, f"Linked to Discord as {account.username}, but we can't DM you yet (see below).")
    else:
        flash(request, f"Linked to Discord as {account.username}. Check your DMs!")
    return redirect("/settings")


@router.post("/unlink")
def unlink(request: Request, db: DB, user: CurrentUser):
    user.discord_user_id = user.discord_username = user.discord_dm_error = None
    db.commit()
    flash(request, "Discord unlinked. You won't get outfit DMs any more.")
    return redirect("/settings")
