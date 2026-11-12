# Image contract

The interface between the application track and the platform track (Compose, Kustomize).
Change it only in a PR reviewed by both members.

## Image

Built from the repo-root `Dockerfile` (`python:3.13-slim`), runs as UID 10001.

| Role    | Command                            | Notes                                   |
| ------- | ---------------------------------- | --------------------------------------- |
| web     | default `CMD` (uvicorn, port 8000) | trusts `X-Forwarded-*` from the LB      |
| migrate | `alembic upgrade head`             | run once per rollout (Job / Compose)    |
| worker  | _TBD_                              | added with the job queues               |

The `test` build target adds pytest and `tests/`; its default command runs the suite.

## Environment variables

| Name               | Required | Default  | Meaning                                              |
| ------------------ | -------- | -------- | ---------------------------------------------------- |
| `DATABASE_URL`     | yes      |          | `postgresql://user:pass@host:5432/db`                |
| `SECRET_KEY`       | yes      |          | ≥ 32 chars; signs session cookies (same on all pods) |
| `SECURE_COOKIES`   | no       | `false`  | `true` once served over HTTPS                        |
| `MAX_UPLOAD_BYTES` | no       | 10 MiB   | upload size limit                                    |

On Kubernetes, `DATABASE_URL` is composed in the pod spec from `POSTGRES_USER`, `POSTGRES_DB`,
`DB_HOST` (ConfigMap `app-config`) and `POSTGRES_PASSWORD` (Secret `app-secrets`), so the password
must be URL-safe (e.g. `openssl rand -hex 16`).

## Endpoints

- `GET /healthz` returns `200 {"status":"ok"}` without touching the database (liveness/readiness).
- `GET /metrics` returns Prometheus metrics (_TBD_).
