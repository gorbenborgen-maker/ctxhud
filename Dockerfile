FROM python:3.12-slim

LABEL org.opencontainers.image.title="ctxhud" \
      org.opencontainers.image.description="Local-first terminal HUD for AI coding agents" \
      org.opencontainers.image.authors="gorbenborgen-maker" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/gorbenborgen-maker/ctxhud"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src

RUN pip install --upgrade pip && pip install . \
    && groupadd --system --gid 10001 ctxhud \
    && useradd --system --uid 10001 --gid ctxhud --create-home --shell /usr/sbin/nologin ctxhud \
    && chown -R ctxhud:ctxhud /app

USER ctxhud

ENTRYPOINT ["ctxhud"]
CMD ["--demo"]
