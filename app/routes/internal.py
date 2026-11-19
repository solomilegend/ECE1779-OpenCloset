"""Internal endpoints called by schedulers, not browsers.

POST /internal/daily-run is called hourly by the DigitalOcean Function (functions/) or, as a
fallback, the Kubernetes CronJob. It only queues work and returns 202 straight away; the worker
generates the outfits, so the caller never waits on Gemini and nothing times out.

Authentication is a shared secret in the X-Daily-Run-Secret header (DAILY_RUN_SECRET), compared
in constant time. The caller holds no database credentials. /internal/ is exempt from the
same-origin check in app/main.py because it is not called from a browser.
"""

import hmac
import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse

from app import metrics, queues
from app.auth import DB
from app.config import get_settings

log = logging.getLogger(__name__)

router = APIRouter(prefix="/internal")


@router.post("/daily-run", status_code=202)
def daily_run(db: DB, x_daily_run_secret: Annotated[str | None, Header()] = None):
    expected = get_settings().daily_run_secret
    if expected is None:
        raise HTTPException(status_code=503, detail="Daily run is disabled (DAILY_RUN_SECRET unset)")
    if not x_daily_run_secret or not hmac.compare_digest(
        x_daily_run_secret.encode(), expected.encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid daily-run secret")

    now = datetime.now(UTC)
    queued = queues.enqueue_daily(db, now)
    metrics.DAILY_RUN_QUEUED.inc(queued)
    log.info("daily run at %s queued %d outfit(s)", now.isoformat(timespec="seconds"), queued)
    return JSONResponse({"queued": queued, "at": now.isoformat(timespec="seconds")}, status_code=202)
