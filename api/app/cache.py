from __future__ import annotations

from collections import OrderedDict
import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

from app.config import Settings
from app.gcs_db import ensure_sqlite_db
from app.sqlite_store import SqliteDictionaryStore
from app.transliterate import has_geez, read_in_sara

POS_LABELS: Dict[str, str] = {
    "n": "noun",
    "v": "verb",
    "a": "adj",
    "s": "adj",
    "r": "adv",
}

PAIR_METADATA: Dict[str, Dict[str, str]] = {
    "en/ti": {"lang1": "en", "lang2": "ti", "label": "English → ትግርኛ"},
    "de/ti": {"lang1": "de", "lang2": "ti", "label": "Deutsch → ትግርኛ"},
    "ti/en": {"lang1": "ti", "lang2": "en", "label": "ትግርኛ → English"},
    "ti/de": {"lang1": "ti", "lang2": "de", "label": "ትግርኛ → Deutsch"},
}

_GEEZ_WORD_RE = re.compile(r"[\u1200-\u135a]+")


def _geez_consonants(text: str) -> str:
    """Map Ge'ez syllables to their base-order consonant characters for root/stem matching."""
    out: List[str] = []
    for ch in text:
        cp = ord(ch)
        if 0x1200 <= cp <= 0x1357:
            base = (cp - 0x1200) // 8
            out.append(chr(0x1200 + base * 8))
    return "".join(out)


def _ti_token_matches(tok: str, candidates: List[str]) -> bool:
    tc = _geez_consonants(tok)
    if not tc:
        return False
    for cand in candidates:
        if tok == cand:
            return True
        for sub in cand.split():
            if len(sub) < 2:
                continue
            if tok == sub:
                return True
            cc = _geez_consonants(sub)
            if not cc:
                continue
            if len(cc) >= 3 and cc in tc:
                return True
            if len(cc) >= 4 and cc[0] in ("\u12a0", "\u12a8") and cc[1:] in tc:
                return True
            if len(cc) == 3 and cc[-1] in ("\u12c8", "\u12e8"):
                stem2 = cc[:2]
                if tc.endswith(stem2) or (stem2 in tc and len(tc) <= len(stem2) + 2):
                    return True
    return False


def _latin_candidate_pattern(cand: str) -> Optional[str]:
    clean = cand.strip()
    if len(clean) < 2:
        return None
    parts = clean.split()
    if not parts:
        return None
    first = parts[0]
    if len(first) >= 4:
        stem = first[:-1] if first.lower().endswith("e") else first
        first_pat = rf"(?:{re.escape(first)}[a-zäöüß]*|{re.escape(stem)}(?:s|es|ed|d|ing|er|ers|en|e|te|ten))"
    else:
        first_pat = re.escape(first)
    if len(parts) == 1:
        return rf"\b{first_pat}\b"
    rest_pat = r"\s+".join(re.escape(p) for p in parts[1:])
    return rf"\b{first_pat}\s+{rest_pat}\b"


def highlight_segments(
    sentence: Optional[str],
    candidates: List[str],
    *,
    is_geez: bool,
) -> List[Dict[str, Any]]:
    """Split `sentence` into `{text, hl}` segments highlighting matching words in green."""
    if not sentence:
        return []
    clean_cands = [c.strip() for c in candidates if c and c.strip()]
    if not clean_cands:
        return [{"text": sentence, "hl": False}]

    spans: List[Tuple[int, int]] = []
    if is_geez:
        for m in _GEEZ_WORD_RE.finditer(sentence):
            if _ti_token_matches(m.group(0), clean_cands):
                spans.append((m.start(), m.end()))
    else:
        ordered = sorted(set(clean_cands), key=len, reverse=True)
        patterns = [p for p in (_latin_candidate_pattern(c) for c in ordered) if p]
        if patterns:
            combined_re = re.compile("|".join(patterns), flags=re.IGNORECASE)
            for m in combined_re.finditer(sentence):
                spans.append((m.start(), m.end()))

    if not spans:
        return [{"text": sentence, "hl": False}]

    parts: List[Dict[str, Any]] = []
    pos = 0
    for start, end in spans:
        if start > pos:
            parts.append({"text": sentence[pos:start], "hl": False})
        parts.append({"text": sentence[start:end], "hl": True})
        pos = end
    if pos < len(sentence):
        parts.append({"text": sentence[pos:], "hl": False})
    return parts


