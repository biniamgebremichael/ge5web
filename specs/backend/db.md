# Database Spec (`backend/db.md`)

Defines the thinned, read-only SQLite bundle (`backend/data/dictionary.db`) used in production by Cloud Run, plus the offline ETL script that compiles it from `d:\projects\ge5\src\app\data\eng_ti_wordnet.db`.

---

## 1. Design Goals
1. **Minimal Cloud Run footprint without losing speed (2-Table Split):** Separate word-to-sense links (`entries.senses_z`) from shared synset payloads (`senses.content_z`). Because each synset is shared across ~`7.17` words (`EN + DE + TI`), deduplicating `senses` shrinks the core bundle from **`258.82 MB` (1-table) down to `49.10 MB` (`5.3×` smaller)** while keeping lookup+decompression at **`~0.72 ms`** in 2 primary-key reads (`entries` + `senses WHERE sense_id IN (...)`).
2. **Higher cross-language cache reuse:** Popular synsets cached in memory by `sense_id` are shared across English, German, and Tigrinya lookups.
3. **Extensible to future languages:** Keyed by `lang` ISO code (`en`, `de`, `ti`, and easily `nl`, `fr`, `am`, etc. later) rather than EN-only / DE-only column names.

---

## 2. Production SQLite Schema (Target)

```sql
PRAGMA journal_mode = DELETE;

-- Supported languages / dictionary metadata
CREATE TABLE languages (
    lang_code TEXT PRIMARY KEY,       -- 'en', 'de', 'ti'
    name      TEXT NOT NULL,          -- 'English', 'Deutsch', 'ትግርኛ'
    is_geez   INTEGER NOT NULL DEFAULT 0
);

-- Table 1: Word -> ordered sense references & direct translations for that word
CREATE TABLE entries (
    lang       TEXT NOT NULL,         -- 'en', 'de', 'ti'
    word_lower TEXT NOT NULL,         -- normalized lowercase key (trimmed)
    word       TEXT NOT NULL,         -- canonical display word
    senses_z   BLOB NOT NULL,         -- zlib-compressed UTF-8 JSON: {"also": [...], "s": [[sense_id, [tr...]], ...]}
    PRIMARY KEY (lang, word_lower)
) WITHOUT ROWID;

-- Table 2: Shared WordNet synsets (stored ONCE per synset_id, shared across all languages)
CREATE TABLE senses (
    sense_id   INTEGER PRIMARY KEY,   -- WordNet synset_id (e.g. 107560516)
    content_z  BLOB NOT NULL          -- zlib-compressed UTF-8 JSON: {pos, def, def_ti, def_de, syn, ant, ex}
);

-- Lightweight redirect index for TI inflections & spelling variants
-- Used strictly to resolve queries to their root/canonical word instead of 404/not-found
CREATE TABLE redirects (
    lang        TEXT NOT NULL,        -- 'ti'
    form_lower  TEXT NOT NULL,        -- e.g. 'ፍቝድ', 'እነፍርዮም'
    target_word TEXT NOT NULL,        -- canonical word in entries, e.g. 'ፍቑድ', 'ኣፍረየ'
    kind        TEXT NOT NULL,        -- 'variant' | 'inflection'
    prio        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lang, form_lower, target_word)
) WITHOUT ROWID;

-- Cross-language prefix autocomplete index
CREATE TABLE suggest (
    word_lower  TEXT NOT NULL,
    word        TEXT NOT NULL,
    lang        TEXT NOT NULL,        -- 'en', 'de', 'ti'
    target_word TEXT,                 -- non-null when kind in ('variant','inflection')
    kind        TEXT NOT NULL,        -- 'entry' | 'variant' | 'inflection'
    score       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (word_lower, lang, kind, word)
) WITHOUT ROWID;

CREATE INDEX idx_suggest_prefix ON suggest(word_lower, score DESC);
```

