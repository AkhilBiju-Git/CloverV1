# Cloud Run image: one service serves the web app and the API (same as render.yaml).
FROM python:3.13-slim
RUN pip install --no-cache-dir uv
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/clover ./clover
COPY backend/data ./data
COPY frontend /app/frontend
ENV CLOVER_CACHE_HOURS=48
CMD exec .venv/bin/uvicorn clover.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'
