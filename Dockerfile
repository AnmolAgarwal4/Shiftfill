# Override with --build-arg if Docker Hub rate-limits you, e.g.
# public.ecr.aws/docker/library/python:3.12-slim
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml ./
RUN mkdir -p app && touch app/__init__.py && pip install -e ".[dev]"

COPY . .

# Railway/Render set $PORT. Migrations run on start so a fresh database just works.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
