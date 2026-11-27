FROM python:3.12-slim
WORKDIR /app
# Node.js is needed for gmgn-cli (the GMGN data source).
RUN apt-get update     && apt-get install -y --no-install-recommends nodejs npm     && npm install -g gmgn-cli     && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml .
RUN pip install --no-cache-dir .
COPY app app
COPY scripts scripts
COPY alembic alembic
COPY alembic.ini .
# Secrets are NOT baked into the image: pass them at runtime with `env_file: .env`.
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
