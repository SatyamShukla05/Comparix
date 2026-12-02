# Redline: complete backend prompt

**How to use:** paste this whole file into a coding AI (Claude Code, Cursor, etc.). If it is too long for one message, send sections 1–5 first, then 6–9, then 10–13.

---

## 1. Goal

Build the backend of **Redline**, a service that compares two PDFs (a **reference** and a **candidate**) and reports every difference: text, fonts, layout, headers, footers, signatures, watermarks, images, links, tables, forms, accessibility and security. It returns scores, a PASS / REVIEW / FAIL verdict, located issues, and downloadable reports. It serves a React frontend over a JSON API under `/api`.

## 2. Stack

| Purpose | Library |
|---|---|
| API | Python 3.12, FastAPI 0.115, Uvicorn, python-multipart |
| Config and schemas | Pydantic 2, pydantic-settings |
| Database | SQLAlchemy 2; SQLite by default, PostgreSQL (psycopg 3) in production |
| Background jobs | FastAPI BackgroundTasks by default; Celery 5.4 + Redis when enabled |
| File storage | Local disk by default; S3 / MinIO (boto3) when a bucket is set |
| PDF | PyMuPDF (text, render, annotations), pikepdf (structure), pdfplumber (tables) |
| Vision | opencv-python-headless, numpy (<2.1), Pillow, scikit-image (SSIM) |
| Reports | ReportLab (PDF), openpyxl (Excel) |
| Other | pyspellchecker, httpx, Tesseract (optional OCR), pytest |

## 3. Project layout

```
backend/
  requirements.txt  Dockerfile
  app/
    main.py        routes and request validation
    config.py      settings
    schemas.py     Pydantic models
    db.py          ORM models, audit(), init_db()
    auth.py        passwords, sessions, roles, login throttle
    storage.py     LocalStorage / S3Storage with one interface
    jobs.py        process_job(job_id)
    tasks.py       Celery app
    remote.py      Google Drive download
    demo.py        generates two sample PDFs
    engine/
      pipeline.py  preflight.py  pages.py  extract.py  compare.py  regions.py
      integrity.py  checks.py  visual.py  analysis.py  highlight.py
      report.py  excel.py  html_summary.py  scan.py  snip.py
  tests/
```

Keep the engine independent of the web layer: `run_validation(ref_path, test_path, out_dir, options, ref_name, test_name) -> CompareResult`.

## 4. Settings (environment or `.env`)

| Name | Default |
|---|---|
| database_url | `sqlite:///./data/app.db` |
| redis_url | `redis://localhost:6379/0` |
| use_celery | `false` |
| storage_dir | `./data/storage` |
| s3_bucket, s3_endpoint, s3_access_key, s3_secret_key | unset |
| s3_region | `us-east-1` |
| cors_origins | `["http://localhost:5173", "http://localhost:8080"]` |
| max_upload_mb | 30 (per PDF) |
| max_pages | 100 (per PDF) |
| max_batch | 20 |
| secret_key | unset: generate 32 random bytes into `.secret` beside the storage folder |
| session_days | 7 |
| allow_signup | `true` |

## 5. Data model

UUID strings as ids; timestamps in UTC.

- **jobs:** id, status (`queued|running|done|failed`, indexed), reference_name, candidate_name, options (JSON), result (JSON, nullable), error, created_at, finished_at, batch_id (indexed), owner_id (indexed), approval (JSON `{status, note, by, at}`)
- **reference_pdfs:** id, name, size, created_at, owner_id (indexed). A reusable "golden" reference.
- **users:** id, username (unique, stored lower-case), display_name, email (nullable), password_hash, role (`admin|user`), created_at
- **audit_log:** id (auto int), at (indexed), user_id, username, action, target, detail

`init_db()` creates tables and adds missing columns to older databases. `audit()` must never break a request.

## 6. Authentication and permissions

- Passwords: PBKDF2-HMAC-SHA256, 200,000 iterations, 16-byte salt, stored as `pbkdf2$iterations$salt$hash`; constant-time compare.
- Session: HMAC-SHA256 signed token `{uid, exp}` in cookie `redline_session` (HttpOnly, SameSite=Lax). Also accept `Authorization: Bearer <token>`.
- The **first account becomes admin** and may sign up even when sign-up is off.
- Username: 3–32 characters of letters, numbers, dot, dash, underscore. Password: 6–128.
- Throttle: 8 failed logins per IP + username within 15 minutes returns 429.
- Users see only their own jobs and references. Admins see everything. Someone else's job returns 404, not 403.
- Admins cannot remove their own admin role.
- Share links: `GET /api/jobs/{id}` and job file downloads work without signing in, protected by the unguessable id.
- Audit actions: signup, login, logout, role, scan, compare, download, snip, approval, delete.

