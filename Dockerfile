FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
# Lower memory use on small hosts
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2 OMP_THREAD_LIMIT=1 ORT_DISABLE_TELEMETRY=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY alembic.ini ./
COPY migrations migrations
COPY models models
COPY app app
RUN useradd --system --home /srv --shell /usr/sbin/nologin docusense && mkdir /data && chown docusense /data
USER docusense
EXPOSE 8000
# One worker: uploads are processed in-process, and rate limits are kept in memory.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips '*'"]
