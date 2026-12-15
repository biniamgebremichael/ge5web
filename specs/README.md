# GE5Web Specifications (`v0.1` Draft)

Multi-language WordNet-backed dictionary web app (**English ↔ Tigrinya**, **Deutsch ↔ Tigrinya**, **Tigrinya ↔ English / Deutsch**) designed for fast Server-Side Rendered (SSR) HTML on Cloud Run + static edge pages on Firebase Hosting, backed by a thinned single-row-per-word SQLite bundle built from `d:\projects\ge5\src\app\data\eng_ti_wordnet.db`.

## Directory Structure

- [`spec/frontend/static_pages.md`](frontend/static_pages.md) — Static `about.html`, `privacy.html`, `ads.txt`, `robots.txt`, and Firebase Hosting routing.
- [`spec/frontend/header.md`](frontend/header.md) — Frontend header adoption & drift-prevention test against the shared header spec.
- [`spec/backend/header.md`](backend/header.md) — **Canonical shared Header spec** used by both backend SSR templates and frontend static HTML (`about.html`, `privacy.html`).
- [`spec/backend/ui.md`](backend/ui.md) — Responsive Tailwind CSS layout, dark search band vs. light theme, sense card anatomy (`+` green syn / examples / `-` red ant), alternating backgrounds, and 6-sense SSR pagination (`#sense-6` jump).
- [`spec/backend/db.md`](backend/db.md) — Thinned 2-table read-only SQLite bundle (`entries`, `senses`, `suggest`, `redirects`), ETL rules, deduplication/capping, and dropped internal fields.
- [`spec/backend/search.md`](backend/search.md) — First-page search UX (`dir=auto`), clean `/<lang1>/<lang2>/<word>` routing, strict pair filtering, multi-language `/api/suggest`, inflection/variant redirects, security/AdSense, and unit tests.

## Target Stack (Decided)
- **Frontend Static Hosting:** Firebase Hosting (`public/about.html`, `public/privacy.html`, `ads.txt`, `robots.txt`) with `**` rewrite to Cloud Run SSR service.
- **Backend SSR & API:** Python 3.12 + FastAPI + Jinja2 + Pytest (following `customer_end` patterns: verified Googlebot bypass, reCAPTCHA v3 `geez_sid` cookie, IP rate limiting, `--no-access-log`, AdSense slots).
- **Source Dictionary Builder:** `d:\projects\ge5` (`eng_ti_wordnet.db`, `275.53 MB`) remains the offline ETL/enrichment workspace; `ge5web` consumes a thinned compiled SQLite bundle (`dictionary.db`).
