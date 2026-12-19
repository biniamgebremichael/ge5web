"""Build the thinned, read-only SQLite bundle (`api/data/dictionary.db`) from `eng_ti_wordnet.db`.

Follows `specs/backend/db.md`:
- 2-table split (`entries` + shared `senses`) with zlib-compressed UTF-8 JSON payloads.
- Drops internal builder/quarantine/FTS tables and unenriched EN/DE/TI entries.
- Deduplicates & caps examples at 4 per synset per language (`en`, `de`), preferring
  clean (`match_flag IS NULL`) over `der` over `dif`.
- Preserves synonyms & antonyms across `en`, `de`, `ti` (filtering mixed Ge'ez+ASCII glitches).
- Exports TI spelling variants and inflections into `redirects` and `suggest`.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

DEFAULT_SOURCE_PATH = Path(r"D:\projects\ge5\src\app\data\eng_ti_wordnet.db")
DEFAULT_OUT_PATH = Path(__file__).resolve().parents[1] / "api" / "data" / "dictionary.db"

_ASCII_RE = re.compile(r"[A-Za-z]")
_GEEZ_RE = re.compile(r"[\u1200-\u137f]")

_EN_USEREMARKABLE_PREFIX = "https://lex-audio.useremarkable.com/mp3/"
_DE_WIKIMEDIA_PREFIX = "https://upload.wikimedia.org/wikipedia/commons/"

AUDIO_PREFIXES: Tuple[Tuple[str, str], ...] = (
    ("https://www.geezexperience.com/sound/", "g:"),
    ("https://www.tigrinyadictionary.com/en_mp3/", "e:"),
    ("https://www.tigrinyatranslate.com/static/audio/", "t:"),
)

_FLAG_RANK = {None: 0, "": 0, "der": 1, "dif": 2}


def is_clean_ti_word(word: Optional[str]) -> bool:
    """Reject empty strings and mixed Ge'ez+ASCII token glitches."""
    if not word:
        return False
    w = word.strip()
    if not w:
        return False
    return not (_ASCII_RE.search(w) and _GEEZ_RE.search(w))


def compress_audio_url(url: Optional[str]) -> Optional[str]:
    """Normalize legacy audio paths/URLs and shorten known prefixes into 2-char tokens."""
    if not url:
        return None
    clean = url.strip()
    if not clean:
        return None
    if clean.startswith(_EN_USEREMARKABLE_PREFIX):
        filename = clean[len(_EN_USEREMARKABLE_PREFIX) :].lstrip("/")
        if filename:
            return f"e:{filename[0].lower()}/{filename}"
        return None
    if clean.startswith(_DE_WIKIMEDIA_PREFIX):
        subpath = clean[len(_DE_WIKIMEDIA_PREFIX) :].lstrip("/")
        if subpath.lower().endswith(".ogg"):
            subpath = subpath[:-4] + ".mp3"
        return f"t:{subpath}"
    for full_prefix, short_prefix in AUDIO_PREFIXES:
        if clean.startswith(full_prefix):
            return short_prefix + clean[len(full_prefix) :]
    if not (clean.startswith("http://") or clean.startswith("https://") or clean.startswith("/")):
        # Legacy relative Tigrinya audio paths such as GE-2/1002.wav -> g:2/1002.mp3
        subpath = clean[3:] if clean.startswith("GE-") else clean
        if subpath.lower().endswith(".wav"):
            subpath = subpath[:-4] + ".mp3"
        return "g:" + subpath
    return clean


def _dedup_clean_list(items: Iterable[Optional[str]], *, check_ti: bool = False, limit: int = 30) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in items:
        if not isinstance(raw, str):
            continue
        w = raw.strip()
        if not w or w in seen:
            continue
        if check_ti and not is_clean_ti_word(w):
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= limit:
            break
    return out


