FROM python:3.12-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl libglib2.0-0 tesseract-ocr tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*

COPY shared /app/shared
RUN pip install --no-cache-dir /app/shared

COPY services/document-service/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY services/document-service/app /app/app

EXPOSE 8002
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8002/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
