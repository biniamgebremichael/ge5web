from __future__ import annotations

import json
import sqlite3
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.transliterate import normalize_ti_variant_query

AUDIO_PREFIX_MAP: Tuple[Tuple[str, str], ...] = (
    ("r:", "https://lex-audio.useremarkable.com/mp3/"),
    ("w:", "https://upload.wikimedia.org/wikipedia/commons/"),
    ("g:", "https://www.geezexperience.com/sound/"),
    ("e:", "https://www.tigrinyadictionary.com/en_mp3/"),
    ("t:", "https://www.tigrinyatranslate.com/static/audio/"),
)

_KIND_ORDER = {"entry": 0, "variant": 1, "inflection": 2}
_LANG_BADGE = {"en": "EN", "de": "DE", "ti": "TI"}


def expand_audio_url(short_url: Optional[str]) -> Optional[str]:
    """Expand 2-char audio prefix tokens back into full HTTPS URLs."""
    if not short_url:
        return None
    if short_url.startswith("r:"):
        filename = short_url[2:].lstrip("/")
        return f"https://www.tigrinyadictionary.com/en_mp3/{filename[0].lower()}/{filename}" if filename else None
    if short_url.startswith("w:"):
        subpath = short_url[2:].lstrip("/")
        if subpath.lower().endswith(".ogg"):
            subpath = subpath[:-4] + ".mp3"
        return f"https://www.tigrinyatranslate.com/static/audio/{subpath}"
    for short_prefix, full_prefix in AUDIO_PREFIX_MAP:
        if short_url.startswith(short_prefix):
            subpath = short_url[len(short_prefix) :]
            if short_prefix == "g:":
                if subpath.startswith("GE-"):
                    subpath = subpath[3:]
                if subpath.lower().endswith(".wav"):
                    subpath = subpath[:-4] + ".mp3"
            return full_prefix + subpath
    return short_url