## 7. API

Errors are `{"detail": "readable message"}`. Codes: 400 bad id or not a PDF, 401, 403, 404, 409, 413 too large, 422 invalid input, 429.

| Method and path | Access | Input → output |
|---|---|---|
| GET `/api/health` | public | `{status, version: "2.0.0"}` |
| GET `/api/limits` | public | `{max_upload_mb, max_pages, max_batch, ocr_available, signup_enabled, version}` |
| POST `/api/auth/signup` | public | `{username, password, email?}` → 201 User, sets cookie |
| POST `/api/auth/login` | public | `{username, password}` → User |
| POST `/api/auth/logout` | any | 204 |
| GET `/api/auth/me` | user | User |
| GET `/api/admin/users` | admin | users with `comparisons` count |
| POST `/api/admin/users/{id}/role` | admin | `{role}` → User |
| GET `/api/admin/audit?limit=200` | admin | newest first, limit 1–1000 |
| GET, POST `/api/admin/invitations` | admin | list invites / create one-use expiring link (optional email restriction) |
| DELETE `/api/admin/invitations/{id}` | admin | revoke an unused invitation |
| POST `/api/precheck` | user | PDF sources → `{reference, candidate, comparison, auto_preview}` |
| POST `/api/scan-to-pdf` | user | `images[]`, mode `color|gray|bw`, crop → PDF; max 40 images, 20 MB each |
| POST `/api/jobs` | user | PDF sources + `options` JSON string → 202 Job |
| GET `/api/jobs?limit=20` | user | own jobs without `result`, max 100 |
| GET `/api/jobs/{id}` | owner/admin | Job and processing milestone |
| PATCH `/api/jobs/{id}/issues/{issue_id}` | owner/admin | Persist an issue review decision |
| GET, POST `/api/jobs/{id}/shares` | owner/admin | List active links / create an expiring read-only link |
| DELETE `/api/jobs/{id}/shares/{share_id}` | owner/admin | Revoke a share link |
| GET `/api/shared/{token}` | token | Shared read-only comparison |
| GET `/api/shared/{token}/files/{name}` | token | Shared report or PDF artifact |
| POST `/api/jobs/{id}/rerun` | owner | Options body → 202 new Job from the same files |
| DELETE `/api/jobs/{id}` | owner | 204 |
| GET `/api/jobs/{id}/files/{name}?download=` | link | file |
| POST `/api/jobs/{id}/snip` | owner | `{side, page, bbox[4], all_pages=true}` → SnipResult; 409 if unfinished |
| POST `/api/jobs/{id}/approval` | owner | `{status: approved|changes_requested|none, note ≤500}` → Job |
| POST `/api/batch` | user | `candidates[]`, reference source, options, mode → 202 Batch |
| GET `/api/batch/{id}` | owner | `{batch_id, jobs[]}` |
| POST `/api/demo` | user | 202 Job from the built-in samples |
| GET `/api/history?limit=200` | user | newest first, limit 1–1000 |
| GET, POST `/api/references` | user | list / multipart `file`, `name?` → 201 |
| GET `/api/references/{id}/file` | owner | PDF |
| DELETE `/api/references/{id}` | owner | 204 |
| GET `/api/stats` | user | Stats |

**PDF sources (multipart).** Reference: `reference` file, or `reference_url` (Drive), or `reference_id` (library). Candidate: `candidate` file or `candidate_url`.

**Upload validation, in order:** size limit (413), `%PDF-` header (400), full inspection; corrupted or locked → 422, too many pages → 413. A custom page selection is validated before the job is queued.

**Batch modes.** `one_to_many`: one reference against each candidate. `chain`: v1→v2, v2→v3 (at least two files, oldest first).

**Allowed file names (whitelist, blocks path traversal):** `reference.pdf, candidate.pdf, reference_view.pdf, candidate_view.pdf, highlighted.pdf, report.pdf, report.xlsx, summary.html, result.json, diff_<n>.png`. Downloads get friendly names (`Redline_<candidate>.pdf`, `Report_…`, `Summary_…`, `Result_…`). Serve `summary.html` with CSP `default-src 'none'; style-src 'unsafe-inline'; img-src data:`.

