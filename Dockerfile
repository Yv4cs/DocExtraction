# One image. docker-compose.yml runs it as two containers (API, review UI);
# render.yaml runs both in one container with `docextract-serve`.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# Dependencies first: this layer is cached until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
# Sample documents with saved results, loaded only when DOCEXTRACT_SEED_SAMPLES=1 (public demo).
COPY data/samples ./data/samples

# Uploaded files and the SQLite database live in /data: docker-compose.yml mounts a volume there.
ENV DOCEXTRACT_DATA_DIR=/data
RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app

EXPOSE 8000
CMD ["uvicorn", "docextract.api:app", "--host", "0.0.0.0", "--port", "8000"]
