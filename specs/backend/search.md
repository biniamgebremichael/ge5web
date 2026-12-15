# Search, Routing & SSR Spec (`backend/search.md`)

Defines the user-facing search flow, language auto-detection, cross-language `/api/suggest`, inflection/variant redirects, SSR pages, Cloud Run security/caching, and unit test suite.

---

## 1. First Page (`GET /`) & Form Controls

### Home State (`GET /` with no query)
- Renders SSR HTML containing:
  - Shared `<header>` from [`header.md`](header.md) (with direction selector next to `Search` syncing with the search bar)
  - Full-width dark search band (`method="GET"`, `action="/"`):
    1. **Language direction selector (`name="dir"`):** Defaults to **`auto`** (`Auto (Any language)`), with explicit choices:
       - `auto` — Auto (`EN / DE / TI`)
       - `en/ti` — English → ትግርኛ
       - `de/ti` — Deutsch → ትግርኛ
       - `ti/en` — ትግርኛ → English
       - `ti/de` — ትግርኛ → Deutsch
    2. **Word input box (`name="q"`, `maxlength="80"`, `autocomplete="off"`):** Autofocused on home, wired to debounced `/api/suggest` dropdown.
    3. **Submit button (`Search`).**
  - Clean sample word links (`/en/ti/love`, `/de/ti/liebe`, `/ti/en/ፍቕሪ`, `/ti/de/ፍቕሪ`, `/en/ti/smart`) + optional AdSense slot.
- **Cache & Bot rule:** Bare `GET /` (no `q`) is always allowed **without** captcha or rate limit (`Cache-Control: public, max-age=300`).

---

## 2. Multi-Language Auto-Suggest (`GET /api/suggest`)

### Request
`GET /api/suggest?q=<prefix>&dir=<auto|en/ti|de/ti|ti/en|ti/de>&limit=<1..20>` (default `limit=12`)

### Behavior
- Queries the `suggest` table (`word_lower LIKE prefix%`) with **any language** matched when `dir=auto` (or filtered to `lang1` when explicit `en/ti`, `de/ti`, `ti/en`, `ti/de` is selected).
- Each returned suggestion item includes:
  ```json
  {
    "word": "ፍቝድ",
    "lang": "ti",
    "targetDir": "ti/en",
    "kind": "variant",
    "targetWord": "ፍቑድ",
    "badge": "TI · variant"
  }
  ```
- **Ranking order:**
  1. Exact match (`word_lower == q_lower`) first
  2. `kind = 'entry'` before `'variant'`, `'variant'` before `'inflection'`
  3. Higher `score` (WordNet frequency / link count)
  4. Shorter `LENGTH(word)`
- **UI interaction:** Clicking a suggestion navigates directly to `/<targetDir>/<targetWord || word>` (preserving `ti/de` if `dir=ti/de`, otherwise defaulting `en`→`en/ti`, `de`→`de/ti`, `ti`→`ti/en`).
- **Performance:** Reads only the indexed `suggest` table; response target `< 5 ms`; safe `Cache-Control: public, max-age=300`.

---

## 3. Clean URL Routing & Lookup Resolution

### Supported Routes
- **Canonical lookup URLs:**
  - `GET /en/ti/{word}` (English → Tigrinya)
  - `GET /de/ti/{word}` (German → Tigrinya)
  - `GET /ti/en/{word}` (Tigrinya → English)
  - `GET /ti/de/{word}` (Tigrinya → German)
- **Single-language shortcut routes (redirect `301`/`302` or resolve to canonical pair):**
  - `GET /en/{word}` → `/en/ti/{word}`
  - `GET /de/{word}` → `/de/ti/{word}`
  - `GET /ti/{word}` → `/ti/en/{word}` *(Tigrinya → German requires explicit `/ti/de/{word}`)*
- **Search form submission (`GET /?dir=...&q=...`):**
  - Resolves language & redirects (`302`) to canonical `/<lang1>/<lang2>/<word>` so every lookup lands on a clean, shareable SEO URL.
