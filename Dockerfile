# One image, several roles (see docs/contract.md):
#   web     (default CMD)  uvicorn app.main:app
#   migrate                alembic upgrade head
#   worker                 python -m app.worker
#
# Targets: `runtime` (default, last stage) and `test` (adds pytest + tests/).

FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    U2NET_HOME=/app/models \
    NUMBA_CACHE_DIR=/tmp/numba-cache \
    HOME=/tmp

WORKDIR /app

# Dependencies first so code edits don't invalidate this layer.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the 4.6 MB U2-Net-p model into the image so worker pods start without downloading it.
# Importing rembg also fills numba's JIT cache (NUMBA_CACHE_DIR); hand it to the app user,
# which must be able to write there at runtime.
RUN python -c "from rembg import new_session; new_session('u2netp')" \
    && chmod -R a+rX /app/models \
    && ls -l /app/models/models/u2netp/u2netp.onnx \
    && chown -R 10001:10001 /tmp/numba-cache

# Unprivileged user; fixed UID so Kubernetes can enforce runAsNonRoot.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app


FROM base AS test
COPY requirements-dev.txt pytest.ini ./
RUN pip install -r requirements-dev.txt
COPY tests ./tests
COPY functions ./functions
USER 10001
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


FROM base AS runtime
USER 10001
EXPOSE 8000
# --proxy-headers: trust X-Forwarded-Proto from the load balancer so redirects keep https.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