**Google Drive.** Accept only `https` links on drive.google.com, docs.google.com or drive.usercontent.google.com. Export Docs, Slides and Sheets as PDF. Stream with a 45s timeout and enforce the size limit. Reject HTML responses and explain that sharing must be "Anyone with the link".

## 8. Schemas

```python
Severity = "critical" | "major" | "minor"
Category = text_missing, text_extra, text_changed, font, font_size, color, alignment, spacing, margin,
           position, page_structure, visual, link, placeholder, data_format, spelling, table, image,
           accessibility, security, outline, form_field, rule, header, footer, signature, watermark

CompareOptions:
  pos_tol=2.0, size_tol=0.5, margin_tol=3.0, color_tol=24.0          # all >= 0
  dpi=100 (50..200), diff_threshold=40 (5..255), ignore_case=False, ocr=False
  visual, tables, highlight, links, placeholders, formats, spelling, table_cells, images, accessibility,
  security, outline_forms, auto_ocr, header_footer, signatures, watermarks = True
  page_mode="all" | "start" | "end" | "custom" | "auto"
  ref_pages="", test_pages=""  (max 200 chars)
  must_contain=[], must_not_contain=[]

Issue: id ("I0001"), page (1-based, 0 = whole document), category, severity, message,
       bbox_ref?, bbox_test? ([x0,y0,x1,y1] PDF points, top-left origin), expected?, actual?
PageSummary: page, in_reference, in_candidate, text_similarity, ssim?, diff_pct?, issue_count, score,
             by_category, ref_size?, test_size?, diff_image?
Summary: overall_score, text_score, format_score, layout_score, visual_score?, verdict (PASS|REVIEW|FAIL),
         total_issues, by_severity, by_category, pages_reference, pages_candidate,
         words_added, words_removed, words_modified, typography_changes
Check: key, label, status (pass|warn|fail), detail
PagePlan: mode, identity, pairs[{page, ref_page, test_page, similarity?}], unmatched_ref, unmatched_test,
          reordered, note
CompareResult: reference_name, candidate_name, summary, pages, issues, insights[], font_usage, size_usage,
               color_usage (rows {name, reference, candidate}), checks, ocr_pages, page_plan, preflight,
               notes, files
Job: id, status, reference_name, candidate_name, error, created_at, finished_at, options, owner, approval, result
RecentJob: id, status, reference_name, candidate_name, created_at, score, verdict, issues, owner, approval
Stats: total, completed, failed, avg_score, pass_rate, total_issues, verdicts, severities, categories,
       dimensions{text,format,layout,visual}, trend (last 20), recent (12), daily (14 days:
       date, comparisons, differences), storage{bytes, documents, reports} or null
```

## 9. Job processing

1. Store both PDFs, create a `queued` job, audit, then run in the background (Celery task `run_job` if enabled).
2. `process_job`: set `running`, download inputs to a temp folder, run the pipeline, upload every output file, save the result, set `done`.
3. `ValueError` messages are shown to the user as `error`. Other exceptions are saved as `Type: message` and logged. Always set `finished_at`.
4. Celery: time limit 900s, `acks_late`, prefetch 1.

## 10. Comparison engine

### 10.1 Pipeline
Inspect both → plan page pairs → build aligned view PDFs → extract → compare → regions and integrity checks → visual diff → score → page checklist → write outputs. A single optional check or export that fails must not fail the whole comparison.

### 10.2 Pre-flight inspection (`inspect_pdf`)
- Check for empty file, `%PDF` header and `%%EOF` marker. Detect password lock, repaired index, zero pages, page limit, unreadable pages (render a tiny thumbnail of each).
- Page kind: `digital`, `scanned` (image covers ≥60% and under 25 characters), `scanned_text` (over 60% invisible OCR text), `blank`. Document kind may be `mixed`.
- Resolution from median effective DPI: high ≥250, medium ≥150, low ≥100, else very_low.
- `match_quality`: perfect, good, fair or poor, with a plain-English `match_note`.
- Risk: JavaScript, Launch action, attachments. Page size label (A3, A4, A5, Letter, Legal, Tabloid, or points).
- Report: name, size_bytes, pages, status (`ok|warning|corrupted|blocked`), problems, warnings, bad_pages, encrypted, repaired, kind, scanned_pages, searchable_scan, effective_dpi, resolution, page_width, page_height, size_label, uniform_size, risk, ocr_available.
- `compare_pair`: page counts, sizes, blockers, `can_compare`, and when counts differ the options start, end, auto, custom.
- If scans are found, `auto_ocr` is on and Tesseract exists, enable OCR and add a note; if it is missing, add a warning note.

