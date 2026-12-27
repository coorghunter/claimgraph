
FROM python:3.11-slim

RUN apt-get update \
    && apt-get install --no-install-recommends -y tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/ ./backend/
COPY data/policies/ ./data/policies/

# Remove local secrets and development-only environment files
RUN rm -f /app/backend/.env

WORKDIR /app/backend
RUN pip install --no-cache-dir .

ENV PYTHONPATH=/app/backend

WORKDIR /app

CMD ["sh", "-c", "cd /app/backend && alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
