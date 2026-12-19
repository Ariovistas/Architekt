# syntax=docker/dockerfile:1
# Stage 1: build the React studio into src/architekt/static
FROM node:22-alpine AS ui
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: the Python app (no Node at runtime)
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ARCHITEKT_ALLOWED_HOSTS=localhost,127.0.0.1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY --from=ui /build/src/architekt/static ./src/architekt/static
RUN pip install --no-cache-dir . \
 && useradd --create-home --uid 10001 architekt \
 && mkdir -p /data && chown architekt /data
COPY samples ./samples
COPY scripts/docker-entrypoint.sh /usr/local/bin/architekt-entrypoint
USER architekt
VOLUME ["/data"]
EXPOSE 8750
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8750/healthz')"
ENTRYPOINT ["architekt-entrypoint"]
