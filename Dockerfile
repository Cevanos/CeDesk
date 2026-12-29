FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

COPY --from=ghcr.io/astral-sh/uv:0.12.21 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

RUN useradd --create-home cedesk && mkdir -p /data/storage && chown cedesk /data/storage
USER cedesk
ENV CEDESK_STORAGE_LOCAL_PATH=/data/storage
EXPOSE 8100
# Migrations run separately (`cedesk migrate`, as the owner role), so the API container
# never holds the owner password (md 14.6).
CMD ["uv", "run", "--no-sync", "uvicorn", "cedesk.main:app", "--host", "0.0.0.0", "--port", "8100"]
