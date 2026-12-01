FROM python:3.12-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl libglib2.0-0 tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*

COPY shared /app/shared
RUN pip install --no-cache-dir /app/shared

COPY services/engine-worker/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY services/engine-worker/app /app/app

EXPOSE 8004
HEALTHCHECK --interval=15s --timeout=5s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8004/health || exit 1

CMD ["python", "-m", "app.runner"]
