"""Prometheus metrics.

Served by a small HTTP server on METRICS_PORT (default 9100), separate from the app port,
so /metrics is reachable by the in-cluster Prometheus but not through the public Load
Balancer (the web Service only exposes port 80/443 -> 8000).

- Web pods: request latency/count, outfits generated on demand, and database gauges
  (queue lengths, outfit sources over the last 24 h, database size vs the volume) that are
  read from Postgres at scrape time. Every web pod reports the same database gauges;
  dashboards aggregate them with max().
- Worker: jobs processed and their duration, outfits generated.
"""

import logging
import time

from prometheus_client import REGISTRY, Counter, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import text
from starlette.requests import Request

from app.catalog import JOB_STATUSES, OUTFIT_SOURCES, OUTFIT_STATUSES

log = logging.getLogger(__name__)

REQUEST_LATENCY = Histogram(
    "opencloset_http_request_duration_seconds",
    "HTTP request latency by route template.",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
JOBS = Counter(
    "opencloset_jobs_total", "Background jobs finished by the worker.", ["queue", "result"]
)
JOB_DURATION = Histogram(
    "opencloset_job_duration_seconds",
    "Time to process one background job.",
    ["queue"],
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60),
)
DAILY_RUN_QUEUED = Counter(
    "opencloset_daily_run_outfits_queued_total",
    "Outfits queued by POST /internal/daily-run (DO Function or CronJob).",
)
DISCORD_DMS = Counter(
    "opencloset_discord_dms_total",
    "Discord DMs by kind (outfit, welcome) and result (sent, retry, failed).",
    ["kind", "result"],
)
OUTFITS_GENERATED = Counter(
    "opencloset_outfits_generated_total",
    "Outfits generated, by source (gemini or fallback) and where (web or worker).",
    ["source", "where"],
)


async def track_requests(request: Request, call_next):
    """ASGI middleware: time each request, labelled by route template (not raw path)."""
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        # Unmatched paths share one label so random URLs can't create unbounded series.
        label = getattr(route, "path", None) or "unmatched"
        REQUEST_LATENCY.labels(request.method, label, str(status)).observe(
            time.perf_counter() - start
        )


class DatabaseCollector:
    """Gauges computed from Postgres on each scrape."""

    def __init__(self, engine_factory, volume_bytes: int):
        self._engine_factory = engine_factory
        self._volume_bytes = volume_bytes

    def describe(self):
        return []  # avoid querying the database when the collector is registered

    def collect(self):
        up = GaugeMetricFamily("opencloset_database_up", "1 if the metrics query succeeded.")
        queue = GaugeMetricFamily(
            "opencloset_queue_jobs", "Jobs in each queue by status.", labels=["queue", "status"]
        )
        outfits = GaugeMetricFamily(
            "opencloset_outfits_last_24h",
            "Outfits generated in the last 24 hours by source; the fallback share is the "
            "fallback rate.",
            labels=["source"],
        )
        size = GaugeMetricFamily("opencloset_database_size_bytes", "Size of the database.")
        volume = GaugeMetricFamily(
            "opencloset_database_volume_bytes", "Size of the Postgres volume (PVC request)."
        )
        volume.add_metric([], self._volume_bytes)
        try:
            with self._engine_factory().connect() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '2s'"))
                photos = dict(conn.execute(text(
                    "SELECT status, count(*) FROM photos GROUP BY status")).all())
                outfit_rows = dict(conn.execute(text(
                    "SELECT status, count(*) FROM outfits GROUP BY status")).all())
                sources = dict(conn.execute(text(
                    "SELECT source, count(*) FROM outfits WHERE status = 'done' "
                    "AND source IS NOT NULL AND created_at > now() - interval '24 hours' "
                    "GROUP BY source")).all())
                db_size = conn.scalar(text("SELECT pg_database_size(current_database())"))
        except Exception as exc:  # never fail the scrape; report the database as down
            log.warning("metrics query failed: %s", exc)
            up.add_metric([], 0)
            yield up
            yield volume
            return
        up.add_metric([], 1)
        for status in JOB_STATUSES:
            queue.add_metric(["photos", status], photos.get(status, 0))
        for status in OUTFIT_STATUSES:
            queue.add_metric(["outfits", status], outfit_rows.get(status, 0))
        for source in OUTFIT_SOURCES:
            outfits.add_metric([source], sources.get(source, 0))
        size.add_metric([], db_size)
        for family in (up, queue, outfits, size, volume):
            yield family


_db_collector_registered = False


def register_database_collector(engine_factory, volume_bytes: int) -> None:
    global _db_collector_registered
    if not _db_collector_registered:
        REGISTRY.register(DatabaseCollector(engine_factory, volume_bytes))
        _db_collector_registered = True


def start_server(port: int):
    """Start the metrics HTTP server in a background thread. Returns the server or None."""
    if port <= 0:
        return None
    try:
        server, _thread = start_http_server(port)
    except OSError as exc:  # e.g. port in use under `uvicorn --reload`; the app still runs
        log.warning("metrics server not started on port %d: %s", port, exc)
        return None
    log.info("metrics on :%d/metrics", port)
    return server
