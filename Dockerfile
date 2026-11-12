# One image, several roles (see docs/contract.md):
#   web     (default CMD)  uvicorn app.main:app
#   migrate                alembic upgrade head
#   worker                 (coming with the job queues)
#
# Targets: `runtime` (default, last stage) and `test` (adds pytest + tests/).

FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first so code edits don't invalidate this layer.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Unprivileged user; fixed UID so Kubernetes can enforce runAsNonRoot.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app


FROM base AS test
COPY requirements-dev.txt pytest.ini ./
RUN pip install -r requirements-dev.txt
COPY tests ./tests
USER 10001
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


FROM base AS runtime
USER 10001
EXPOSE 8000
# --proxy-headers: trust X-Forwarded-Proto from the load balancer so redirects keep https.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
