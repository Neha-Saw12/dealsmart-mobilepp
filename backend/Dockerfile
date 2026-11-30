# DealsMart API image: used by the api, migrate, worker and scheduler services (deploy/docker-compose.yml).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# postgresql-client: pg_dump / pg_restore for backups (major version must be >= the server's; checked by check_config)
# gnupg: backups are encrypted to a public key
# upgrade: the base image's pending Debian security fixes are applied at every build
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends postgresql-client gnupg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin dealsmart \
 && mkdir -p var/media var/exports var/delivery-files var/backups \
 && chown -R dealsmart:dealsmart var
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"
# Workers: WEB_CONCURRENCY (uvicorn default). X-Forwarded-For is interpreted by the app itself (TRUSTED_PROXIES), not uvicorn.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header"]
