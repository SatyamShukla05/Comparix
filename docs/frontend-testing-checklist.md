# Frontend Integration & Testing Checklist

Use this checklist when connecting your frontend (built against `frontend-contract/api.ts` and `frontend-contract/types.ts`) to the microservices gateway at `http://localhost:8000`.

## 1. Environment & Proxy Setup
- [ ] Start the stack with `docker compose up --build` (or ensure `gateway` is listening on port `8000`).
- [ ] Point your frontend dev server (`/api` proxy in Vite/Next/Nginx) to `http://localhost:8000`.
- [ ] Verify `CORS_ORIGINS` in `.env` includes your frontend origin (default: `http://localhost:5173`, `http://localhost:8080`).
- [ ] Confirm `GET /api/health` returns `200 {"status": "ok", "version": "2.0.0"}` and `GET /api/limits` returns limits and `ocr_available`.

## 2. Authentication & Session Flow
- [ ] On first run with an empty database, `POST /api/auth/signup` creates the first user with `role: "admin"` and sets the `HttpOnly` cookie `redline_session`.
- [ ] Subsequent signups receive `role: "user"` (or `403` when `ALLOW_SIGNUP=false`).
- [ ] `GET /api/auth/me` returns `401` before login (confirming the frontend handles `SIGNED_OUT` event cleanly) and `200` with `User` after login/signup.
- [ ] `POST /api/auth/logout` returns `204` and clears `redline_session`.
- [ ] When testing behind TLS/HTTPS reverse proxy (`X-Forwarded-Proto: https`), verify `Set-Cookie` includes `Secure`.

## 3. Reference Library, Precheck & Scan-to-PDF (`document-service`)
- [ ] `POST /api/references` uploads a golden reference PDF (`201`), `GET /api/references` lists it, `GET /api/references/{id}/file` previews it, and `DELETE /api/references/{id}` returns `204`.
- [ ] `POST /api/precheck` with two PDFs (including mismatched page counts) returns `reference`, `candidate`, `comparison`, and `auto_preview`.
- [ ] `POST /api/scan-to-pdf` with image blobs in `color`, `gray`, and `bw` modes returns a valid downloadable PDF.
- [ ] Invalid uploads return expected status codes: non-PDF (`400`), corrupted/password-locked (`422`), oversized/too many pages (`413`).

## 4. Comparisons, Worker Pipeline & Downloads (`comparison-service` + `engine-worker`)
- [ ] `POST /api/demo` returns `202` and transitions `queued -> running -> done` when polled via `GET /api/jobs/{id}`.
- [ ] `POST /api/jobs` works with uploaded files, a saved `reference_id`, and a valid `"Anyone with the link"` Google Drive URL (and rejects non-Drive URLs with `422`).
- [ ] Page modes (`all`, `start`, `end`, `custom`, `auto`) and `POST /api/jobs/{id}/rerun` work as expected.
- [ ] `POST /api/batch` works in both `one_to_many` and `chain` modes, and `GET /api/batch/{id}` tracks progress.
- [ ] File viewer/downloads (`highlighted.pdf`, `report.pdf`, `report.xlsx`, `summary.html`, `result.json`, `diff_<n>.png`, `reference_view.pdf`, `candidate_view.pdf`) succeed, with friendly `Redline_*` / `Report_*` filenames when `?download=true` is passed.
- [ ] `POST /api/jobs/{id}/snip` returns side-by-side crops and `diff` base64 PNG; `POST /api/jobs/{id}/approval` persists `approved` / `changes_requested` / `none`.

## 5. Share Links, Isolation, Admin & Deletion Hardening
- [ ] Opening a job link (`GET /api/jobs/{id}` and `GET /api/jobs/{id}/files/{name}`) in an incognito/signed-out browser works without signing in.
- [ ] Protected routes (`GET /api/jobs`, `DELETE /api/jobs/{id}`, `GET /api/history`, `GET /api/stats`) remain blocked (`401`) when signed out, and isolated between non-admin users (`404` on another user's job).
- [ ] `DELETE /api/jobs/{id}` returns `204` and subsequent `GET /api/jobs/{id}/files/report.pdf` returns `404`.
- [ ] As admin, `GET /api/admin/users`, `POST /api/admin/users/{id}/role`, and `GET /api/admin/audit` show accurate comparison counts and audit entries.
