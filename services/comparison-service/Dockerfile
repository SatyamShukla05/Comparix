FROM python:3.12-slim

WORKDIR /app

COPY .local /app/.local
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl libglib2.0-0 tesseract-ocr tesseract-ocr-eng && if [ -f /app/.local/company-proxy-root.crt ]; then cp /app/.local/company-proxy-root.crt /usr/local/share/ca-certificates/company-proxy-root.crt && update-ca-certificates; fi && rm -rf /var/lib/apt/lists/*

COPY shared /app/shared
RUN PIP_CERT=/etc/ssl/certs/ca-certificates.crt pip install --no-cache-dir /app/shared

COPY services/comparison-service/requirements.txt /app/requirements.txt
RUN PIP_CERT=/etc/ssl/certs/ca-certificates.crt pip install --no-cache-dir -r /app/requirements.txt

COPY services/comparison-service/app /app/app

EXPOSE 8003
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8003/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8003"]
