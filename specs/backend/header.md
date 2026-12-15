# Shared Header & Navigation Spec (`backend/header.md`)

This is the **single source of truth** for the site header shared across:
- **Backend SSR pages** (`/` home, `/<lang1>/<lang2>/<word>` lookup results, `/challenge`, `/contact`) rendered by FastAPI + Jinja2.
- **Frontend static pages** (`about.html`, `privacy.html`) served directly by Firebase Hosting.

---

## 1. Visual & HTML Structure

```html
<header class="site-header bg-white border-b border-slate-200">
  <div class="header-inner max-w-4xl mx-auto px-4 py-3 flex items-center justify-between gap-3 flex-wrap">
    <a class="brand text-xl font-bold text-slate-900 no-underline" href="/">Tigrinya Dictionary</a>
    <nav class="site-nav flex items-center gap-4 flex-wrap text-sm font-medium" aria-label="Primary navigation">
      <div class="inline-flex items-center gap-1.5">
        <a href="/">Search</a>
        <select aria-label="Dictionary direction" class="border border-slate-300 rounded px-1.5 py-0.5 text-xs bg-slate-50 text-slate-700"
                onchange="if (window.setDirection) { setDirection(this.value); } else { window.location.href = '/?dir=' + encodeURIComponent(this.value); }">
          <option value="auto">Auto</option>
          <option value="en/ti">EN → TI</option>
          <option value="de/ti">DE → TI</option>
          <option value="ti/en">TI → EN</option>
          <option value="ti/de">TI → DE</option>
        </select>
      </div>
      <a href="/about">About</a>
      <a href="/privacy">Privacy</a>
      <a href="/contact">Contact</a>
    </nav>
  </div>
</header>
```

### Design Rules
- **Consistent navigation across static and SSR routes:**
  - `brand` title is **`Tigrinya Dictionary`** linking to `/`.
  - Nav links: `Search` (`/`), **direction selector dropdown next to `Search`** (`Auto`, `EN → TI`, `DE → TI`, `TI → EN`, `TI → DE`), `About` (`/about`), `Privacy` (`/privacy`), and `Contact` (`/contact`).
  - Clean link paths without `.html` extensions in `href` (Firebase Hosting `cleanUrls: true` serves `/about` -> `about.html` and `/privacy` -> `privacy.html`; Cloud Run SSR serves `/` and `/contact`).
- **Direction dropdown sync:** On static pages (`/about`, `/privacy`) or `/contact`, choosing a direction redirects to `/?dir=<pair>`; on `/` and lookup pages, it stays synced with the dark search bar's direction selector.
- **Active state:** Current page link receives `aria-current="page"` and `.active` styling.
- **Responsive layout & Tailwind CSS:** Styled with compiled Tailwind CSS (`styles.css`); single-row flexbox on desktop (`max-w-4xl` centered container) wrapping cleanly on mobile (`>= 320px`) with a light surface (`bg-white border-b border-slate-200`) contrasting with the darker full-width search bar immediately below (see [`ui.md`](ui.md)).
- **Typography & Ge'ez support:** Font stack `"system-ui, -apple-system, 'Segoe UI', Roboto, 'Noto Sans Ethiopic', sans-serif"` so Latin, German umlauts, and Ge'ez glyphs render cleanly everywhere.
- **Zero JS requirement for core navigation:** `<a href>` navigation works with JS disabled; direction dropdown uses progressive enhancement.

---

## 2. Sharing Mechanism Between `backend` and `frontend`

To guarantee `about.html` and `privacy.html` never drift from Cloud Run SSR pages:
1. Maintain a single canonical partial template (e.g., `backend/app/templates/_header.html` + shared `_base.css`) inside the repository.
2. A deterministic static-build step (e.g., `scripts/build_static_frontend.py`) renders `frontend/public/about.html`, `frontend/public/privacy.html` (and 404/etc.) using that exact `_header.html` and `_base.css`.
3. **Unit test enforcement (`pytest`):** An automated test asserts that the rendered `<header class="site-header">...</header>` markup and nav links in `frontend/public/about.html` and `frontend/public/privacy.html` match the SSR output of `/` (ignoring only `aria-current="page"`).

---

## 3. Finalized Header Decisions
- [x] **Brand title:** `Tigrinya Dictionary`
- [x] **Navigation items:** `Search` (`/`) + direction dropdown (`Auto`, `EN → TI`, `DE → TI`, `TI → EN`, `TI → DE`), `About` (`/about`), `Privacy` (`/privacy`), `Contact` (`/contact`).
- [x] **Search direction on `/about` & `/privacy`:** Dropdown next to `Search` lets users choose a language direction directly from any page.
