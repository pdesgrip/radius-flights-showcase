# Radius Flights — the demo image.
#
# Runs the app in DEMO mode: fictional fares from the built-in mock flight
# provider, straight-line drive-time estimates, and a banner on the page
# saying so. No supplier key is needed, and none is used if one is set —
# APP_ENV=demo forces the mock providers (see app/config.py).
#
#   docker build -t radius-flights-demo .
#   docker run --rm -p 8000:8000 radius-flights-demo
#   -> http://localhost:8000
FROM python:3.14-slim

# One worker: the app's flight quota and caches are per process.
ENV APP_ENV=demo \
    WEB_CONCURRENCY=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/radius

# Production dependencies only, every one pinned: requirements.txt holds the
# six direct pins and applies constraints.txt (their transitive closure).
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The application and its data tables. No tests, no scripts, no .env.
COPY app ./app
COPY data ./data

RUN groupadd --system --gid 10001 radius \
 && useradd --system --uid 10001 --gid radius --no-create-home radius
USER 10001:10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
