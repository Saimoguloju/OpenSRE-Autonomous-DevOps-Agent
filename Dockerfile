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

# Optional: bundle kubectl for real-mode Kubernetes remediation, e.g.
#   docker build --build-arg INSTALL_KUBECTL=true -t opensre:1.4.0 .
# The binary is verified against the official SHA-256 before install.
ARG INSTALL_KUBECTL=false
ARG KUBECTL_VERSION=v1.31.4
ARG TARGETARCH=amd64
RUN if [ "$INSTALL_KUBECTL" = "true" ]; then \
      python -c "import hashlib,os,urllib.request as u; \
b='https://dl.k8s.io/release/'+os.environ['KUBECTL_VERSION']+'/bin/linux/'+os.environ['TARGETARCH']+'/kubectl'; \
d=u.urlopen(b).read(); s=u.urlopen(b+'.sha256').read().decode().split()[0]; \
assert hashlib.sha256(d).hexdigest()==s, 'kubectl checksum mismatch'; \
open('/usr/local/bin/kubectl','wb').write(d); os.chmod('/usr/local/bin/kubectl',0o755)"; \
    fi

# .dockerignore keeps .env, local DBs, venv and tests out of the image.
COPY . .

# Persistent state (incident DB + post-mortems) lives on the /app/data volume.
RUN mkdir -p /app/data/post_mortems && chown -R opensre:opensre /app/data

USER opensre

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); sys.exit(0)"

CMD ["python", "main.py"]
