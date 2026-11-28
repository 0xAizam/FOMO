FROM python:3.12-slim
WORKDIR /app
# Node.js is needed for gmgn-cli (the GMGN data source).
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm \
    && npm install -g gmgn-cli \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml .
COPY app app
RUN pip install --no-cache-dir .
COPY scripts scripts
COPY alembic alembic
COPY alembic.ini .
# Run as an unprivileged user. /app/.runtime holds the GMGN rate-limit state and the bot-token encryption key
# (mounted as a volume in docker-compose so the app and the worker share it and it survives rebuilds).
RUN useradd --create-home --uid 10001 fomo && mkdir -p /app/.runtime /app/backups && chown -R fomo /app
USER fomo
# Secrets are NOT baked into the image: pass them at runtime with `env_file: .env`.
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
