# Comparix / Redline Microservices Backend

Microservices backend for **Redline** (Comparix), split from the monolithic application while preserving the exact `/api/*` contract defined in `frontend-contract/api.ts` and `frontend-contract/types.ts`.

## Architecture

```
Client / Frontend (port 5173 or 8081)
          │
          ▼
   ┌──────────────┐   auth_request (/internal/verify)
   │   gateway    │──────────────────────────────────────┐
   │ (Nginx :8000 (host :8081))│                                      ▼
   └──────┬───────┘                             ┌────────────────┐
          │ /api/auth/*, /api/admin/* ─────────▶│  auth-service  │ (schema: auth)
          │ /api/references*, /api/precheck,    └────────────────┘
          │ /api/scan-to-pdf, /api/limits ─────▶┌────────────────┐
          │                                     │document-service│ (schema: documents)
          │ /api/health, /api/jobs*, /api/batch,└────────────────┘
          │ /api/demo, /api/history, /api/stats ────────────────┐
                                                                ▼
                                                      ┌───────────────────┐
                                                      │comparison-service │ (schema: comparisons)
                                                      └─────────┬─────────┘
                                                                │ Celery / Redis
                                                                ▼
                                                      ┌───────────────────┐
                                                      │   engine-worker   │
                                                      └─────────┬─────────┘
                                                                │ S3 / MinIO
                                                                ▼
                                                      ┌───────────────────┐
                                                      │       MinIO       │
                                                      └───────────────────┘
```

### Services & Packages
| Component | Responsibility |
|---|---|
| `gateway/` | Nginx reverse proxy on container port `8000` (host port `8081`). Validates sessions with `auth-service`, strips incoming `X-User-*` and `X-Internal-Secret` headers, blocks `/internal/*`, and allows anonymous access only on public routes and share links (`GET /api/jobs/{id}`, `GET /api/jobs/{id}/files/{name}`). |
| `shared/redline_core/` | Shared comparison engine (`engine/`), Pydantic schemas (`schemas.py`), demo generator (`demo.py`), hardened Google Drive fetcher (`remote.py`), `LocalStorage`/`S3Storage` (`storage.py`), upload validator (`validation.py`), internal auth helpers (`internal.py`), audit emitter (`audit_client.py`), and JSON logging (`logging.py`). |
| `services/auth-service/` | `/api/auth/*`, `/api/admin/*`, PBKDF2-HMAC-SHA256 passwords, HMAC session cookies (`redline_session`), login throttling, and `audit_log` (`auth` schema). |
| `services/document-service/` | `/api/references*`, `/api/precheck`, `/api/scan-to-pdf`, `/api/limits`, plus internal reference retrieval and counts (`documents` schema). |
| `services/comparison-service/` | `/api/health`, `/api/jobs*`, `/api/batch*`, `/api/demo`, `/api/history`, `/api/stats`, `/api/jobs/{id}/snip`, `/api/jobs/{id}/approval`, file downloads, and worker callbacks (`comparisons` schema). |
| `services/engine-worker/` | Celery worker consuming `run_job`, executing `redline_core.engine.pipeline.run_validation`, uploading outputs to MinIO/S3, and posting results back to `comparison-service`. |

## Hardening Implemented
- Deleting a job (`DELETE /api/jobs/{id}`) removes both the DB record and all stored artifacts (`storage.delete_prefix`); `GET /api/jobs/{id}/files/{name}` returns `404` for deleted or missing jobs.
- Session cookie `redline_session` is marked `Secure` when served over HTTPS (`X-Forwarded-Proto: https` or `https` scheme).
- `auth-service` refuses startup if `SECRET_KEY` is unset and `.secret` cannot be created or read (no hardcoded fallback secret).
- Heavy PDF inspection (`vet_pdf`, `auto_match`, `fingerprints`, `images_to_pdf`, `snip_compare`) and Google Drive downloads execute off the async event loop (`asyncio.to_thread`).
- Google Drive downloader (`redline_core.remote.fetch_drive_pdf`) disables automatic redirects and re-validates the URL scheme (`https`) and allowed host on every redirect hop.

## Quick Start (Docker Compose)

1. Copy `.env.example` to `.env` and replace placeholder secrets (`SECRET_KEY`, `INTERNAL_SECRET`, DB/MinIO passwords):
   ```bash
   cp .env.example .env
   ```
2. Start all services:
   ```bash
   docker compose up --build
   ```
3. Open the Comparix React application and API gateway at **`http://localhost:8081`**. During frontend development, run `cd frontend && npm install && npm run dev` and open **`http://localhost:5173`**; `/api/*` requests proxy to the gateway on port 8081.

For networks that inspect HTTPS with a company certificate, put the Base-64 root certificate at `.local/company-proxy-root.crt`; Docker build steps trust that CA for pip and npm without disabling TLS verification. The certificate stays Git-ignored.

## Running Tests Locally

Each package/service has its own pytest suite:

```bash
# Shared engine, checks, features, storage, Drive hardening
pytest shared/tests

# Individual services (run inside each service directory)
cd services/auth-service && pytest tests
cd services/document-service && pytest tests
cd services/comparison-service && pytest tests
cd services/engine-worker && pytest tests

# Full end-to-end suite across all services + gateway
pytest tests/e2e
```
