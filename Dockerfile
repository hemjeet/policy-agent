# ── Build stage ───────────────────────────────────────────────────────
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python deps to a temp location (gradio first so its pydantic<2.12 metadata
# doesn't conflict with typesafe-sdk>=0.7.5's pydantic>=2.12.0 requirement)
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install gradio==5.35.0 && \
    PYTHONPATH=/install/lib/python3.11/site-packages pip install --no-cache-dir --prefix=/install -r requirements.txt

# ── Runtime stage ─────────────────────────────────────────────────────
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/install/bin:$PATH" \
    PYTHONPATH="/install/lib/python3.11/site-packages"

WORKDIR /app

# Install only runtime system deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Copy installed Python packages from builder
COPY --from=builder /install /install

# Create non-root user (compatible with OpenShift arbitrary UID + GID 0)
RUN groupadd -r appuser && useradd -r -g 0 -u 1001 -d /app appuser

# Copy application code (after .dockerignore filters out junk)
COPY --chown=1001:0 . .

# Grant group 0 (root group) read/write/execute on /app and read/exec on /install for OpenShift SCC
RUN chgrp -R 0 /app && chmod -R g=u /app && \
    chmod -R a+rX /install

# Switch to numeric non-root UID (OpenShift overrides UID within namespace range, keeps GID 0)
USER 1001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"]

CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port 8000 --workers ${UVICORN_WORKERS:-1} --proxy-headers --forwarded-allow-ips='*'"]