def dedup_and_cap_examples(
    rows: List[Tuple[str, Optional[str], Optional[str]]],
    lang: str,
    cap: int = 4,
) -> List[Dict[str, Any]]:
    """Deduplicate examples by unique ti_sentence and unique source sentence, preferring clean flags."""
    sorted_rows = sorted(
        rows,
        key=lambda r: (
            0 if (r[1] and r[1].strip()) else 1,
            _FLAG_RANK.get(r[2], 3),
            len(r[0] or ""),
        ),
    )
    out: List[Dict[str, Any]] = []
    seen_s: Set[str] = set()
    seen_ti: Set[str] = set()
    for src_sent, ti_sent, flag in sorted_rows:
        s_clean = (src_sent or "").strip()
        ti_clean = (ti_sent or "").strip() or None
        if not s_clean:
            continue
        s_key = s_clean.lower()
        if s_key in seen_s:
            continue
        if ti_clean and ti_clean in seen_ti:
            continue
        seen_s.add(s_key)
        if ti_clean:
            seen_ti.add(ti_clean)
        norm_flag = flag if flag in ("der", "dif") else None
        out.append({"l": lang, "s": s_clean, "ti": ti_clean, "f": norm_flag})
        if len(out) >= cap:
            break
    return out


def _compress_json(payload: Any) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return zlib.compress(raw, level=6)


def _create_target_schema(dst: sqlite3.Connection) -> None:
    dst.executescript(
        """
        PRAGMA journal_mode = DELETE;
        PRAGMA synchronous = OFF;
        PRAGMA temp_store = MEMORY;

        CREATE TABLE languages (
            lang_code TEXT PRIMARY KEY,
            name      TEXT NOT NULL,
            is_geez   INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE entries (
            lang       TEXT NOT NULL,
            word_lower TEXT NOT NULL,
            word       TEXT NOT NULL,
            senses_z   BLOB NOT NULL,
            PRIMARY KEY (lang, word_lower)
        ) WITHOUT ROWID;

        CREATE TABLE senses (
            sense_id   INTEGER PRIMARY KEY,
            content_z  BLOB NOT NULL
        );

        CREATE TABLE redirects (
            lang        TEXT NOT NULL,
            form_lower  TEXT NOT NULL,
            target_word TEXT NOT NULL,
            kind        TEXT NOT NULL,
            prio        INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (lang, form_lower, target_word)
        ) WITHOUT ROWID;

        CREATE TABLE suggest (
            word_lower  TEXT NOT NULL,
            word        TEXT NOT NULL,
            lang        TEXT NOT NULL,
            target_word TEXT,
            kind        TEXT NOT NULL,
            score       INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (word_lower, lang, kind, word)
        ) WITHOUT ROWID;
        """
    )