*(Open cleanly with `sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)` just like `customer_end`'s `SqliteDictionaryStore`.)*

---

## 3. Pre-Compiled JSON Shapes

### `entries.senses_z` (Word-Specific Links & Display Order)
Stores only the word's cross-language hint and ordered `(sense_id, translations)` pairs (`most common` order pre-sorted):

```json
{
  "a": "e:love_us_1.mp3",
  "also": ["de"],
  "s": [
    [107560516, [{"t": "ፍቕሪ", "l": "ti", "r": 1}, {"t": "ምፍታው", "l": "ti", "r": 2}]],
    [201779110, [{"t": "ፈተወ", "l": "ti", "r": 1}, {"t": "ኣፍቀረ", "l": "ti", "r": 2}]]
  ]
}
```
*(Optional `"a"` holds compact audio URL token when present, expanded for the header audio button; `"s"` stores all sense IDs in display order so paginated lookups `limit=6` only fetch/decompress the first `limit` rows from `senses`.)*

### `senses.content_z` (Shared Synset Payload — Stored Once)
Keeping JSON keys concise minimizes compressed DB size and memory footprint:

```json
{
  "pos": "n",
  "def": "a strong positive emotion of regard and affection",
  "def_ti": "ሓያል ኣወንታዊ ስምዒት ኣኽብሮትን ፍቕርን",
  "def_de": null,
  "syn": {
    "en": ["love", "passion", "affection"],
    "de": ["Liebe", "Zuneigung"],
    "ti": ["ፍቕሪ", "ሓልዮት", "ርሕራሐ"]
  },
  "ant": {
    "en": ["hatred"],
    "de": ["Hass"],
    "ti": ["ጽልኢ"]
  },
    "ex": [
      {"l": "en", "s": "their love for their country", "ti": "ፍቕሮም ንሃገሮም", "f": null},
      {"l": "en", "s": "she had a deep love for music", "ti": "ንሙዚቃ ዓሚቝ ፍቕሪ ነይርዋ", "f": "der"},
      {"l": "de", "s": "ihre Liebe zur Musik", "ti": "ንሙዚቃ ዘለዋ ፍቕሪ", "f": null}
    ]
}
```
*(At render time, filter `syn`, `ant`, and `ex` strictly by the active direction `<lang1>/<lang2>`: no German for `en/ti` or `ti/en`, and no English `syn`/`ant`/`ex` for `de/ti` or `ti/de` except `def` in the definition block. Exclude the queried word and direct `tr` words from `syn` at render time so `senses.content_z` remains 100% shared.)*

### Field Rules (Finalized)
1. **Examples deduplication & 4-sentence cap per synset per language (`en` / `de`):**
   - Deduplicate `synset_examples` (`l="en"`) by unique `ti_sentence` (and unique `s`), capping at **4 `en` sentences per synset**.
   - Deduplicate `de_examples` (`l="de"`) by unique `ti_sentence` (and unique `s`), capping at **4 `de` sentences per synset** (preferring clean `match_flag IS NULL`, then `der`, then `dif`).
   - Keep `f` (`"der"` | `"dif"` | `null`) as a subtle badge, dropping verbose internal `flag_reason`, `example_id`, and `example_source`.
2. **Synonyms & antonyms for all languages:**
   - Keep `syn` (`en`, `de`, `ti`) and `ant` (`en`, `de`, `ti`) per sense (deduplicated, rejecting mixed Ge'ez+ASCII token glitches via `is_clean_ti_word`), filtered at render time to `{lang1, lang2}`.
3. **Spelling variants & inflections as redirects only:**
   - Do **not** embed 25-row inflection tables inside `entries` or `senses`. Store `ti_inflections` (`62,246` forms) and `ti_spelling_variants` (`1,682` aliases) in `redirects` (+ `suggest`) so looking up `ፍቝድ` or `እነፍርዮም` seamlessly resolves to the root/canonical entry (`ፍቑድ`, `ኣፍረየ`) instead of saying `"word not found"`.
4. **Reverse Tigrinya entries (`lang = 'ti'`):**
   - Each `ti` entry groups `sense_id`s ordered by most common and lists matched `en` and `de` words in `tr` (tagged `"l": "en"` or `"l": "de"`), sharing the exact same `senses` table rows. At render time, `/ti/en/<word>` keeps only senses with `en` translations, and `/ti/de/<word>` keeps only senses with `de` translations.
5. **Cross-language hint (`"also"`):**
   - Pre-computed array (e.g. `["de"]` on English `hand`, `["en"]` on German `hand`) so SSR renders `"Also in Deutsch →"` in O(1) without extra SQL queries.

---

## 4. Internal / Builder Fields & Rows Dropped by ETL
- **Dropped tables:** `batch_jobs`, `de_batch_jobs`, `legacy_raw_mappings`, `de_legacy_raw_mappings`, `en_words_fts`, `de_words_fts`.
- **Dropped columns:** `enrichment_status`, `enrichment_error`, `enriched_at`, `g3_word_id`, `legacy_dict_id`, `sense_key`, `lex_filenum`, `user_rank_id`, `quarantine_reason`, `example_source`, `matched_ti_word`, `flag_reason`, `ti_inflections.features_json` / `explanation`.
- **Dropped rows:**
  - Unenriched WordNet `en_words` (`~97K` rows with zero translations) and unenriched OdeNet `de_words` (`~98K` rows).
  - All `quarantined` legacy mappings.
  - Duplicate variant spellings in `ti_words` (already merged; kept in `redirects` only).

---

## 5. Finalized ETL Scope Decisions
- [x] **English non-WordNet legacy words (`2,684` rows in `en_words WHERE in_wordnet = 0`):** **Skip** (WordNet-only EN entries).
- [x] **Tigrinya unmapped words (`12,586` `ti_words` with zero `EN`/`DE` sense links):** **Skip** (reverse `TI` search only indexes words with real meanings).
- [x] **DE non-OdeNet words (`9,533` enriched/prelinked German words):** **Keep** (they map to WordNet synsets & Tigrinya translations via `de_sense_translations`).
- [x] **`respell`, `image`, and `audio`:** **Skip `respell` and `image`** (compute Ge'ez transliteration dynamically in Python if ever needed); **keep `"a"` audio URL** on `entries.senses_z` for the word header player.
- [x] **Meaning sort order:** **Pre-sorted `"most common"` order** (`tag_cnt DESC, min_rank_id ASC, sense_number ASC`); no runtime `Sort by` dropdown.
