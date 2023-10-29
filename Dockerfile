FROM python:3.12.4-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY server ./server

RUN python -m pip install --upgrade pip && \
    python -m pip install ".[postgres]"

RUN useradd --create-home --uid 10001 scratchpad && \
    mkdir -p /data && chown -R scratchpad:scratchpad /app /data

USER scratchpad
ENV DATABASE_URL=sqlite:////data/scratchpad.db \
    HOST=0.0.0.0 \
    PORT=8000

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

CMD ["python", "-m", "server"]
