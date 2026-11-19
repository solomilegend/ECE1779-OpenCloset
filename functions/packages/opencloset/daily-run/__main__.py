"""DigitalOcean Function: trigger OpenCloset's daily outfit run (scheduled hourly).

POSTs to DAILY_RUN_URL with the X-Daily-Run-Secret header. The app queues outfits for users
whose local morning hour has arrived and answers 202 immediately; the worker generates them.
The call is idempotent (UNIQUE(user_id, date)), so a retried or duplicated run is harmless.
Raising marks the activation as failed, which shows in `doctl serverless activations list`.
Standard library only, so there is nothing to package.
"""

import json
import os
import urllib.error
import urllib.request

TIMEOUT_S = 20


def main(args):
    url = os.environ.get("DAILY_RUN_URL", "")
    secret = os.environ.get("DAILY_RUN_SECRET", "")
    if not url or not secret:
        raise RuntimeError("DAILY_RUN_URL and DAILY_RUN_SECRET must be set")

    request = urllib.request.Request(
        url,
        data=b"",
        method="POST",
        headers={"X-Daily-Run-Secret": secret, "User-Agent": "opencloset-daily-run-function"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            status = response.status
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:  # 401 bad secret, 503 disabled, 5xx app error
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"daily run failed: HTTP {exc.code} {detail}") from exc
    except urllib.error.URLError as exc:  # DNS, TLS, timeout, connection refused
        raise RuntimeError(f"daily run failed: {exc.reason}") from exc

    if status != 202:
        raise RuntimeError(f"daily run failed: unexpected HTTP {status} {body[:300]}")
    try:
        result = json.loads(body)
    except ValueError:
        result = {"raw": body[:300]}
    print(f"daily run ok: {result}")  # appears in the activation logs
    return {"body": {"status": status, **result}}