class SqliteDictionaryStore:
    """Fast read-only SQLite store for the compiled 2-table dictionary bundle."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None

    def open(self) -> None:
        if self._conn is not None:
            return
        uri = f"file:{self._db_path.resolve()}?mode=ro"
        self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.open()
        assert self._conn is not None
        return self._conn

    def load_languages(self) -> Dict[str, Dict[str, Any]]:
        conn = self._ensure_conn()
        cur = conn.execute("SELECT lang_code, name, is_geez FROM languages ORDER BY lang_code")
        return {
            row[0]: {"langCode": row[0], "name": row[1], "isGeez": bool(row[2])}
            for row in cur.fetchall()
        }

    def get_entry_raw(self, lang: str, word_lower: str) -> Optional[Dict[str, Any]]:
        """Fetch and decompress a single entry row from `entries`."""
        conn = self._ensure_conn()
        row = conn.execute(
            "SELECT word, senses_z FROM entries WHERE lang = ? AND word_lower = ?",
            (lang, word_lower),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(zlib.decompress(row[1]).decode("utf-8"))
        return {
            "lang": lang,
            "word": row[0],
            "word_lower": word_lower,
            "audio": expand_audio_url(payload.get("a")),
            "also": payload.get("also", []),
            "senses": payload.get("s", []),
        }

    def resolve_redirect(self, lang: str, form_lower: str) -> Optional[Dict[str, str]]:
        """Look up variant/inflection redirects and on-the-fly Tigrinya normalization."""
        conn = self._ensure_conn()
        row = conn.execute(
            """
            SELECT target_word, kind
            FROM redirects
            WHERE lang = ? AND form_lower = ?
            ORDER BY CASE kind WHEN 'variant' THEN 0 ELSE 1 END, prio ASC
            LIMIT 1
            """,
            (lang, form_lower),
        ).fetchone()
        if row is not None:
            return {"target_word": row[0], "kind": row[1]}

        if lang == "ti":
            norm = normalize_ti_variant_query(form_lower)
            if norm and norm != form_lower:
                norm_lower = norm.lower()
                entry_row = conn.execute(
                    "SELECT word FROM entries WHERE lang = 'ti' AND word_lower = ?",
                    (norm_lower,),
                ).fetchone()
                if entry_row is not None:
                    return {"target_word": entry_row[0], "kind": "normalized"}
                red_row = conn.execute(
                    """
                    SELECT target_word, kind
                    FROM redirects
                    WHERE lang = 'ti' AND form_lower = ?
                    ORDER BY CASE kind WHEN 'variant' THEN 0 ELSE 1 END, prio ASC
                    LIMIT 1
                    """,
                    (norm_lower,),
                ).fetchone()
                if red_row is not None:
                    return {"target_word": red_row[0], "kind": red_row[1]}
        return None

    def get_senses_raw(self, sense_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        """Fetch and decompress shared synset payloads from `senses` in one query."""
        if not sense_ids:
            return {}
        conn = self._ensure_conn()
        placeholders = ",".join("?" for _ in sense_ids)
        rows = conn.execute(
            f"SELECT sense_id, content_z FROM senses WHERE sense_id IN ({placeholders})",
            sense_ids,
        ).fetchall()
        out: Dict[int, Dict[str, Any]] = {}
        for sid, blob in rows:
            out[int(sid)] = json.loads(zlib.decompress(blob).decode("utf-8"))
        return out

    def suggest(
        self,
        prefix: str,
        direction: str = "auto",
        limit: int = 12,
    ) -> List[Dict[str, Any]]:
        """Fast prefix autocomplete over the `suggest` index."""
        q_raw = prefix.strip()
        if not q_raw:
            return []
        q_lower = q_raw.lower()
        upper = q_lower + "\uffff"

        lang_filter: Optional[str] = None
        if direction in ("en/ti", "de/ti", "ti/en", "ti/de"):
            lang_filter = direction.split("/", 1)[0]

        conn = self._ensure_conn()
        # Fetch candidate pool using B-tree range scan on PRIMARY KEY (word_lower, ...)
        fetch_cap = max(limit * 5, 60)
        if lang_filter:
            rows = conn.execute(
                """
                SELECT word_lower, word, lang, target_word, kind, score
                FROM suggest
                WHERE word_lower >= ? AND word_lower < ? AND lang = ?
                ORDER BY
                    CASE WHEN word_lower = ? THEN 0 ELSE 1 END,
                    CASE kind WHEN 'entry' THEN 0 WHEN 'variant' THEN 1 ELSE 2 END,
                    score DESC,
                    LENGTH(word) ASC
                LIMIT ?
                """,
                (q_lower, upper, lang_filter, q_lower, fetch_cap),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT word_lower, word, lang, target_word, kind, score
                FROM suggest
                WHERE word_lower >= ? AND word_lower < ?
                ORDER BY
                    CASE WHEN word_lower = ? THEN 0 ELSE 1 END,
                    CASE kind WHEN 'entry' THEN 0 WHEN 'variant' THEN 1 ELSE 2 END,
                    score DESC,
                    LENGTH(word) ASC
                LIMIT ?
                """,
                (q_lower, upper, q_lower, fetch_cap),
            ).fetchall()

        # Re-sort cleanly in Python in case SQLite fetched by PK before ORDER BY
        sorted_rows = sorted(
            rows,
            key=lambda r: (
                0 if r[0] == q_lower else 1,
                _KIND_ORDER.get(r[4], 3),
                -int(r[5]),
                len(r[1]),
                r[0],
            ),
        )[:limit]

        results: List[Dict[str, Any]] = []
        for _wl, word, lang, target_word, kind, _score in sorted_rows:
            if lang == "en":
                target_dir = "en/ti"
            elif lang == "de":
                target_dir = "de/ti"
            else:
                target_dir = "ti/de" if direction == "ti/de" else "ti/en"

            lang_label = _LANG_BADGE.get(lang, lang.upper())
            badge = lang_label if kind == "entry" else f"{lang_label} · {kind}"
            results.append(
                {
                    "word": word,
                    "lang": lang,
                    "targetDir": target_dir,
                    "kind": kind,
                    "targetWord": target_word,
                    "badge": badge,
                }
            )
        return results