- **JSON Lookup API:** Also expose `GET /api/v1/lookup?dir=...&term=...&limit=6` alongside `/api/suggest` and `POST /api/v1/session/verify`.

### Step-by-Step Resolution Pipeline
1. **Normalize & validate input:** Trim `q`, reject empty (render home), reject `len(q) > 80` (`400`).
2. **Determine direction when `dir == "auto"`:**
   - **Contains Ge'ez (`\u1200-\u137F`):** Resolve as **`ti/en`**.
   - **Latin script:** Check `entries` in `en` first, then `de`:
     - **English before German tie-breaker:** If found in both `en` and `de` (e.g., `hand`, `arm`, `smart`), resolve to **`/en/ti/{word}`** and show `"Also in Deutsch: {word} →"` linking to `/de/ti/{word}`.
     - If found only in `de`, resolve to `/de/ti/{word}`.
3. **Variant & Inflection Redirects (Never lose to "word not found"):**
   - If `entries` has no exact row for `(lang1, q_lower)`:
     - Check `redirects WHERE lang = ? AND form_lower = ?` (`ti_spelling_variants` first, then `ti_inflections` ordered by `prio`).
     - Also run on-the-fly Tigrinya orthographic normalization (strip `'`, `-` → space, `ቍ→ቁ` etc., `ፀ→ጸ`, `ሠ→ሰ`, `ኀ→ሐ`) as a fallback if not explicitly in `redirects`.
     - If a `target_word` matches an entry in `entries`, render that root/canonical entry (`200 OK`) cleanly with a top redirect notice (*"Showing canonical/root entry **ፍቑድ** for **ፍቝድ**"*), setting `<link rel="canonical">` to `/<lang1>/<lang2>/<target_word>`.
4. **Strict Language-Pair Filtering (Visibility Rules):**
   - **`/en/ti/{word}` & `/ti/en/{word}`:** Show **English + Tigrinya ONLY** (`tr`, `def`, `def_ti`, `syn`, `ant`, `ex` with `l="en"`). **Never show German** (`def_de`, `de` synonyms/antonyms/examples, or German translations).
   - **`/de/ti/{word}`:** Show **German + Tigrinya** (`tr`, `def_de`, `def_ti`, `syn`, `ant`, `ex` with `l="de"`). No English in results.
   - **`/ti/de/{word}`:** Show **Tigrinya + German** (`tr`, `syn`, `ant`, `ex` with `l="de"`), and **include English `def` in the definition block** (alongside `def_ti` / `def_de`) as a semantic bridge.
   - For `/ti/en/{word}` and `/ti/de/{word}`, include only senses that have at least one translation in the chosen target language (`en` or `de`).
5. **True Not Found:**
   - If neither `entries` nor `redirects` matches, render clean `404` HTML with `"Word not found"` + helpful fallback suggestions from `suggest`.

---

## 4. Lookup Results Rendering & Pagination (SSR HTML — see [`ui.md`](ui.md))
- Accepts optional `limit` query parameter (`default=6`, incremented by `6` via `Show 6 more` SSR link to `/<lang1>/<lang2>/<word>?limit=12#sense-6`).
- Pre-sorted `"most common"` order only (no `Sort by` dropdown).
- Only fetches/decompresses `senses` for `senses_z["s"][:limit]`, keeping memory & SQLite reads minimal even on polysemous words.
- Full visual layout (dark search band, word + audio header, hidden mobile direction, alternating light-gray sense cards with green `+` synonyms, up to `4` deduplicated examples, red `-` antonyms, and AdSense placement) is defined in [`ui.md`](ui.md).

---

