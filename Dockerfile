FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv==0.12.9

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

COPY src ./src
ENV PYTHONPATH=/app/src \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN useradd --create-home --uid 10001 repoagent \
    && mkdir -p /app/logs /app/data/models/bge \
    && chown repoagent:repoagent /app/logs
USER repoagent

EXPOSE 8000
CMD ["uvicorn", "repoagent.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
