# Production backend container (non-root, persistent /data volume, single Uvicorn worker for SQLite)
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NL_TO_SQL_DATA_DIR=/data

WORKDIR /app/backend

RUN addgroup --system nl2sql && adduser --system --ingroup nl2sql nl2sql \
    && mkdir -p /data/databases /data/uploaded_datasets \
    && chown -R nl2sql:nl2sql /data /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY --chown=nl2sql:nl2sql backend/ ./

USER nl2sql

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)" || exit 1

# Single worker recommended while SQLite is the backing store.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
