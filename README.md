# GE5Web

Multi-language WordNet-backed dictionary web application (**English ↔ Tigrinya**, **Deutsch ↔ Tigrinya**, **Tigrinya ↔ English / Deutsch**) built with FastAPI + Jinja2 SSR on Cloud Run (`api/`), Firebase Hosting static pages (`ui/`), and a thinned 2-table SQLite bundle (`dictionary.db`).

## Architecture & Deployment Model

- **GitHub (Code & CI/CD only):** `api/data/*.db` is git-ignored. Pushing to `main` runs `.github/workflows/deploy.yml`, which builds a slim DB-free Docker image from `api/`, pushes it to Artifact Registry, deploys `geez-customer-api` to Cloud Run, and deploys `ui/` to Firebase Hosting (`geezexperience`).
- **Localhost → GCS (`gs://geezexperience/web_db/dictionary.db`):** The compiled SQLite bundle (~92 MB) is built locally and pushed independently to GCS using `scripts/publish_db.ps1`.
- **Cloud Run Startup Fetch:** On cold start, if `/tmp/dictionary.db` is absent and `GCS_DB_URI` is set, `api/app/gcs_db.py` streams the bundle from GCS using the instance's GCP metadata token into RAM-backed `/tmp/dictionary.db` (~1–2s intra-region) so all SQLite reads run at memory speed.

## Structure

- `scripts/build_sqlite_bundle.py` — ETL compiling `D:\projects\ge5\src\app\data\eng_ti_wordnet.db` into `api/data/dictionary.db`.
- `scripts/publish_db.ps1` — Builds (optional), uploads `api/data/dictionary.db` to `gs://geezexperience/web_db/dictionary.db`, and rolls Cloud Run with a fresh `DB_VERSION`.
- `scripts/build_static_frontend.py` — Deterministic generator emitting `ui/public/about.html`, `ui/public/privacy.html`, and `ui/public/styles.css` from the shared header/footer templates in `api/app/templates/`.
- `api/` — FastAPI SSR & JSON API service (`Dockerfile`, `deploy.sh`, `app/main.py`, `app/cache.py`, `app/gcs_db.py`, `app/sqlite_store.py`, `app/security.py`, `app/transliterate.py`).
- `ui/` — Firebase Hosting static edge pages (`public/about.html`, `public/privacy.html`, `public/ads.txt`, `public/robots.txt`, `public/styles.css`) + `firebase.json` (`geezexperience`) rewriting `**` to Cloud Run `geez-customer-api`.

## Local Development

```powershell
# 1. Build local SQLite dictionary bundle (git-ignored)
python scripts/build_sqlite_bundle.py

# 2. Build Tailwind CSS and static frontend pages
npx --yes tailwindcss@3 -i api/app/static/input.css -o api/app/static/styles.css --minify
python scripts/build_static_frontend.py

# 3. Run API tests
api\.venv\Scripts\pytest.exe -v api\tests\test_api.py

# 4. Run SSR server locally (reads api/data/dictionary.db directly)
cd api
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8080 --no-access-log
```

## Publishing DB Updates from Localhost

Ensure the Cloud Run runtime service account has `roles/storage.objectViewer` on `gs://geezexperience`:

```powershell
# Build + upload to gs://geezexperience/web_db/dictionary.db + roll Cloud Run
.\scripts\publish_db.ps1

# Or upload an already-built api/data/dictionary.db without rebuilding
.\scripts\publish_db.ps1 -SkipBuild
```

## GitHub Actions Secrets Required

- `GCP_WORKLOAD_IDENTITY_PROVIDER` — Workload Identity Provider resource name for GitHub OIDC
- `GCP_SERVICE_ACCOUNT` — GCP Service Account email with Cloud Run + Artifact Registry deploy permissions
- `FIREBASE_SERVICE_ACCOUNT` — Firebase Hosting deploy service account JSON
