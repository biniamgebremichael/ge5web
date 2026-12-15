# HTML & Responsive Tailwind UI Spec (`backend/ui.md`)

Defines the Server-Side Rendered (SSR) HTML layout, responsive breakpoints, Tailwind CSS palette, sense card anatomy, and 6-sense SSR pagination for `ge5web`.

---

## 1. Styling & Color Theme (Tailwind CSS)
- **CSS delivery:** Compiled Tailwind CSS (`styles.css` built at build/CI time and shared across backend SSR and frontend static `about.html` / `privacy.html` so there is zero external Tailwind CDN latency or layout shift).
- **Overall palette — Light & clean:**
  - Page background: `bg-slate-50` (`#f8fafc`), main content text `text-slate-900`, secondary text `text-slate-600`.
  - Shared `<header>` ([`header.md`](header.md)): Light surface (`bg-white border-b border-slate-200`), matching static `about` and `privacy` pages.
- **Search panel exception — Darker contrast band:**
  - Positioned **immediately below `<header>`**, spanning **full viewport width** (`w-full bg-slate-900 text-white py-4 sm:py-5 border-b border-slate-800`).
  - Inner container (`max-w-4xl mx-auto px-4`) keeps controls aligned with the main dictionary column below.

---

## 2. Page Vertical Layout (`GET /` and `GET /<lang1>/<lang2>/<word>`)

```text
+-------------------------------------------------------------------+
| Shared <header>  (Brand on left | Search / About / Privacy right) |  [Light]
+-------------------------------------------------------------------+
| Full-width Search Bar:  [ Auto v ] [ Enter word...      ] [Search]|  [Dark]
+-------------------------------------------------------------------+
| [Optional Redirect Banner / "Also in German →" Banner]            |  [Light]
|                                                                   |
| Word Title + (Audio ▶)                    English → ትግርኛ          |  (Direction hidden on mobile)
|-------------------------------------------------------------------|
| Sense Card #1 (bg-slate-100)                      [noun] #1       |
|   Source def (H3)                                                 |
|   Destination def (sub-header)                                    |
|   Translations: [ፍቕሪ] [ምፍታው]                                      |
|   [+] Synonyms: passion · affection · Liebe · ሓልዮት               |
|   Examples (<= 4):                                                |
|     - their love for their country / ፍቕሮም ንሃገሮም                  |
|   [-] Antonyms: hatred · Hass · ጽልኢ                               |
|-------------------------------------------------------------------|
| Sense Card #2 (bg-slate-50 / even lighter gray)   [verb] #2       |
|   ...                                                             |
|-------------------------------------------------------------------|
| ... up to 6 senses initially ...                                  |
|                                                                   |
| [ Show 6 more (6 of 12 shown) ] -> SSR refresh to /en/ti/love?limit=12#sense-6|
+-------------------------------------------------------------------+
| Shared <footer>                                                   |
+-------------------------------------------------------------------+
```

---

## 3. Full-Width Search Bar (Below Header)
Inside the dark search band (`w-full bg-slate-900`):
- **Single responsive flex/grid row (`flex flex-col sm:flex-row gap-2`):**
  1. **Language direction `<select name="dir">`:** Defaults to `auto` (`Auto`), with explicit choices `en/ti` (`EN → TI`), `de/ti` (`DE → TI`), `ti/en` (`TI → EN`), `ti/de` (`TI → DE`). Light input surface (`bg-white text-slate-900 rounded-md px-3 py-2.5 sm:w-40`) for crisp legibility against the dark panel, synced with the direction dropdown next to `Search` in `<header>`.
  2. **Word `<input name="q">` (`flex-1`):** Full remaining width (`bg-white text-slate-900 rounded-md px-3 py-2.5`), wired to `/api/suggest` dropdown positioned cleanly underneath (`z-30 bg-white text-slate-900 shadow-lg border border-slate-200`).
  3. **Search `<button type="submit">`:** High-contrast primary button (e.g. `bg-blue-600 hover:bg-blue-500 text-white font-medium rounded-md px-5 py-2.5`).

---

## 4. Word Header Row (Results Page)
Rendered at the top of the lookup results container (`max-w-4xl mx-auto px-4 mt-6`):
- **Flex row (`flex items-center justify-between gap-4 pb-3 border-b border-slate-200`):**
  - **Left side (`flex items-center gap-3 flex-wrap`):**
    - Word title (`<h1 class="text-2xl sm:text-3xl font-bold text-slate-900">`).
    - Audio playback button (`▶` icon + accessible label, shown whenever `audio` URL is available on the entry; plays short MP3/WAV via lightweight inline `<audio>` / 5-line JS handler without page reload).
  - **Right side (`hidden sm:inline-flex items-center ...`):**
    - Language direction label/badge (e.g. `English → ትግርኛ`, `Deutsch → ትግርኛ`, `ትግርኛ → English / Deutsch`).
    - **Hidden on mobile (`hidden sm:inline-flex`)** because the selected/active direction is already visible in the search panel directly above.
