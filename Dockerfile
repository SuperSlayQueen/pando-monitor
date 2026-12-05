FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# curl нужен только как зависимость отладки; healthcheck использует Python.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Приложение не работает от root.
RUN useradd --create-home --uid 10001 leadjam \
    && mkdir -p /app/data \
    && chown -R leadjam:leadjam /app
USER leadjam

# tini корректно пробрасывает SIGTERM в Python — это нужно для graceful shutdown.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "main.py"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=40s --retries=3 \
    CMD python /app/healthcheck.py || exit 1
