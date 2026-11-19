"""Worker role: processes the two Postgres job queues. Run with: python -m app.worker

Each loop claims at most one photo cutout, one pending outfit and one due Discord notification
(app/notify.py); when all queues are empty it sleeps POLL_SECONDS. Several workers can run at once: claims use
SKIP LOCKED (see app/queues.py). SIGTERM finishes the current job and exits, so rolling
updates never cut a job in half.

Liveness: the loop touches HEARTBEAT_FILE every iteration; the Kubernetes probe fails if
it goes stale. Metrics: served on METRICS_PORT like the web pods.
"""

import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app import metrics, notify, queues
from app.config import get_settings
from app.db import get_engine
from app.db import _session_factory as session_factory

log = logging.getLogger("opencloset.worker")

POLL_SECONDS = float(os.environ.get("WORKER_POLL_SECONDS", "2"))
HEARTBEAT_FILE = Path(os.environ.get("WORKER_HEARTBEAT_FILE", "/tmp/worker-heartbeat"))

Remover = Callable[[bytes], bytes]


def make_remover() -> Remover:
    """Load rembg's U2-Net-p session once (the model file is baked into the image)."""
    from rembg import new_session, remove  # heavy import; only the worker needs it

    session = new_session(os.environ.get("REMBG_MODEL", "u2netp"))

    def remover(data: bytes) -> bytes:
        return remove(data, session=session)  # PNG with a transparent background

    return remover


def process_photo(remover: Remover) -> bool:
    """Claim and process one photo. Returns False if the queue was empty."""
    with session_factory()() as db:
        claimed = queues.claim_photo(db)
        if claimed is None:
            return False
        photo_id, attempts = claimed
        start = time.perf_counter()
        try:
            original = queues.load_original(db, photo_id)
            if original is None:  # deleted (item removed or photo replaced) since the claim
                metrics.JOBS.labels("photos", "gone").inc()
                return True
            queues.finish_photo(db, photo_id, remover(original))
        except Exception:
            db.rollback()
            status = queues.fail_photo(db, photo_id, attempts)
            log.exception("photo %d attempt %d failed -> %s", photo_id, attempts, status)
            metrics.JOBS.labels("photos", "failed" if status == "failed" else "retry").inc()
        else:
            log.info("photo %d cutout done", photo_id)
            metrics.JOBS.labels("photos", "done").inc()
        finally:
            metrics.JOB_DURATION.labels("photos").observe(time.perf_counter() - start)
    return True


def process_outfit() -> bool:
    """Claim and generate one pending outfit. Returns False if the queue was empty."""
    with session_factory()() as db:
        claimed = queues.claim_outfit(db)
        if claimed is None:
            return False
        outfit_id, attempts = claimed
        start = time.perf_counter()
        try:
            outfit = queues.generate_outfit(db, outfit_id)
        except Exception:
            db.rollback()
            status = queues.fail_outfit(db, outfit_id, attempts)
            log.exception("outfit %d attempt %d failed -> %s", outfit_id, attempts, status)
            metrics.JOBS.labels("outfits", "failed" if status == "failed" else "retry").inc()
        else:
            log.info("outfit %d %s (%s)", outfit_id, outfit.status, outfit.source)
            metrics.JOBS.labels("outfits", outfit.status).inc()
            if outfit.source:
                metrics.OUTFITS_GENERATED.labels(outfit.source, "worker").inc()
        finally:
            metrics.JOB_DURATION.labels("outfits").observe(time.perf_counter() - start)
    return True


def process_notification() -> bool:
    """Claim and send one due Discord DM. Returns False if none is due."""
    with session_factory()() as db:
        claimed = notify.claim_notification(db)
        if claimed is None:
            return False
        outfit_id, attempts = claimed
        try:
            notify.send_outfit_notification(db, outfit_id, attempts)
        except Exception:  # unexpected: the lease expires and it is retried later
            db.rollback()
            log.exception("notification for outfit %d attempt %d crashed", outfit_id, attempts)
    return True


def run_once(remover: Remover) -> bool:
    """One pass over the three queues. Returns True if any job was processed."""
    did_photo = process_photo(remover)
    did_outfit = process_outfit()
    did_notify = process_notification()
    return did_photo or did_outfit or did_notify


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    metrics.start_server(settings.metrics_port)
    log.info("loading background-removal model")
    remover = make_remover()
    log.info("worker started (poll every %.1fs)", POLL_SECONDS)

    while not stop.is_set():
        HEARTBEAT_FILE.touch()
        try:
            busy = run_once(remover)
        except Exception:  # e.g. database briefly unavailable: back off and retry
            log.exception("worker loop error")
            busy = False
        if not busy:
            stop.wait(POLL_SECONDS)
    get_engine().dispose()
    log.info("worker stopped")


if __name__ == "__main__":
    main()