def build_bundle(source_path: Path, out_path: Path) -> Dict[str, int]:
    """Compile thinned `dictionary.db` from `eng_ti_wordnet.db`."""
    if not source_path.exists():
        raise FileNotFoundError(f"Source database not found: {source_path}")

    t0 = time.time()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    src = sqlite3.connect(f"file:{source_path.resolve()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    # 1. Load OdeNet synsets and map OdeNet-only synsets (wn_synset_id IS NULL) to deterministic IDs >= 900_000_001
    print("[1/7] Loading OdeNet & WordNet synset metadata ...")
    odenet_to_sense_id: Dict[str, int] = {}
    wn_to_odenets: Dict[int, List[sqlite3.Row]] = defaultdict(list)
    odenet_by_id: Dict[str, sqlite3.Row] = {}

    next_ode_sense_id = 900_000_001
    for row in src.execute(
        """
        SELECT odenet_id, wn_synset_id, pos, de_definition, ti_definition,
               en_description, de_synonyms_json, antonym_odenet_ids_json
        FROM de_synsets
        ORDER BY odenet_id
        """
    ):
        oid = row["odenet_id"]
        odenet_by_id[oid] = row
        wn_id = row["wn_synset_id"]
        if wn_id is not None:
            odenet_to_sense_id[oid] = int(wn_id)
            wn_to_odenets[int(wn_id)].append(row)
        else:
            odenet_to_sense_id[oid] = next_ode_sense_id
            next_ode_sense_id += 1

    # Load clean TI words lookup
    ti_word_map: Dict[int, Tuple[str, Optional[str]]] = {}
    for row in src.execute("SELECT ti_word_id, word, audio FROM ti_words"):
        w = (row["word"] or "").strip()
        if is_clean_ti_word(w):
            ti_word_map[int(row["ti_word_id"])] = (w, compress_audio_url(row["audio"]))

    # 2. Build English entries (in_wordnet = 1 and has sense_translations)
    print("[2/7] Building English entries ...")
    en_word_meta: Dict[int, Tuple[str, str, Optional[str]]] = {}
    for row in src.execute(
        """
        SELECT DISTINCT ew.en_word_id, ew.lemma, ew.lemma_lower, ew.audio
        FROM en_words ew
        JOIN sense_translations st ON st.en_word_id = ew.en_word_id
        WHERE ew.in_wordnet = 1
        """
    ):
        en_word_meta[int(row["en_word_id"])] = (
            row["lemma"].strip(),
            row["lemma_lower"].strip().lower(),
            compress_audio_url(row["audio"]),
        )

    # Group translations per (en_word_id, synset_id)
    en_sense_trans: Dict[Tuple[int, int], List[Tuple[str, int, int, int]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT st.en_word_id, st.synset_id, st.ti_word_id, st.source, st.rank_id, st.sort_order
        FROM sense_translations st
        JOIN en_words ew ON ew.en_word_id = st.en_word_id
        WHERE ew.in_wordnet = 1
        """
    ):
        tid = int(row["ti_word_id"])
        if tid not in ti_word_map:
            continue
        ti_word, _ = ti_word_map[tid]
        src_prio = 0 if row["source"] == "existing" else 1
        rank_id = int(row["rank_id"]) if row["rank_id"] is not None else 999999
        sort_order = int(row["sort_order"] or 0)
        en_sense_trans[(int(row["en_word_id"]), int(row["synset_id"]))].append(
            (ti_word, src_prio, rank_id, sort_order)
        )

    # Order EN senses by tag_cnt DESC, min_rank_id ASC, sense_number ASC
    en_senses_by_word: Dict[int, List[Tuple[int, int, int, int]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT ws.en_word_id, ws.synset_id, ws.tag_cnt, ws.sense_number
        FROM wn_senses ws
        JOIN en_words ew ON ew.en_word_id = ws.en_word_id
        WHERE ew.in_wordnet = 1
        """
    ):
        eid = int(row["en_word_id"])
        if eid not in en_word_meta:
            continue
        sid = int(row["synset_id"])
        if (eid, sid) not in en_sense_trans:
            continue
        ranks = [t[2] for t in en_sense_trans[(eid, sid)] if t[2] < 999999]
        min_rank = min(ranks) if ranks else 999999
        en_senses_by_word[eid].append(
            (sid, int(row["tag_cnt"] or 0), min_rank, int(row["sense_number"] or 999))
        )

    en_entries: Dict[str, Tuple[str, Dict[str, Any], int]] = {}
    used_sense_ids: Set[int] = set()

    for eid, sense_list in en_senses_by_word.items():
        lemma, lemma_lower, audio = en_word_meta[eid]
        sense_list.sort(key=lambda x: (-x[1], x[2], x[3], x[0]))
        max_tag_cnt = max(x[1] for x in sense_list)
        s_items: List[List[Any]] = []
        for sid, _tag, _mr, _sn in sense_list:
            trs = sorted(en_sense_trans[(eid, sid)], key=lambda t: (t[1], t[2], t[3], t[0]))
            seen_tr: Set[str] = set()
            tr_payload: List[Dict[str, Any]] = []
            for idx, (ti_word, _sp, rank_id, _so) in enumerate(trs, start=1):
                if ti_word in seen_tr:
                    continue
                seen_tr.add(ti_word)
                tr_payload.append(
                    {"t": ti_word, "l": "ti", "r": rank_id if rank_id < 999999 else idx}
                )
            if not tr_payload:
                continue
            s_items.append([sid, tr_payload])
            used_sense_ids.add(sid)

        if not s_items:
            continue
        payload: Dict[str, Any] = {"s": s_items}
        if audio:
            payload["a"] = audio
        score = max_tag_cnt * 10 + len(s_items)
        en_entries[lemma_lower] = (lemma, payload, score)

    # 3. Build German entries (all de_words with de_sense_translations, keeping non-OdeNet too)
    print("[3/7] Building German entries ...")
    de_word_meta: Dict[int, Tuple[str, str, Optional[str]]] = {}
    for row in src.execute(
        """
        SELECT DISTINCT dw.de_word_id, dw.lemma, dw.lemma_lower, dw.audio
        FROM de_words dw
        JOIN de_sense_translations dst ON dst.de_word_id = dw.de_word_id
        """
    ):
        de_word_meta[int(row["de_word_id"])] = (
            row["lemma"].strip(),
            row["lemma_lower"].strip().lower(),
            compress_audio_url(row["audio"]),
        )

    # Preload de_senses rank & wn_senses max tag_cnt
    de_sense_rank_map: Dict[Tuple[int, int], int] = {}
    for row in src.execute("SELECT de_word_id, odenet_id, wn_synset_id, sense_rank FROM de_senses"):
        sid = int(row["wn_synset_id"]) if row["wn_synset_id"] is not None else odenet_to_sense_id.get(row["odenet_id"])
        if sid is None:
            continue
        key = (int(row["de_word_id"]), sid)
        rank = int(row["sense_rank"] or 999)
        if key not in de_sense_rank_map or rank < de_sense_rank_map[key]:
            de_sense_rank_map[key] = rank

    wn_tag_cnt_map: Dict[int, int] = {}
    for row in src.execute("SELECT synset_id, MAX(tag_cnt) AS mc FROM wn_senses GROUP BY synset_id"):
        wn_tag_cnt_map[int(row["synset_id"])] = int(row["mc"] or 0)

    de_sense_trans: Dict[Tuple[int, int], List[Tuple[str, int, int, int]]] = defaultdict(list)
    for row in src.execute(
        """
        SELECT de_word_id, odenet_id, wn_synset_id, ti_word_id, source, rank_id, sort_order
        FROM de_sense_translations
        """
    ):
        did = int(row["de_word_id"])
        tid = int(row["ti_word_id"])
        if did not in de_word_meta or tid not in ti_word_map:
            continue
        sid = (
            int(row["wn_synset_id"])
            if row["wn_synset_id"] is not None
            else odenet_to_sense_id.get(row["odenet_id"])
        )
        if sid is None:
            continue
        ti_word, _ = ti_word_map[tid]
        src_prio = 0 if row["source"] in ("existing", "prelinked") else 1
        rank_id = int(row["rank_id"]) if row["rank_id"] is not None else 999999
        sort_order = int(row["sort_order"] or 0)
        de_sense_trans[(did, sid)].append((ti_word, src_prio, rank_id, sort_order))

    de_senses_by_word: Dict[int, List[Tuple[int, int, int, int]]] = defaultdict(list)
    for (did, sid), trs in de_sense_trans.items():
        ranks = [t[2] for t in trs if t[2] < 999999]
        min_rank = min(ranks) if ranks else 999999
        tag_cnt = wn_tag_cnt_map.get(sid, 0)
        sense_rank = de_sense_rank_map.get((did, sid), 999)
        de_senses_by_word[did].append((sid, tag_cnt, min_rank, sense_rank))

    de_entries: Dict[str, Tuple[str, Dict[str, Any], int]] = {}
    for did, sense_list in de_senses_by_word.items():
        lemma, lemma_lower, audio = de_word_meta[did]
        sense_list.sort(key=lambda x: (x[2], x[3], -x[1], x[0]))
        max_tag_cnt = max(x[1] for x in sense_list)
        s_items = []
        for sid, _tag, _mr, _sr in sense_list:
            trs = sorted(de_sense_trans[(did, sid)], key=lambda t: (t[1], t[2], t[3], t[0]))
            seen_tr: Set[str] = set()
            tr_payload = []
            for idx, (ti_word, _sp, rank_id, _so) in enumerate(trs, start=1):
                if ti_word in seen_tr:
                    continue
                seen_tr.add(ti_word)
                tr_payload.append(
                    {"t": ti_word, "l": "ti", "r": rank_id if rank_id < 999999 else idx}
                )
            if not tr_payload:
                continue
            s_items.append([sid, tr_payload])
            used_sense_ids.add(sid)

        if not s_items:
            continue
        payload = {"s": s_items}
        if audio:
            payload["a"] = audio
        score = max_tag_cnt * 10 + len(s_items)
        de_entries[lemma_lower] = (lemma, payload, score)

    # Cross-language "also" hint for EN <-> DE overlap
    for word_lower in en_entries:
        if word_lower in de_entries:
            en_entries[word_lower][1]["also"] = ["de"]
    for word_lower in de_entries:
        if word_lower in en_entries:
            de_entries[word_lower][1]["also"] = ["en"]

    # 4. Build reverse Tigrinya entries (`lang = 'ti'`)
    print("[4/7] Building reverse Tigrinya entries ...")
    # Group translations by (ti_word_id, sense_id) -> list of (word, lang, prio, rank, tag_cnt)
    ti_sense_trans: Dict[Tuple[int, int], List[Tuple[str, str, int, int, int]]] = defaultdict(list)

    for row in src.execute(
        """
        SELECT st.ti_word_id, st.synset_id, ew.lemma, st.source, st.rank_id,
               COALESCE(ws.tag_cnt, 0) AS tag_cnt,
               COALESCE(ws.sense_number, 999) AS sense_number
        FROM sense_translations st
        JOIN en_words ew ON ew.en_word_id = st.en_word_id
        LEFT JOIN wn_senses ws ON ws.en_word_id = ew.en_word_id AND ws.synset_id = st.synset_id
        WHERE ew.in_wordnet = 1
        """
    ):
        tid = int(row["ti_word_id"])
        if tid not in ti_word_map:
            continue
        sid = int(row["synset_id"])
        src_prio = 0 if row["source"] == "existing" else 1
        rank_id = int(row["rank_id"]) if row["rank_id"] is not None else 999999
        ti_sense_trans[(tid, sid)].append(
            (row["lemma"].strip(), "en", src_prio, rank_id, int(row["tag_cnt"]))
        )

    for row in src.execute(
        """
        SELECT dst.ti_word_id, dst.odenet_id, dst.wn_synset_id, dw.lemma, dst.source, dst.rank_id
        FROM de_sense_translations dst
        JOIN de_words dw ON dw.de_word_id = dst.de_word_id
        """
    ):
        tid = int(row["ti_word_id"])
        if tid not in ti_word_map:
            continue
        sid = (
            int(row["wn_synset_id"])
            if row["wn_synset_id"] is not None
            else odenet_to_sense_id.get(row["odenet_id"])
        )
        if sid is None:
            continue
        src_prio = 0 if row["source"] in ("existing", "prelinked") else 1
        rank_id = int(row["rank_id"]) if row["rank_id"] is not None else 999999
        tag_cnt = wn_tag_cnt_map.get(sid, 0)
        ti_sense_trans[(tid, sid)].append(
            (row["lemma"].strip(), "de", src_prio, rank_id, tag_cnt)
        )

    ti_senses_by_word: Dict[int, List[Tuple[int, int, int]]] = defaultdict(list)
    for (tid, sid), trs in ti_sense_trans.items():
        max_tag = max(t[4] for t in trs)
        ranks = [t[3] for t in trs if t[3] < 999999]
        min_rank = min(ranks) if ranks else 999999
        ti_senses_by_word[tid].append((sid, max_tag, min_rank))

    ti_entries: Dict[str, Tuple[str, Dict[str, Any], int]] = {}
    ti_id_to_word: Dict[int, str] = {}
    for tid, sense_list in ti_senses_by_word.items():
        ti_word, audio = ti_word_map[tid]
        ti_id_to_word[tid] = ti_word
        word_lower = ti_word.lower()
        sense_list.sort(key=lambda x: (-x[1], x[2], x[0]))
        max_tag = max(x[1] for x in sense_list)
        s_items = []
        for sid, _tag, _mr in sense_list:
            trs = sorted(
                ti_sense_trans[(tid, sid)],
                key=lambda t: (t[1], t[2], -t[4], t[3], t[0].lower()),
            )
            seen_tr: Set[Tuple[str, str]] = set()
            tr_payload = []
            for idx, (tr_word, tr_lang, _sp, rank_id, _tc) in enumerate(trs, start=1):
                key = (tr_lang, tr_word.lower())
                if key in seen_tr:
                    continue
                seen_tr.add(key)
                tr_payload.append(
                    {"t": tr_word, "l": tr_lang, "r": rank_id if rank_id < 999999 else idx}
                )
            if not tr_payload:
                continue
            s_items.append([sid, tr_payload])
            used_sense_ids.add(sid)

        if not s_items:
            continue
        payload = {"s": s_items}
        if audio:
            payload["a"] = audio
        score = max_tag * 10 + len(s_items)
        ti_entries[word_lower] = (ti_word, payload, score)

    # 5. Build shared `senses` payloads ONLY for `used_sense_ids`
    print(f"[5/7] Compiling {len(used_sense_ids):,} shared synset payloads ...")

    # Preload wn_synsets
    wn_synset_rows: Dict[int, sqlite3.Row] = {}
    for row in src.execute(
        """
        SELECT synset_id, pos, en_definition, ti_definition, de_definition,
               en_synonyms_json, antonym_synset_ids_json
        FROM wn_synsets
        """
    ):
        wn_synset_rows[int(row["synset_id"])] = row

    # Preload TI words grouped by synset_id for syn['ti'] and ant['ti']
    synset_ti_words: Dict[int, List[Tuple[str, int, int, int]]] = defaultdict(list)
    for (tid, sid), trs in ti_sense_trans.items():
        ti_word, _ = ti_word_map[tid]
        best_prio = min(t[2] for t in trs)
        best_rank = min(t[3] for t in trs)
        match_cnt = len(trs)
        synset_ti_words[sid].append((ti_word, best_prio, -match_cnt, best_rank))

    synset_ti_clean: Dict[int, List[str]] = {}
    for sid, items in synset_ti_words.items():
        items.sort(key=lambda x: (x[1], x[2], x[3], len(x[0]), x[0]))
        synset_ti_clean[sid] = _dedup_clean_list((x[0] for x in items), check_ti=True, limit=25)

    # Preload examples
    en_examples_by_synset: Dict[int, List[Tuple[str, Optional[str], Optional[str]]]] = defaultdict(list)
    for row in src.execute(
        "SELECT synset_id, en_sentence, ti_sentence, match_flag FROM synset_examples ORDER BY example_id"
    ):
        sid = int(row["synset_id"])
        if sid in used_sense_ids:
            en_examples_by_synset[sid].append((row["en_sentence"], row["ti_sentence"], row["match_flag"]))

    de_examples_by_sense: Dict[int, List[Tuple[str, Optional[str], Optional[str]]]] = defaultdict(list)
    for row in src.execute(
        "SELECT odenet_id, wn_synset_id, de_sentence, ti_sentence, match_flag FROM de_examples ORDER BY de_example_id"
    ):
        sid = (
            int(row["wn_synset_id"])
            if row["wn_synset_id"] is not None
            else odenet_to_sense_id.get(row["odenet_id"])
        )
        if sid is not None and sid in used_sense_ids:
            de_examples_by_sense[sid].append((row["de_sentence"], row["ti_sentence"], row["match_flag"]))

    senses_rows: List[Tuple[int, bytes]] = []
    ode_sense_id_to_row = {
        sid: odenet_by_id[oid]
        for oid, sid in odenet_to_sense_id.items()
        if sid >= 900_000_001
    }

    for sid in sorted(used_sense_ids):
        if sid < 900_000_000:
            ws = wn_synset_rows.get(sid)
            if ws is None:
                continue
            pos = ws["pos"]
            def_en = (ws["en_definition"] or "").strip() or None
            def_ti = (ws["ti_definition"] or "").strip() or None
            def_de = (ws["de_definition"] or "").strip() or None

            linked_odes = wn_to_odenets.get(sid, [])
            if not def_de:
                for ode in linked_odes:
                    if ode["de_definition"] and ode["de_definition"].strip():
                        def_de = ode["de_definition"].strip()
                        break
            if not def_ti:
                for ode in linked_odes:
                    if ode["ti_definition"] and ode["ti_definition"].strip():
                        def_ti = ode["ti_definition"].strip()
                        break

            en_syn_raw = json.loads(ws["en_synonyms_json"]) if ws["en_synonyms_json"] else []
            en_syns = _dedup_clean_list(en_syn_raw, limit=25)
            de_syns_all: List[str] = []
            for ode in linked_odes:
                if ode["de_synonyms_json"]:
                    de_syns_all.extend(json.loads(ode["de_synonyms_json"]))
            de_syns = _dedup_clean_list(de_syns_all, limit=25)
            ti_syns = synset_ti_clean.get(sid, [])

            ant_en_raw: List[str] = []
            ant_ti_raw: List[str] = []
            ant_de_raw: List[str] = []
            if ws["antonym_synset_ids_json"]:
                for aid in json.loads(ws["antonym_synset_ids_json"]):
                    aws = wn_synset_rows.get(int(aid))
                    if aws and aws["en_synonyms_json"]:
                        ant_en_raw.extend(json.loads(aws["en_synonyms_json"])[:3])
                    ant_ti_raw.extend(synset_ti_clean.get(int(aid), [])[:5])
                    for aode in wn_to_odenets.get(int(aid), []):
                        if aode["de_synonyms_json"]:
                            ant_de_raw.extend(json.loads(aode["de_synonyms_json"])[:3])
            for ode in linked_odes:
                if ode["antonym_odenet_ids_json"]:
                    for aoid in json.loads(ode["antonym_odenet_ids_json"]):
                        aode = odenet_by_id.get(aoid)
                        if aode and aode["de_synonyms_json"]:
                            ant_de_raw.extend(json.loads(aode["de_synonyms_json"])[:3])
                        if aode and aode["wn_synset_id"]:
                            ant_ti_raw.extend(synset_ti_clean.get(int(aode["wn_synset_id"]), [])[:5])

            ant_en = _dedup_clean_list(ant_en_raw, limit=15)
            ant_de = _dedup_clean_list(ant_de_raw, limit=15)
            ant_ti = _dedup_clean_list(ant_ti_raw, check_ti=True, limit=15)
        else:
            ode = ode_sense_id_to_row.get(sid)
            if ode is None:
                continue
            pos = ode["pos"]
            def_en = (ode["en_description"] or "").strip() or None
            def_ti = (ode["ti_definition"] or "").strip() or None
            def_de = (ode["de_definition"] or "").strip() or None
            en_syns = []
            de_syns = _dedup_clean_list(
                json.loads(ode["de_synonyms_json"]) if ode["de_synonyms_json"] else [], limit=25
            )
            ti_syns = synset_ti_clean.get(sid, [])

            ant_en = []
            ant_de_raw = []
            ant_ti_raw = []
            if ode["antonym_odenet_ids_json"]:
                for aoid in json.loads(ode["antonym_odenet_ids_json"]):
                    aode = odenet_by_id.get(aoid)
                    if aode and aode["de_synonyms_json"]:
                        ant_de_raw.extend(json.loads(aode["de_synonyms_json"])[:3])
                    asid = odenet_to_sense_id.get(aoid)
                    if asid is not None:
                        ant_ti_raw.extend(synset_ti_clean.get(asid, [])[:5])
            ant_de = _dedup_clean_list(ant_de_raw, limit=15)
            ant_ti = _dedup_clean_list(ant_ti_raw, check_ti=True, limit=15)

        syn_obj: Dict[str, List[str]] = {}
        if en_syns:
            syn_obj["en"] = en_syns
        if de_syns:
            syn_obj["de"] = de_syns
        if ti_syns:
            syn_obj["ti"] = ti_syns

        ant_obj: Dict[str, List[str]] = {}
        if ant_en:
            ant_obj["en"] = ant_en
        if ant_de:
            ant_obj["de"] = ant_de
        if ant_ti:
            ant_obj["ti"] = ant_ti

        ex_list = dedup_and_cap_examples(en_examples_by_synset.get(sid, []), "en", cap=4)
        ex_list.extend(dedup_and_cap_examples(de_examples_by_sense.get(sid, []), "de", cap=4))

        content: Dict[str, Any] = {
            "pos": pos,
            "def": def_en,
            "def_ti": def_ti,
            "def_de": def_de,
            "syn": syn_obj,
            "ant": ant_obj,
            "ex": ex_list,
        }
        senses_rows.append((sid, _compress_json(content)))

    # 6. Build redirects & suggest
    print("[6/7] Building redirects and suggest indexes ...")
    redirects_map: Dict[Tuple[str, str, str], Tuple[str, int]] = {}

    for row in src.execute(
        """
        SELECT sv.variant_word, tw.word AS canonical_word
        FROM ti_spelling_variants sv
        JOIN ti_words tw ON tw.ti_word_id = sv.canonical_ti_word_id
        """
    ):
        form = (row["variant_word"] or "").strip()
        canon = (row["canonical_word"] or "").strip()
        if not is_clean_ti_word(form) or not canon:
            continue
        if canon.lower() not in ti_entries:
            continue
        if form.lower() in ti_entries:
            continue
        key = ("ti", form.lower(), canon)
        if key not in redirects_map:
            redirects_map[key] = ("variant", 0)

    for row in src.execute(
        """
        SELECT surface_word, stem_word, stem_ti_word_id, rank_id, frequency
        FROM ti_inflections
        ORDER BY rank_id ASC, frequency DESC
        """
    ):
        form = (row["surface_word"] or "").strip()
        if not is_clean_ti_word(form):
            continue
        if form.lower() in ti_entries:
            continue
        target_word: Optional[str] = None
        if row["stem_ti_word_id"] is not None:
            target_word = ti_id_to_word.get(int(row["stem_ti_word_id"]))
        if not target_word and row["stem_word"]:
            cand = row["stem_word"].strip()
            if cand.lower() in ti_entries:
                target_word = ti_entries[cand.lower()][0]
        if not target_word:
            continue
        rank_id = int(row["rank_id"] or 0)
        freq = int(row["frequency"] or 0)
        prio = 100 + rank_id * 1000 + max(0, 1000 - min(freq, 1000))
        key = ("ti", form.lower(), target_word)
        if key not in redirects_map:
            redirects_map[key] = ("inflection", prio)

    # Suggest rows
    suggest_rows: List[Tuple[str, str, str, Optional[str], str, int]] = []
    for lang, entry_dict in (("en", en_entries), ("de", de_entries), ("ti", ti_entries)):
        for word_lower, (word_disp, _payload, score) in entry_dict.items():
            suggest_rows.append((word_lower, word_disp, lang, None, "entry", score))

    # Best target per (lang, form_lower, kind) for suggest
    best_redirect_for_suggest: Dict[Tuple[str, str, str], Tuple[str, int]] = {}
    for (lang, form_lower, target_word), (kind, prio) in redirects_map.items():
        skey = (lang, form_lower, kind)
        prev = best_redirect_for_suggest.get(skey)
        if prev is None or prio < prev[1]:
            best_redirect_for_suggest[skey] = (target_word, prio)

    for (lang, form_lower, kind), (target_word, _prio) in best_redirect_for_suggest.items():
        score = 2 if kind == "variant" else 1
        suggest_rows.append((form_lower, form_lower, lang, target_word, kind, score))

    # 7. Write target SQLite database
    print(f"[7/7] Writing SQLite bundle to {out_path} ...")
    dst = sqlite3.connect(str(out_path))
    _create_target_schema(dst)

    dst.executemany(
        "INSERT INTO languages (lang_code, name, is_geez) VALUES (?, ?, ?)",
        [("en", "English", 0), ("de", "Deutsch", 0), ("ti", "ትግርኛ", 1)],
    )

    entry_rows = []
    for lang, entry_dict in (("en", en_entries), ("de", de_entries), ("ti", ti_entries)):
        for word_lower, (word_disp, payload, _score) in entry_dict.items():
            entry_rows.append((lang, word_lower, word_disp, _compress_json(payload)))

    dst.executemany(
        "INSERT INTO entries (lang, word_lower, word, senses_z) VALUES (?, ?, ?, ?)",
        entry_rows,
    )
    dst.executemany(
        "INSERT INTO senses (sense_id, content_z) VALUES (?, ?)",
        senses_rows,
    )
    dst.executemany(
        "INSERT INTO redirects (lang, form_lower, target_word, kind, prio) VALUES (?, ?, ?, ?, ?)",
        [(lang, fl, tw, kind, prio) for (lang, fl, tw), (kind, prio) in redirects_map.items()],
    )
    dst.executemany(
        "INSERT INTO suggest (word_lower, word, lang, target_word, kind, score) VALUES (?, ?, ?, ?, ?, ?)",
        suggest_rows,
    )

    dst.execute("CREATE INDEX idx_suggest_prefix ON suggest(word_lower, score DESC)")
    dst.commit()
    dst.execute("ANALYZE")
    dst.commit()
    dst.close()
    src.close()

    elapsed = time.time() - t0
    size_mb = out_path.stat().st_size / (1024 * 1024)
    stats = {
        "en_entries": len(en_entries),
        "de_entries": len(de_entries),
        "ti_entries": len(ti_entries),
        "senses": len(senses_rows),
        "redirects": len(redirects_map),
        "suggest": len(suggest_rows),
        "size_mb": round(size_mb, 2),
        "elapsed_s": round(elapsed, 2),
    }
    print(f"Done in {elapsed:.2f}s -> {out_path} ({size_mb:.2f} MB): {stats}")
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile thinned dictionary.db bundle for Tigrinya Dictionary.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH)
    args = parser.parse_args()
    build_bundle(args.source, args.out)


if __name__ == "__main__":
    main()