### 10.3 Page planning
- `all`: page n with page n. `start` / `end`: first / last N pages.
- `custom`: parse `"1-3, 5, 7-last"` (separators `, ;` or space; `last`/`end`; descending ranges allowed; readable errors; equal counts on both sides).
- `auto`: similarity = Jaccard of word sets for text pages, normalised 32×32 thumbnail correlation for image pages; optimal one-to-one assignment (`scipy.optimize.linear_sum_assignment`, greedy fallback) with a small penalty for distance between positions; keep pairs ≥0.25. Report unmatched and reordered pages as `page_structure` issues.
- For non-identity plans write `reference_view.pdf` and `candidate_view.pdf` containing the paired pages.

### 10.4 Extraction
Per page: size, rotation, text lines (text, bbox, dominant font without subset prefix, size, hex colour, bold, italic) in reading order, images (bbox, pixel size, digest), vector drawing count, table grids with cell text. Per document: characters per font, size and colour; font embedding; metadata.

### 10.5 Text, format and layout comparison

| Difference | Severity |
|---|---|
| Page count differs | critical |
| Page missing / extra in candidate | critical / major |
| Page size (>1pt), rotation, image count, table count | major |
| Vector graphics count differs by more than max(5, 15%) | minor |
| Reference font absent / no longer embedded | major / minor |
| Line missing | critical if over 20 characters, else major |
| Extra line | major |
| Line changed (difflib pairing, ratio ≥0.55) | major below 0.85, else minor |
| Font family, bold or italic | major |
| Font size beyond tolerance | major if over 2pt, else minor |
| Colour (RGB distance) beyond tolerance | major if over 150, else minor |
| Alignment (left / centre / right inferred from text block) | major |
| Horizontal shift (left-aligned) or first-line vertical shift | major if over 10pt, else minor |
| Line spacing change | major if over 8pt, else minor |
| Margin change | major if over 12pt, else minor |

### 10.6 Headers, footers, signatures, watermarks
- **Bands:** top and bottom 7% of the page. Re-label text issues inside them as `header` / `footer`; digit-only changes (page numbers) are minor. Compare band images (missing major, replaced major, moved, resized or extra minor). Flag a band that is constant in the reference but varies in the candidate.
- **Signatures:** form signature fields (signed or not), signature-shaped images near signing words in the lower page, typed signature lines. Match by kind and distance (<160pt). Missing critical; added or image replaced major; signed → unsigned critical; moved or resized minor.
- **Watermarks:** large (≥24pt) rotated or pale text, keywords such as DRAFT or CONFIDENTIAL, watermark and stamp annotations, large background images behind text, watermark layers. Missing major; added major, or critical for "not final" marks (DRAFT, SAMPLE, COPY, VOID, etc.); angle or size change minor.

### 10.7 Integrity and extra checks

| Check | Rules |
|---|---|
| Links | changed or missing major; extra minor; unsafe or malformed URL minor (allow http, https, mailto, tel) |
| Placeholders | new lines containing `{{x}}`, `${x}`, `<<x>>`, `«x»`, `[[x]]`, `[UPPER FIELD]`, `%FIELD%`, lorem ipsum, XXXX, TODO, TBD, FIXME: critical |
| Data formats | date, amount, percent, email, phone, GSTIN, PAN: format differs from reference (date and amount major, others minor); impossible date critical; malformed email major |
| Spelling | only new lowercase words of 4+ letters: minor, with suggestions |
| Tables | shape or cell text differs: major (skip cells already reported as text changes) |
| Images | replaced (8×8 average hash) or distorted >5% major; resized or below 150 DPI minor |
| Accessibility | lost tags major; missing language, figures without alt text, new WCAG low contrast: minor |
| Security | Launch action critical; new JavaScript, new attachments, lost PDF/A major; encryption change or metadata leaking paths or emails minor |
| Bookmarks and forms | missing major; moved, nesting change or extra minor; form field missing or type change major; required flag change or extra minor |
| Custom rules | `must_contain` not found anywhere in candidate: critical; `must_not_contain` found: critical, located. `/…/` is a regex; plain text matches case-insensitively with flexible spaces |

### 10.8 Visual comparison
Render both pages at `dpi`, resize candidate to match, compute grayscale SSIM and a blurred absolute pixel difference above `diff_threshold`. Merge changed pixels with morphology, extract regions, and save an overlay `diff_<n>.png` (faded candidate, red changes, boxes). Add a `visual` issue only for regions not already ≥35% covered by another issue: major if over 3% of the page, else minor.

