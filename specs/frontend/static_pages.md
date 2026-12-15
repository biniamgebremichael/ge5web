# Frontend Static Pages Spec (`frontend/static_pages.md`)

Covers the static HTML/text assets hosted at the CDN edge on **Firebase Hosting** (`frontend/public/`) to serve informational & compliance pages with **zero Cloud Run invocation cost**.

---

## 1. Pages & Assets Served Statically

| URL | Source File | Purpose | Cache Header |
|---|---|---|---|
| `/about` | `public/about.html` | Explains the English / German ↔ Tigrinya WordNet dictionary, sources (WordNet 3.1, OdeNet, Tigrinya morphology/dictionary), and usage tips | `public, max-age=3600` |
| `/privacy` | `public/privacy.html` | Privacy policy, AdSense cookie disclosure, reCAPTCHA v3 disclosure, rate-limit/session cookie (`geez_sid`) explanation | `public, max-age=3600` |
| `/ads.txt` | `public/ads.txt` | Google AdSense publisher verification | `public, max-age=3600` |
| `/robots.txt` | `public/robots.txt` | Crawler rules (allows `Mediapartners-Google`, `Googlebot`, `Bingbot`; disallows scrapers/AI bots matching `customer_end`) | `public, max-age=3600` |

---

## 2. Firebase Hosting Routing (`firebase.json`)
- Enable `"cleanUrls": true` and `"trailingSlash": false` so `/about` serves `public/about.html` and `/privacy` serves `public/privacy.html` directly at Firebase CDN edge.
- Static files in `public/` take precedence over `rewrites`; all other routes (`/` lookup, `/<lang1>/<lang2>/<word>`, `/contact`, `/api/suggest`, `/api/v1/...`, `/health`) rewrite (`"**"`) to the Cloud Run FastAPI service.
- **Note:** Because `frontend/` only serves `about`, `privacy`, `ads.txt`, and `robots.txt`, **do not** place a static `public/index.html` in `frontend/public/`, otherwise Firebase Hosting would intercept `/` instead of rewriting `/` to Cloud Run SSR!

---

## 3. Page Content & AdSense Readiness
- Both `about.html` and `privacy.html` include:
  - Shared `<header>` from [`header.md`](header.md) / [`../backend/header.md`](../backend/header.md) (including `Search` + direction dropdown + `About`, `Privacy`, `Contact`)
  - Shared `<footer>` (copyright, links to `/`, `/about`, `/privacy`, `/contact`)
  - `<meta name="description">`, `<link rel="canonical">`, mobile viewport tag
  - Clean readable prose (AdSense compliance requires substantive `About` and `Privacy` pages without ad clutter on policy pages or thin-content warnings).

---

## 4. Verification Checklist
- [ ] Static build script produces `about.html` and `privacy.html` cleanly with shared header & footer.
- [ ] `public/index.html` does **not** exist (confirming `/` rewrites to Cloud Run SSR).
- [ ] HTML validation + Playwright/Pytest smoke test verifies header parity, `<title>`, canonical link, and `cleanUrls` routes `/about` and `/privacy`.
