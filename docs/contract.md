# Image contract

The interface between the application track and the platform track (Compose, Kustomize).
Change it only in a PR reviewed by both members.

## Image

Built from the repo-root `Dockerfile` (`python:3.13-slim`), runs as UID 10001. The rembg
U²-Net-p model is baked in (`U2NET_HOME=/app/models`), so pods never download it.

| Role    | Command                            | Notes                                              |
| ------- | ---------------------------------- | -------------------------------------------------- |
| web     | default `CMD` (uvicorn, port 8000) | trusts `X-Forwarded-*` from the LB                 |
| worker  | `python -m app.worker`             | photo cutouts, pending outfits, Discord DMs; ~550–700 MiB RAM |
| migrate | `alembic upgrade head`             | run once per rollout (Job / Compose)               |

The `test` build target adds pytest and `tests/`; its default command runs the suite.

## Environment variables

| Name                   | Required | Default            | Meaning                                                     |
| ---------------------- | -------- | ------------------ | ----------------------------------------------------------- |
| `DATABASE_URL`         | yes      |                    | `postgresql://user:pass@host:5432/db`                       |
| `SECRET_KEY`           | yes      |                    | ≥ 32 chars; signs session cookies (same on all pods)        |
| `SECURE_COOKIES`       | no       | `false`            | `true` once served over HTTPS                               |
| `MAX_UPLOAD_BYTES`     | no       | 10 MiB             | upload size limit                                           |
| `GEMINI_API_KEY`       | no       | empty              | empty → every outfit uses the rule-based fallback           |
| `GEMINI_MODEL`         | no       | `gemini-3.8-flash` | Gemini model id (2.5 models return 404 for new API keys)    |
| `OPEN_METEO_URL`       | no       | Open-Meteo API     | forecast endpoint (overridable for tests)                   |
| `METRICS_PORT`         | no       | `9100`             | Prometheus metrics port (web and worker); `0` disables      |
| `DB_VOLUME_BYTES`      | no       | 5 GiB              | Postgres volume size, reported next to the database size    |
| `WORKER_POLL_SECONDS`  | no       | `2`                | worker sleep when both queues are empty                     |
| `LOG_LEVEL`            | no       | `INFO`             | app log level (web and worker)                              |
| `DAILY_RUN_SECRET`     | no       | empty              | shared secret for `POST /internal/daily-run`; empty → 503   |
| `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID` | no | empty | Discord linking + DMs; all four enable it |
| `DISCORD_API_URL`      | no       | Discord API v10    | overridable for tests                                       |
| `PUBLIC_URL`           | no       | `http://localhost:8000` | base URL for links in Discord DMs                      |

On Kubernetes, `DATABASE_URL` is composed in the pod spec from `POSTGRES_USER`, `POSTGRES_DB`,
`DB_HOST` (ConfigMap `app-config`) and `POSTGRES_PASSWORD` (Secret `app-secrets`), so the password
must be URL-safe (e.g. `openssl rand -hex 16`). Secret keys: `DAILY_RUN_SECRET` (needed by the
daily-run CronJob when it is enabled); optional `GEMINI_API_KEY`, `GRAFANA_ADMIN_PASSWORD`.

## Endpoints and ports

- `GET /healthz` on 8000 returns `200 {"status":"ok"}` without touching the database (web probes).
- `POST /internal/daily-run` on 8000 (public through the Load Balancer): header
  `X-Daily-Run-Secret: <DAILY_RUN_SECRET>`. Queues a `pending` outfit for every user (with clothes)
  whose local `morning_hour` has arrived and returns `202 {"queued": n, "at": ...}` at once.
  Idempotent via `UNIQUE(user_id, date)`. `401` wrong/missing secret, `503` secret unset.
  Called hourly by the DigitalOcean Function (`functions/`) and, as a fallback, the `daily-run` CronJob.
- `GET /metrics` on **9100** (container port `metrics`, web and worker). Not part of the web
  Service, so it is not reachable through the Load Balancer. Pods opt in to scraping with the
  annotation `prometheus.io/scrape: "true"`.
- Worker liveness: `/tmp/worker-heartbeat` is touched on every loop; the probe fails if it is
  older than 120 s.

## Metrics

| Metric | Type | Labels | Source |
| --- | --- | --- | --- |
| `opencloset_http_request_duration_seconds` | histogram | method, route (template), status | web |
| `opencloset_queue_jobs` | gauge | queue (photos/outfits), status | web, read from Postgres |
| `opencloset_outfits_last_24h` | gauge | source (gemini/fallback) | web, read from Postgres |
| `opencloset_database_size_bytes`, `opencloset_database_volume_bytes` | gauge | | web |
| `opencloset_database_up` | gauge | | web |
| `opencloset_jobs_total` | counter | queue, result | worker |
| `opencloset_job_duration_seconds` | histogram | queue | worker |
| `opencloset_outfits_generated_total` | counter | source, where (web/worker) | web, worker |
| `opencloset_daily_run_outfits_queued_total` | counter | | web |
| `opencloset_discord_dms_total` | counter | kind (outfit/welcome), result (sent/retry/failed) | web, worker |

Database gauges are identical on every web pod; aggregate them with `max()`.
