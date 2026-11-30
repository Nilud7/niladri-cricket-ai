# Container image for the public demo.
#
# By default the image builds its own database during `docker build`: it
# downloads the IPL archive from Cricsheet, loads it, runs the data-quality
# checks (a failing check fails the build) and writes the value catalog. This is
# what hosts without persistent disks need, such as Render.
#
# To use a database you built yourself instead, skip that step and mount the
# file read-only at run time (see `make docker-run`):
#     docker build --build-arg BAKE_DB=0 -t cricket-ai .
#
# Secrets (GEMINI_API_KEY) are never copied into the image. Pass them at run
# time through the host's secret store or --env-file.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv/app

# Dependencies first, so this layer is reused when only application code changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY prompts ./prompts
COPY scripts ./scripts
COPY data/seed ./data/seed

# Download Cricsheet data and build the database inside the image (default).
# The files stay owned by root, so the application user below can only read them.
ARG BAKE_DB=1
RUN if [ "$BAKE_DB" = "1" ]; then \
        python -m scripts.download_cricsheet \
        && python -m scripts.build_db \
        && python -m scripts.qa_db \
        && python -m scripts.build_value_catalog \
        && rm -rf data/raw; \
    fi

# Run as an unprivileged user. The only path it may write to is /srv/state,
# which holds the small SQLite file for the cache and clip reviews.
RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /srv/state \
    && chown appuser /srv/state
USER appuser

ENV APP_ENV=prod \
    DB_PATH=/srv/app/data/cricket.duckdb \
    APP_STATE_DB=/srv/state/app_state.sqlite

# Hosts such as Render tell the app which port to use through $PORT;
# 7860 is the fallback when nothing is set.
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, sys, urllib.request; port = os.environ.get('PORT', '7860'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3).status == 200 else 1)"

# One worker with threads: the rate limiter keeps its counters in memory, so a
# single process keeps the limit exact. The timeout leaves room for a model
# call with retries. No gunicorn access log: the app writes its own JSON line
# per request. `exec` makes gunicorn PID 1 so it receives stop signals.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT:-7860} --workers 1 --threads 4 --timeout 90 'app:create_app()'"]
