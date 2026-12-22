FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN mkdir -p /app/uploads && useradd --create-home gangshow && chown -R gangshow /app
USER gangshow

EXPOSE 8000
# SEED_DEMO=true creates the demo group on start (idempotent).
# One worker on purpose: the scheduler and rate limiter live in-process.
CMD ["sh", "-c", "alembic upgrade head && if [ \"$SEED_DEMO\" = true ]; then python -m scripts.seed; fi && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