class DictionaryCache:
    """Two-layer in-memory LRU cache (`entries` by (lang, word_lower) + shared `senses` by sense_id)."""

    def __init__(
        self,
        settings: Settings,
        sqlite_store: Optional[SqliteDictionaryStore] = None,
    ) -> None:
        self._settings = settings
        self._sqlite_store = sqlite_store
        if self._sqlite_store is None and settings.use_sqlite and settings.sqlite_path.exists():
            self._sqlite_store = SqliteDictionaryStore(settings.sqlite_path)

        self._languages: Dict[str, Dict[str, Any]] = {
            "en": {"langCode": "en", "name": "English", "isGeez": False},
            "de": {"langCode": "de", "name": "Deutsch", "isGeez": False},
            "ti": {"langCode": "ti", "name": "ትግርኛ", "isGeez": True},
        }
        self._entry_cache: "OrderedDict[Tuple[str, str], Optional[Dict[str, Any]]]" = OrderedDict()
        self._sense_cache: "OrderedDict[int, Dict[str, Any]]" = OrderedDict()
        self._redirect_cache: "OrderedDict[Tuple[str, str], Optional[Dict[str, str]]]" = OrderedDict()
        self._max_entries = 5000
        self._max_senses = 15000
        self._max_redirects = 5000

    async def startup(self) -> None:
        if self._sqlite_store is None and self._settings.use_sqlite:
            await ensure_sqlite_db(self._settings.sqlite_path, self._settings.gcs_db_uri)
            if self._settings.sqlite_path.exists():
                self._sqlite_store = SqliteDictionaryStore(self._settings.sqlite_path)
        if self._sqlite_store is not None:
            self._sqlite_store.open()
            loaded = self._sqlite_store.load_languages()
            if loaded:
                self._languages = loaded

    async def shutdown(self) -> None:
        if self._sqlite_store is not None:
            self._sqlite_store.close()

    def get_languages(self) -> Dict[str, Dict[str, Any]]:
        return self._languages

    def _get_entry(self, lang: str, word_lower: str) -> Optional[Dict[str, Any]]:
        key = (lang, word_lower)
        if key in self._entry_cache:
            self._entry_cache.move_to_end(key)
            return self._entry_cache[key]
        if self._sqlite_store is None:
            return None
        entry = self._sqlite_store.get_entry_raw(lang, word_lower)
        self._entry_cache[key] = entry
        while len(self._entry_cache) > self._max_entries:
            self._entry_cache.popitem(last=False)
        return entry

    def _resolve_redirect(self, lang: str, form_lower: str) -> Optional[Dict[str, str]]:
        key = (lang, form_lower)
        if key in self._redirect_cache:
            self._redirect_cache.move_to_end(key)
            return self._redirect_cache[key]
        if self._sqlite_store is None:
            return None
        red = self._sqlite_store.resolve_redirect(lang, form_lower)
        self._redirect_cache[key] = red
        while len(self._redirect_cache) > self._max_redirects:
            self._redirect_cache.popitem(last=False)
        return red

    def _get_senses_batch(self, sense_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        result: Dict[int, Dict[str, Any]] = {}
        missing: List[int] = []
        for sid in sense_ids:
            if sid in self._sense_cache:
                self._sense_cache.move_to_end(sid)
                result[sid] = self._sense_cache[sid]
            else:
                missing.append(sid)

        if missing and self._sqlite_store is not None:
            fetched = self._sqlite_store.get_senses_raw(missing)
            for sid, payload in fetched.items():
                self._sense_cache[sid] = payload
                self._sense_cache.move_to_end(sid)
                result[sid] = payload
            while len(self._sense_cache) > self._max_senses:
                self._sense_cache.popitem(last=False)

        return result

    def resolve_auto_direction(self, term: str) -> Tuple[str, str]:
        """Resolve `dir=auto` into (lang1, lang2) with Ge'ez -> ti/en and EN before DE tie-breaker."""
        clean = term.strip()
        if has_geez(clean):
            return ("ti", "en")
        word_lower = clean.lower()
        if self._get_entry("en", word_lower) is not None:
            return ("en", "ti")
        if self._get_entry("de", word_lower) is not None:
            return ("de", "ti")
        return ("en", "ti")

    def suggest(self, prefix: str, direction: str = "auto", limit: int = 12) -> List[Dict[str, Any]]:
        if self._sqlite_store is None:
            return []
        return self._sqlite_store.suggest(prefix, direction=direction, limit=limit)

    def lookup(
        self,
        lang1: str,
        lang2: str,
        term: str,
        limit: int = 6,
    ) -> Dict[str, Any]:
        """Perform 2-table lookup with variant/inflection resolution and strict pair filtering."""
        pair = f"{lang1}/{lang2}"
        pair_meta = PAIR_METADATA.get(pair)
        if pair_meta is None:
            raise ValueError(f"Unsupported language pair: {pair}")

        clean_term = term.strip()
        q_lower = clean_term.lower()

        entry = self._get_entry(lang1, q_lower)
        redirect_info: Optional[Dict[str, str]] = None

        if entry is None:
            red = self._resolve_redirect(lang1, q_lower)
            if red is not None:
                target_entry = self._get_entry(lang1, red["target_word"].lower())
                if target_entry is not None:
                    entry = target_entry
                    redirect_info = {
                        "fromQuery": clean_term,
                        "targetWord": target_entry["word"],
                        "kind": red["kind"],
                    }

        if entry is None:
            suggestions = self.suggest(clean_term, direction=pair, limit=6)
            if not suggestions:
                suggestions = self.suggest(clean_term, direction="auto", limit=6)
            return {
                "found": False,
                "pair": pair,
                "pairLabel": pair_meta["label"],
                "lang1": lang1,
                "lang2": lang2,
                "query": clean_term,
                "canonicalWord": clean_term,
                "redirectedFrom": None,
                "alsoIn": [],
                "audioUrl": None,
                "transliteration": read_in_sara(clean_term) if lang1 == "ti" else None,
                "totalSenses": 0,
                "shownSenses": 0,
                "limit": limit,
                "senses": [],
                "suggestions": suggestions,
            }

        # Filter senses to those that have translations in lang2
        filtered_raw_senses: List[Tuple[int, List[Dict[str, Any]]]] = []
        for item in entry.get("senses", []):
            sid = int(item[0])
            trs = [t for t in item[1] if t.get("l") == lang2]
            if not trs:
                continue
            filtered_raw_senses.append((sid, trs))

        # If TI->DE or TI->EN had no senses in lang2, still treat as not found for that pair
        if not filtered_raw_senses:
            return {
                "found": False,
                "pair": pair,
                "pairLabel": pair_meta["label"],
                "lang1": lang1,
                "lang2": lang2,
                "query": clean_term,
                "canonicalWord": entry["word"],
                "redirectedFrom": redirect_info,
                "alsoIn": [],
                "audioUrl": entry.get("audio"),
                "transliteration": read_in_sara(entry["word"]) if lang1 == "ti" else None,
                "totalSenses": 0,
                "shownSenses": 0,
                "limit": limit,
                "senses": [],
                "suggestions": self.suggest(clean_term, direction="auto", limit=6),
            }

        non_ti_lang = lang2 if lang1 == "ti" else lang1
        allowed_langs = {lang1, lang2}

        total_senses = len(filtered_raw_senses)
        all_payloads = self._get_senses_batch([sid for sid, _ in filtered_raw_senses])

        # Put senses without example sentences for this pair at the back, preserving rank order within each group
        filtered_raw_senses.sort(
            key=lambda item: 0 if any(ex.get("l") == non_ti_lang for ex in all_payloads.get(item[0], {}).get("ex", [])) else 1
        )

        slice_senses = filtered_raw_senses[:limit]
        sense_payloads = all_payloads

        canonical_word = entry["word"]
        canonical_lower = canonical_word.lower()

        rendered_senses: List[Dict[str, Any]] = []
        for idx, (sid, trs) in enumerate(slice_senses, start=1):
            sc = sense_payloads.get(sid, {})
            pos_raw = sc.get("pos", "")
            pos_label = POS_LABELS.get(pos_raw, pos_raw or "word")

            # Strict definition visibility by pair (no English sentences in de/ti or ti/de)
            if pair == "en/ti":
                primary_def = sc.get("def")
                secondary_def = sc.get("def_ti")
            elif pair == "de/ti":
                primary_def = sc.get("def_de")
                secondary_def = sc.get("def_ti")
            elif pair == "ti/en":
                primary_def = sc.get("def_ti")
                secondary_def = sc.get("def")
            else:  # ti/de
                primary_def = sc.get("def_ti")
                secondary_def = sc.get("def_de")
            bridge_def = None

            # Build unified destination list: ranked direct translations first,
            # followed by remaining destination synset words (deduplicated, capped at 8).
            syn_map = sc.get("syn", {})
            translations_out: List[Dict[str, Any]] = []
            seen_dest: Set[str] = {canonical_lower}
            for t in trs:
                w = t["t"]
                wl = w.lower()
                if wl in seen_dest:
                    continue
                seen_dest.add(wl)
                translations_out.append(
                    {
                        "word": w,
                        "lang": t["l"],
                        "rank": t.get("r"),
                        "href": f"/{lang2}/{lang1}/{quote(w, safe='')}",
                        "transliteration": read_in_sara(w) if lang2 == "ti" else None,
                    }
                )
                if len(translations_out) >= 8:
                    break

            for w in syn_map.get(lang2, []):
                if len(translations_out) >= 8:
                    break
                wl = w.lower()
                if wl in seen_dest:
                    continue
                seen_dest.add(wl)
                translations_out.append(
                    {
                        "word": w,
                        "lang": lang2,
                        "rank": None,
                        "href": f"/{lang2}/{lang1}/{quote(w, safe='')}",
                        "transliteration": read_in_sara(w) if lang2 == "ti" else None,
                    }
                )

            exclude_words: Set[str] = {canonical_lower}
            exclude_words.update(t["word"].lower() for t in translations_out)

            def _build_syn_list(target_lang: str, other_lang: str, cap: int) -> List[Dict[str, str]]:
                items: List[Dict[str, str]] = []
                for w in syn_map.get(target_lang, []):
                    if w.lower() in exclude_words:
                        continue
                    items.append(
                        {
                            "word": w,
                            "lang": target_lang,
                            "href": f"/{target_lang}/{other_lang}/{quote(w, safe='')}",
                        }
                    )
                    if len(items) >= cap:
                        break
                return items

            src_synonyms_out = _build_syn_list(lang1, lang2, 8)
            en_synonyms_out = _build_syn_list("en", "ti", 5) if pair in ("de/ti", "ti/de") else []

            # Split antonyms into destination language (lang2) first, then source language (lang1)
            ant_map = sc.get("ant", {})

            def _build_ant_list(target_lang: str, other_lang: str) -> List[Dict[str, str]]:
                if target_lang not in allowed_langs:
                    return []
                return [
                    {
                        "word": w,
                        "lang": target_lang,
                        "href": f"/{target_lang}/{other_lang}/{quote(w, safe='')}",
                    }
                    for w in ant_map.get(target_lang, [])
                ]

            dest_antonyms_out = _build_ant_list(lang2, lang1)
            src_antonyms_out = _build_ant_list(lang1, lang2)
            antonyms_out = dest_antonyms_out + src_antonyms_out

            # Filter examples strictly to non_ti_lang (en for en/ti & ti/en; de for de/ti & ti/de)
            if lang1 == "ti":
                non_ti_candidates = [t["word"] for t in translations_out]
                ti_candidates = [canonical_word] + [s["word"] for s in src_synonyms_out]
            else:
                non_ti_candidates = [canonical_word] + [s["word"] for s in src_synonyms_out]
                ti_candidates = [t["word"] for t in translations_out]

            examples_out = [
                {
                    "lang": ex.get("l"),
                    "sentence": ex.get("s"),
                    "tiSentence": ex.get("ti"),
                    "sentenceParts": highlight_segments(ex.get("s"), non_ti_candidates, is_geez=False),
                    "tiSentenceParts": highlight_segments(ex.get("ti"), ti_candidates, is_geez=True),
                    "flag": ex.get("f"),
                }
                for ex in sc.get("ex", [])
                if ex.get("l") == non_ti_lang
            ][:4]

            rendered_senses.append(
                {
                    "index": idx,
                    "senseId": sid,
                    "pos": pos_label,
                    "primaryDef": primary_def,
                    "secondaryDef": secondary_def,
                    "bridgeDef": bridge_def,
                    "translations": translations_out,
                    "srcSynonyms": src_synonyms_out,
                    "enSynonyms": en_synonyms_out,
                    "synonyms": src_synonyms_out,
                    "destAntonyms": dest_antonyms_out,
                    "srcAntonyms": src_antonyms_out,
                    "antonyms": antonyms_out,
                    "examples": examples_out,
                }
            )

        also_links = []
        for other in entry.get("also", []):
            if other == "de" and lang1 == "en":
                also_links.append({"lang": "de", "label": "Also in Deutsch", "href": f"/de/ti/{quote(canonical_word, safe='')}"})
            elif other == "en" and lang1 == "de":
                also_links.append({"lang": "en", "label": "Also in English", "href": f"/en/ti/{quote(canonical_word, safe='')}"})

        return {
            "found": True,
            "pair": pair,
            "pairLabel": pair_meta["label"],
            "lang1": lang1,
            "lang2": lang2,
            "query": clean_term,
            "canonicalWord": canonical_word,
            "redirectedFrom": redirect_info,
            "alsoIn": also_links,
            "audioUrl": entry.get("audio"),
            "transliteration": read_in_sara(canonical_word) if lang1 == "ti" else None,
            "totalSenses": total_senses,
            "shownSenses": len(rendered_senses),
            "limit": limit,
            "senses": rendered_senses,
            "suggestions": [],
        }