## 5. Security, Bot Protection & Caching (`customer_end` Parity)
- **Verified Googlebot / `Mediapartners-Google`:** Bypass rate limit & captcha via UA + reverse/forward DNS verification (cached in memory).
- **Known abusive scrapers (`AhrefsBot`, `Amazonbot`, etc. via `ROBOTS_TXT` / UA block):** Return `410 Gone` on lookups.
- **Human sessions:** Allow initial direct lookup(s) (`UNVERIFIED_LIMIT_PER_WINDOW=2` per 10 min per IP) while background reCAPTCHA v3 mints signed IP-bound `HttpOnly` cookie `geez_sid` via `POST /api/v1/session/verify`, raising allowance to `VERIFIED_LIMIT_PER_WINDOW=50` per 10 min per IP.
- **Challenge page (`429`/`403`):** Rendered via SSR (`_render_challenge_page`) when throttled without valid session.
- **Caching & Logging:**
  - Two-layer in-memory LRU cache (`DictionaryCache`): caches decompressed word payloads from `entries` and shared synset payloads from `senses` by `sense_id` (fetching only uncached `sense_id`s from SQLite).
  - Uvicorn started with `--no-access-log`; throttled JSON warning logs only for blocked abusers (`ABUSER_LOG_INTERVAL_SECONDS=600`).

---

## 6. Unit Test Plan (`pytest`)
All components must be covered by fast unit/integration tests using an isolated synthetic fixture SQLite DB (plus optional smoke tests against real `dictionary.db` if present):
1. **Header parity tests:** Verify `<header>` HTML/links in `frontend/public/about.html`, `frontend/public/privacy.html`, and backend SSR `/` match [`header.md`](header.md).
2. **DB store & ETL tests:** Verify 2-table (`entries` + `senses`) decompression & assembly, `sense_id` LRU caching, 4-sentence cap & deduplication per synset, synonyms/antonyms preservation across `EN/DE/TI`, and quarantine/internal-field exclusion.
3. **Search & auto-suggest tests:** Multi-language `/api/suggest` ranking (`entry > variant > inflection`), `dir=auto` Ge'ez vs Latin routing (EN before DE + `also` banner), clean `/<lang1>/<lang2>/<word>` + shortcut `/<lang>/<word>` routing, and strict pair visibility (`en/ti` & `ti/en` hide German; `ti/de` shows EN definition only).
4. **Redirect tests:** Spelling variant (`ፍቝድ → ፍቑድ`), on-the-fly normalized query (`ትርጕም-ኣልቦ → ትርጉም ኣልቦ`), and inflected verb (`እነፍርዮም → ኣፍረየ`) return `200 OK` with canonical link + redirect notice instead of 404.
5. **Security & bot tests:** Googlebot DNS bypass, blocked scraper `410`, unverified rate limit -> challenge page, reCAPTCHA v3 mock -> `geez_sid` cookie -> verified limit, throttled abuser logging.

---

## 7. Finalized Routing & Search Decisions
- [x] **Ambiguous Latin word tie-breaker (`dir=auto`):** English (`en/ti`) first, with `"Also in Deutsch →"` switch link.
- [x] **Clean URL style:** Canonical `/<lang1>/<lang2>/<word>` (`/en/ti/love`, `/de/ti/liebe`, `/ti/en/ፍቕሪ`, `/ti/de/ፍቕሪ`); single-lang shortcuts `/en/<word>` → `/en/ti/<word>`, `/de/<word>` → `/de/ti/<word>`, `/ti/<word>` → `/ti/en/<word>`; `GET /?dir=...&q=...` redirects to `/<lang1>/<lang2>/<word>`.
- [x] **Strict pair visibility:** No German in `/en/ti` or `/ti/en`; English definition shown in `/ti/de/` definition block only; `tr`/`syn`/`ant`/`ex` scoped strictly to `{lang1, lang2}`.
- [x] **Meaning order:** Pre-sorted `"most common"` order only (no runtime `Sort by` dropdown).
- [x] **JSON API routes:** Expose `/api/v1/lookup` alongside `/api/suggest` and `/api/v1/session/verify`.
