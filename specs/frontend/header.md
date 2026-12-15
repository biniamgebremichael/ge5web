# Frontend Header Spec (`frontend/header.md`)

> **Shared Spec Reference:** The frontend static pages (`about.html`, `privacy.html`) share the exact header markup, CSS, and navigation links defined in [`../backend/header.md`](../backend/header.md).

## Frontend-Specific Requirements
1. **No server runtime assumption:** The compiled HTML emitted into `frontend/public/about.html` and `frontend/public/privacy.html` must inline or reference immutable static CSS (`styles.css`) without any Jinja2 runtime placeholders remaining.
2. **Relative root links only:** All nav links (`/`, `/about`, `/privacy`, `/contact`) and the direction dropdown (`/?dir=...`) must be root-relative so they work identically under local preview, Firebase `*.web.app`, and a custom domain.
3. **Active link state:**
   - `about.html` marks `<a href="/about" aria-current="page" class="active">About</a>`.
   - `privacy.html` marks `<a href="/privacy" aria-current="page" class="active">Privacy</a>`.
4. **Drift test:** Building `frontend/public/` must be idempotent and verified in CI/pytest against [`../backend/header.md`](../backend/header.md).
