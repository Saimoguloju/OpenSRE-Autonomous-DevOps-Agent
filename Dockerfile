FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENSRE_DB_PATH=/app/data/opensre_incidents.db \
    POST_MORTEM_DIR=/app/data/post_mortems \
    METRICS_HOST=0.0.0.0 \
    METRICS_PORT=8000

WORKDIR /app

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 opensre

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# .dockerignore keeps .env, local DBs, venv and tests out of the image.
COPY . .

# Persistent state (incident DB + post-mortems) lives on the /app/data volume.
RUN mkdir -p /app/data/post_mortems && chown -R opensre:opensre /app/data

USER opensre

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); sys.exit(0)"

CMD ["python", "main.py"]
