FROM python:3.14.4-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.7 /uv /uvx /bin/

ARG RELEASE_VERSION=0.1.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELEASE_VERSION=${RELEASE_VERSION} \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        libgomp1 \
        libxcb1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN useradd --create-home --uid 10001 appuser \
    && chown appuser:appuser /app

USER appuser

COPY --chown=appuser:appuser pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=10001,gid=10001 \
    uv sync --frozen --no-dev --extra vision --extra ocr --no-install-project

COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser scripts/prepare_korean_ocr.py ./scripts/
RUN python scripts/prepare_korean_ocr.py

RUN --mount=type=cache,target=/home/appuser/.cache/uv,uid=10001,gid=10001 \
    uv sync --frozen --no-dev --extra vision --extra ocr --no-editable

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