- *(Optional small banner right below/above if redirected from `ti_inflections` / `ti_spelling_variants`, or if `"Also in German / English →"` exists.)*

---

## 5. Sense Card Layout (`id="sense-{index}"`, 1-based)
Each sense renders as a distinct full-width card inside the results column:

- **Alternating light-gray backgrounds to separate senses cleanly:**
  - Odd senses (`#1, #3, #5, ...`): `bg-slate-100 border border-slate-200` (light gray)
  - Even senses (`#2, #4, #6, ...`): `bg-slate-50 border border-slate-200/80` (even lighter gray)
- **Card Top / Header (`flex items-start justify-between gap-3`):**
  - **Left (`flex-1`):**
    - **Primary Header:** Definition in the **source language** (`def` for `en/ti`, `def_de` for `de/ti`, `def_ti` for `ti/en` and `ti/de`).
    - **Sub-header:** Definition in the **destination language** (`def_ti` for `en/ti` and `de/ti`; `def` for `ti/en`; `def_de` + English `def` gloss bridge for `ti/de/` only — **no German** on `en/ti` or `ti/en`).
  - **Top Right:** **POS badge** (`noun`, `verb`, `adj`, `adv`, e.g. `px-2.5 py-0.5 text-xs font-semibold uppercase rounded-full bg-slate-200 text-slate-700`) alongside `#N` sense anchor (`id="sense-1"`, `id="sense-2"`, ...).
- **Direct Translations Row (right below card header):**
  - Prominent clickable target-language words (`tr` for `lang2`) as clean chips/pills (e.g. `bg-white border border-slate-300 hover:border-blue-500 rounded-full px-3 py-1 text-sm font-medium`), linking to `/<lang2>/<lang1>/<tr_word>`.
- **Inside Card Body (strict top-to-bottom order, filtered to `{lang1, lang2}` only):**
  1. **Synonyms (`syn`, rendered only if non-empty for `{lang1, lang2}`):**
     - Left-aligned **green `+` badge** (`inline-flex items-center justify-center w-5 h-5 rounded bg-emerald-100 text-emerald-700 font-bold text-xs shrink-0` containing `+`) followed inline by clickable synonym links for `lang1` and `lang2` with compact muted language labels (`EN` / `DE` / `TI` as applicable).
  2. **Example Sentences (`ex`, up to 4 deduplicated sentences for the active pair):**
     - Clean compact list (`border-l-2 border-slate-300 pl-3 space-y-1.5 text-sm`): source/pair sentence paired with Tigrinya sentence (`ti`), plus a subtle `der` / `dif` indicator pill only when `f` is non-null.
  3. **Antonyms (`ant`, at the bottom, rendered only if non-empty for `{lang1, lang2}`):**
     - Left-aligned **red `-` badge** (`inline-flex items-center justify-center w-5 h-5 rounded bg-rose-100 text-rose-700 font-bold text-xs shrink-0` containing `−`) followed inline by clickable antonym links for `lang1` and `lang2` with compact muted language labels.

---

## 6. Pagination ("6 at a time" via SSR Page Refresh + Anchor Jump)
- **Default page size:** Render at most **`6` senses** initially (`limit = 6`, ordered most common first).
- **Show 6 more button (`total_senses > shown_count`):**
  - Rendered as an `<a href="/{lang1}/{lang2}/{word}?limit={shown_count + 6}#sense-{shown_count}">` styled like a button (`Show 6 more ({shown_count} of {total_senses} shown)`).
  - Clicking triggers a **standard SSR page refresh** (`GET` request with `limit = 12`, `18`, ...) and the fragment `#sense-6` (then `#sense-12`, etc.) jumps the viewport straight to sense `#6` (with `scroll-mt-4` on `.sense-card` for clean top breathing room!).
  - Note: Because `entries` is already fetched once and `limit` is validated server-side (`default=6, step=6, max=100`), the backend only decompresses/fetches `senses` for `[:limit]` (`6` synsets on initial load!).

---

## 7. Finalized UI Decisions
- [x] **Multi-language `syn` / `ant` presentation:** Inline clickable pills scoped to `{lang1, lang2}` with compact muted language labels (`EN` / `DE` / `TI`) when mixed.
- [x] **Pagination URLs:** Uses canonical path `/<lang1>/<lang2>/<word>?limit={shown + 6}#sense-{shown}`.
