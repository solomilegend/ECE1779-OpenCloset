# AI Interaction Record

We used Claude Code for configuration, debugging and documentation. The three interactions below were chosen because the AI output was wrong, incomplete or needed verification, and they show how we checked and corrected it.

---

## Session 1: HTTPS failed with `ERR_SSL_PROTOCOL_ERROR` after the AI's load balancer setup

### Prompt

> when navigating to https://opencloset.me/ i'm getting below response
> This site can't provide a secure connection
> opencloset.me sent an invalid response.
> ERR_SSL_PROTOCOL_ERROR

### AI Response

Claude traced the problem back to its own earlier manifest. It had attached our Let's Encrypt certificate through Service annotations but never set the load balancer type, so DigitalOcean gave us its default `REGIONAL_NETWORK` (layer 4) load balancer. That type just forwards port 443 to the pods, which meant the browser was trying to do a TLS handshake with uvicorn, and uvicorn only speaks plain HTTP. Claude reproduced the error with `curl` (`tlsv1 alert protocol version`) and suggested:

> Deleting the `web` Service makes DigitalOcean remove the old load balancer, and applying again
> creates a new `REGIONAL` one with the certificate. Postgres, the volume and the web pods aren't touched. Only the public entry point is replaced.

It also gave us `doctl` commands to check the new load balancer's forwarding rules and told us to point DNS at the new IP. Before deleting the production load balancer, it stopped and asked us to confirm.

### What Your Team Did With It

- **What went wrong:** The broken config came from the AI in the first place. Its comments called it an "HTTPS load balancer", but nothing actually set the type, and the default type can't terminate TLS. Nothing warned us about this; we only found out from the browser error and `curl`.
- **How we checked:** Before recreating the Service, we read DigitalOcean's docs on load balancer types to make sure the explanation held up. Afterwards, `doctl` showed `https 443 -> http` with our certificate and `redirect_http_to_https` turned on, and `curl -I http://opencloset.me` came back with a redirect to HTTPS. Along the way we also found and deleted an old DNS A record that still pointed at the previous IP.
- **What we kept:** The diagnosis was right, and the delete-and-reapply plan only replaced the public entry point, leaving Postgres, the volume and the web pods alone. `k8s/overlays/doks/service.yaml` now sets `REGIONAL` explicitly, with a comment explaining why so it doesn't get removed by accident later.

---

## Session 2: Recommendations were always "rule-based" even with a Gemini key

### Prompt

> I've added gemini apikey to the DOKS secret yaml file, Why is my outfit still rule based?

### AI Response

> The key is fine, but the model the app asks for has been retired for new users, and the app was
> quietly falling back to rules.
> 1. The app defaults to **`gemini-2.5-flash`**.
> 2. For your key, Google now answers that model with **HTTP 404**: "no longer available to new
>    users. Please update your code to use models/gemini-3.8-flash".
> 3. The app treats any HTTP error as "Gemini unavailable" and uses the rule-based fallback. […]
>    it logs the reason at INFO level, which the web pods don't print, so nothing showed up in the
>    logs.

Claude then tried `gemini-3.8-flash` with the exact request and JSON schema the app sends. It suggested three changes: switch the default model, log the fallback reason at WARNING, and add `thinkingBudget: 0`, but "only after checking that 3.8 Flash accepts it".

### What Your Team Did With It

- **What went wrong:** The AI picked the now-retired model as the default when it first wrote the recommendation engine, and it logged Gemini errors at a level our pods never print. So the fallback quietly covered up the AI's own mistake: every outfit came out rule-based, with no sign of why.
- **How we checked:** We called the Gemini API directly from inside the cluster and got the same 404, then made sure the new model returned valid structured JSON. We asked for all three changes, but had `thinkingBudget: 0` tested against the API before it went in. After redeploying, the app showed "Picked by Gemini (gemini-3.8-flash)".
- **What we kept:** The diagnosis and all three changes. Skipped Gemini calls now show up as WARNING logs with Google's error message, and we keep an eye on the "Outfit fallback rate" panel in Grafana. During this bug, it would have been sitting at 100%.

---

## Session 3: Linking Discord also sent yesterday's outfit

### Prompt

> After linking discord, why does it send the previous day's outfit as well?

### AI Response

> You got yesterday's outfit because of a rule I wrote: the worker sent any unsent daily outfit from
> **today or yesterday**. When you linked at 23:12 UTC, it found both and DMed yesterday's (#34, Nov
> 20) and today's (#51, Nov 21) within a second. […]
> I had added the extra day as a margin, because the worker compared outfit dates with the
> **server's** date (UTC) while each outfit is dated in the **user's** time zone. […]
> **The fix** (`app/notify.py`): only send the outfit dated **the user's own local today**.

It added two tests. One links Discord after outfits already exist and checks that only today's is sent. The other covers a user in UTC+14, whose "today" is ahead of the server's, and makes sure they still get theirs.

### What Your Team Did With It

- **What went wrong:** The original rule papered over the time zone mismatch instead of fixing it. It only got through the AI's tests because none of them linked Discord after an outfit already existed.
- **How we checked:** Claude ran read-only queries on production, and the two outfits and their send times lined up with the DMs we'd received. We read through the new SQL condition ourselves, ran the full test suite (98 tests at that point), and deployed.
- **What we kept:** The fix and both regression tests. We also accepted a trade-off Claude pointed out: if a DM is still being retried when the user's local day ends, it gets dropped instead of arriving late.
