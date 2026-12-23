FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check
RUN useradd --create-home app
COPY inbound_desk ./inbound_desk
USER app
CMD ["sh", "-c", "exec python -m uvicorn inbound_desk.api:app --host 0.0.0.0 --port \"${PORT:-8000}\" --limit-concurrency 64 --no-access-log"]