### 10.9 Scoring
- **Text:** character-weighted line similarity across pages.
- **Format:** 1 − (matched lines with font, size or colour differences / matched lines).
- **Layout:** same for position, alignment and spacing, minus 0.1 per page-structure issue (max 0.3), not below 0.
- With no matched lines, format and layout are 0 if the reference has text, else 1.
- **Visual:** sum of SSIM / larger page count; omitted when visual is off.
- **Overall:** weights text .35, format .25, layout .15, visual .25, renormalised over the parts present.
- **Verdict:** FAIL if any critical issue or overall < 0.80; else REVIEW if any major issue or overall < 0.95; else PASS.
- **Page score:** mean of the page's text, format, layout and SSIM; 0 if the page exists on one side only.
- Also compute word counts (added, removed, modified), top-8 font, size and colour usage, and plain-English insights (verdict, page mismatch, most frequent issue, common substitutions, placeholders, links, weakest page).

### 10.10 Checklist
Keys: integrity, scan, pages, page_size, fonts, embedding, metadata, links, placeholders, header, footer, signatures, watermarks, formats, spelling, tables, images, accessibility, security, outline, rules, ocr (only for enabled options). Generally: no issues = pass, only minor = warn, otherwise fail. Page count, page size, fonts and placeholders fail outright; embedding, metadata and spelling only warn.

## 11. Outputs

| File | Content |
|---|---|
| `highlighted.pdf` (option) | candidate with annotations by severity (red, orange, yellow); missing content as a dashed blue box; popup shows message, expected, actual |
| `report.pdf` | A4: KPI strip, key findings, severity pie, category / page / font bar charts, up to 150 issues, up to 8 visual diffs |
| `report.xlsx` | sheets Summary, Issues (filterable, frozen header), Pages, Checks |
| `summary.html` | self-contained, inline CSS, all text escaped, up to 400 issues |
| `result.json` | the full CompareResult |
| `diff_<n>.png` | visual overlays |

## 12. Tools

**Snip:** crop a rectangle (at least 8×8pt) from one side. Find it on the other side with multi-scale template matching (search 100 DPI, same page first, max 80 pages; refine at 200 DPI); fall back to closest-text search when the image score is below 0.8. Return found, method (`image|text`), score, source and target side, page and bbox, both texts, text_similarity, ssim, diff_pct, words_removed, words_added, base64 PNGs (source, target, diff) and verdict: identical (SSIM ≥0.97 and text ≥0.98 or no text), similar (SSIM ≥0.80 or text ≥0.85), different, not_found.

**Scan to PDF:** decode photos, cap the long side at 3000px, optionally detect the page's four corners and fix perspective, apply colour / grey / adaptive black-and-white, place each on an A4 page matching its orientation.

**Demo:** generate two 2-page offer letters in code. The customised one must plant at least 8 differences: bigger red title, changed date format, changed greeting, removed line, font change, a spelling mistake, added note, `[EMPLOYEE ID]` placeholder, shifted table, shifted page, changed leave days, changed hyperlink.

**Storage interface:** `put_file, put_bytes, download, get_bytes, delete, usage, response`, keyed by `{job_id}/{name}`; saved references under `library/`. S3 downloads redirect to a 10-minute presigned URL.

## 13. Tests, deployment and quality

**pytest must cover:** full upload-to-report flow; non-PDF, corrupted, locked and oversized uploads; path traversal; sign-up, login and 401s; user isolation, share link and audit; library, batch, chain, rerun; precheck and all page modes; Drive URL rejection; snip, approval, scan-to-pdf; header, footer, signature and watermark detection; every output file; word statistics.

**Deployment:** Dockerfile from `python:3.12-slim` with libglib2.0-0, curl and Tesseract (English), health check, Uvicorn on port 8000. Docker Compose: PostgreSQL 16, Redis 7, MinIO plus a bucket-init step, api, Celery worker (concurrency 2), web on port 8080. GitHub Actions: backend tests, frontend build, Docker builds.

**Local run:** `pip install -r requirements.txt`, then `uvicorn app.main:app --reload`.

**Code quality:** type hints, small focused modules, readable user-facing error messages, no stack traces in responses.

### Hardening (improvements over the current app)
- Deleting a job must also delete its stored files, and file downloads must return 404 for deleted jobs.
- Mark the session cookie `Secure` when served over HTTPS.
- Refuse to start without a secret key if one cannot be created; never fall back to a hard-coded value.
- Run Drive downloads and heavy PDF inspection off the async event loop.
- Re-check the host after every Drive redirect.
