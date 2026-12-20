from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import sys
from pathlib import Path
from typing import Dict
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
API_DIR = ROOT_DIR / "api"
SCRIPTS_DIR = ROOT_DIR / "scripts"
sys.path.insert(0, str(API_DIR))
sys.path.insert(0, str(SCRIPTS_DIR))

from app.cache import DictionaryCache
from app.config import Settings, get_settings
from app.gcs_db import build_gcs_media_url, ensure_sqlite_db, parse_gcs_uri
from app.mailer import MailNotConfiguredError, _build_contact_message, send_contact_email
from app.main import create_app
from app.security import SESSION_COOKIE_NAME, SecurityManager
from app.sqlite_store import SqliteDictionaryStore
from build_sqlite_bundle import build_bundle, is_clean_ti_word
from build_static_frontend import build_static_frontend


def _build_synthetic_source_db(src_path: Path) -> None:
    """Create a minimal synthetic `eng_ti_wordnet.db` covering EN, DE, TI, variants, inflections, and noise."""
    conn = sqlite3.connect(str(src_path))
    conn.executescript(
        """
        CREATE TABLE en_words (
            en_word_id INTEGER PRIMARY KEY,
            lemma TEXT NOT NULL,
            lemma_lower TEXT NOT NULL UNIQUE,
            in_wordnet INTEGER NOT NULL DEFAULT 0,
            in_legacy_dict INTEGER NOT NULL DEFAULT 0,
            g3_word_id INTEGER,
            respell TEXT,
            pos_hint TEXT,
            audio TEXT,
            image TEXT,
            enrichment_status TEXT NOT NULL DEFAULT 'pending',
            enrichment_error TEXT,
            enriched_at TEXT
        );
        CREATE TABLE wn_synsets (
            synset_id INTEGER PRIMARY KEY,
            pos TEXT NOT NULL,
            lex_filenum INTEGER NOT NULL,
            en_definition TEXT NOT NULL,
            ti_definition TEXT,
            de_definition TEXT,
            en_synonyms_json TEXT NOT NULL,
            antonym_synset_ids_json TEXT,
            ti_enriched INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE wn_senses (
            sense_id INTEGER PRIMARY KEY AUTOINCREMENT,
            en_word_id INTEGER NOT NULL,
            synset_id INTEGER NOT NULL,
            sense_key TEXT,
            pos TEXT NOT NULL,
            sense_number INTEGER NOT NULL DEFAULT 999,
            tag_cnt INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE ti_words (
            ti_word_id INTEGER PRIMARY KEY,
            word TEXT NOT NULL UNIQUE,
            g3_word_id INTEGER,
            respell TEXT,
            pos TEXT,
            pos2 TEXT,
            audio TEXT,
            image TEXT,
            source TEXT NOT NULL DEFAULT 'legacy'
        );
        CREATE TABLE sense_translations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            en_word_id INTEGER NOT NULL,
            synset_id INTEGER NOT NULL,
            ti_word_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            legacy_dict_id INTEGER,
            rank_id INTEGER,
            user_rank_id INTEGER,
            sort_order INTEGER NOT NULL DEFAULT 0,
            note TEXT
        );
        CREATE TABLE synset_examples (
            example_id INTEGER PRIMARY KEY AUTOINCREMENT,
            synset_id INTEGER NOT NULL,
            en_sentence TEXT NOT NULL,
            ti_sentence TEXT,
            example_source TEXT NOT NULL,
            match_flag TEXT,
            matched_ti_word TEXT,
            flag_reason TEXT
        );
        CREATE TABLE de_words (
            de_word_id INTEGER PRIMARY KEY,
            lemma TEXT NOT NULL,
            lemma_lower TEXT NOT NULL UNIQUE,
            in_odenet INTEGER NOT NULL DEFAULT 0,
            in_legacy_dict INTEGER NOT NULL DEFAULT 0,
            g3_word_id INTEGER,
            respell TEXT,
            pos_hint TEXT,
            audio TEXT,
            image TEXT,
            enrichment_status TEXT NOT NULL DEFAULT 'pending',
            enrichment_error TEXT,
            enriched_at TEXT
        );
        CREATE TABLE de_synsets (
            odenet_id TEXT PRIMARY KEY,
            wn_synset_id INTEGER,
            ili TEXT,
            pos TEXT NOT NULL,
            de_definition TEXT,
            ti_definition TEXT,
            en_description TEXT,
            de_synonyms_json TEXT NOT NULL,
            antonym_odenet_ids_json TEXT,
            match_method TEXT
        );
        CREATE TABLE de_senses (
            de_sense_id INTEGER PRIMARY KEY AUTOINCREMENT,
            de_word_id INTEGER NOT NULL,
            odenet_id TEXT NOT NULL,
            wn_synset_id INTEGER,
            pos TEXT NOT NULL,
            sense_rank INTEGER NOT NULL DEFAULT 999
        );
        CREATE TABLE de_sense_translations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            de_word_id INTEGER NOT NULL,
            odenet_id TEXT,
            wn_synset_id INTEGER,
            ti_word_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            legacy_dict_id INTEGER,
            rank_id INTEGER,
            user_rank_id INTEGER,
            sort_order INTEGER NOT NULL DEFAULT 0,
            note TEXT
        );
        CREATE TABLE de_examples (
            de_example_id INTEGER PRIMARY KEY AUTOINCREMENT,
            odenet_id TEXT,
            wn_synset_id INTEGER,
            de_sentence TEXT NOT NULL,
            ti_sentence TEXT,
            example_source TEXT NOT NULL,
            match_flag TEXT,
            matched_ti_word TEXT,
            flag_reason TEXT
        );
        CREATE TABLE ti_spelling_variants (
            variant_id INTEGER PRIMARY KEY AUTOINCREMENT,
            variant_word TEXT NOT NULL UNIQUE,
            canonical_ti_word_id INTEGER NOT NULL,
            rules_triggered TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'orthographic'
        );
        CREATE TABLE ti_inflections (
            inflection_id INTEGER PRIMARY KEY AUTOINCREMENT,
            surface_word TEXT NOT NULL,
            frequency INTEGER NOT NULL,
            rank_id INTEGER NOT NULL DEFAULT 0,
            pos INTEGER NOT NULL,
            root_code TEXT,
            stem_word TEXT,
            stem_ti_word_id INTEGER,
            features_json TEXT NOT NULL,
            explanation TEXT NOT NULL
        );
        """
    )

    # Synsets: love (107558676), hate antonym (107559999), hand (105564590), produce (201620000), permit (300100000) + 7 extra senses for polysemy pagination test
    synsets = [
        (107558676, "n", 12, "a strong positive emotion of regard and affection", "ሓያል ኣወንታዊ ስምዒት ፍቕሪ", "ein starkes Gefühl der Zuneigung", json.dumps(["love", "passion", "affection"]), json.dumps([107559999]), 1),
        (107559999, "n", 12, "the emotion of intense dislike", "ብርቱዕ ጽልኢ", "heftige Abneigung", json.dumps(["hatred", "hate"]), json.dumps([107558676]), 1),
        (105564590, "n", 8, "the distal extremity of the upper limb", "ኢድ", "oberes Ende des Arms", json.dumps(["hand", "mitt"]), None, 1),
        (201620000, "v", 36, "bring forth or yield", "ምፍራይ", "hervorbringen", json.dumps(["produce", "yield"]), None, 1),
        (300100000, "a", 0, "allowed or permitted", "ፍቑድ", "erlaubt", json.dumps(["allowed", "permitted"]), None, 1),
    ]
    for idx in range(1, 8):
        synsets.append(
            (108000000 + idx, "n", 12, f"extra love meaning {idx}", f"ተወሳኺ ትርጉም {idx}", None, json.dumps(["love"]), None, 1)
        )
    conn.executemany(
        "INSERT INTO wn_synsets (synset_id, pos, lex_filenum, en_definition, ti_definition, de_definition, en_synonyms_json, antonym_synset_ids_json, ti_enriched) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        synsets,
    )

    # EN words
    conn.executemany(
        "INSERT INTO en_words (en_word_id, lemma, lemma_lower, in_wordnet, audio, enrichment_status) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "love", "love", 1, "https://lex-audio.useremarkable.com/mp3/love_us_1.mp3", "done"),
            (2, "hand", "hand", 1, "https://lex-audio.useremarkable.com/mp3/hand_us_1.mp3", "done"),
            (3, "unenriched", "unenriched", 1, None, "pending"),
            (4, "nonwn", "nonwn", 0, None, "pending"),
            (5, "produce", "produce", 1, None, "done"),
            (6, "allowed", "allowed", 1, None, "done"),
            (7, "hatred", "hatred", 1, None, "done"),
        ],
    )

    # WN senses (love has 8 senses so pagination > 6 can be tested!)
    wn_senses = [
        (1, 107558676, "n", 1, 50),
        (2, 105564590, "n", 1, 40),
        (5, 201620000, "v", 1, 20),
        (6, 300100000, "a", 1, 15),
        (7, 107559999, "n", 1, 12),
    ]
    for idx in range(1, 8):
        wn_senses.append((1, 108000000 + idx, "n", idx + 1, 10 - idx))
    conn.executemany(
        "INSERT INTO wn_senses (en_word_id, synset_id, pos, sense_number, tag_cnt) VALUES (?, ?, ?, ?, ?)",
        wn_senses,
    )

    # TI words (including unmapped and dirty token glitch)
    conn.executemany(
        "INSERT INTO ti_words (ti_word_id, word, audio) VALUES (?, ?, ?)",
        [
            (10, "ፍቕሪ", "GE-2/1002.wav"),
            (11, "ሓልዮት", None),
            (12, "ጽልኢ", None),
            (13, "ኢድ", None),
            (14, "ኣፍረየ", None),
            (15, "ፍቑድ", None),
            (16, "ትርጉም ኣልቦ", None),
            (17, "unmappedti", None),
            (18, "ተሰማምpart", None),
        ],
    )

    # EN -> TI sense translations
    st_rows = [
        (1, 107558676, 10, "existing", 1, 0),
        (1, 107558676, 11, "gemini", None, 1),
        (1, 107558676, 18, "gemini", None, 2),  # glitch token -> should be filtered out
        (2, 105564590, 13, "existing", 1, 0),
        (5, 201620000, 14, "existing", 1, 0),
        (6, 300100000, 15, "existing", 1, 0),
        (6, 300100000, 16, "gemini", None, 1),
        (7, 107559999, 12, "existing", 1, 0),
        (4, 107558676, 10, "existing", 1, 0),  # nonwn -> should be skipped
    ]
    for idx in range(1, 8):
        st_rows.append((1, 108000000 + idx, 10, "gemini", None, idx))
    conn.executemany(
        "INSERT INTO sense_translations (en_word_id, synset_id, ti_word_id, source, rank_id, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
        st_rows,
    )

    # EN examples: 6 examples on 107558676 (with duplicate ti_sentence and der/dif flags -> cap at 4!)
    conn.executemany(
        "INSERT INTO synset_examples (synset_id, en_sentence, ti_sentence, example_source, match_flag, flag_reason) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (107558676, "their love for their country", "ፍቕሮም ንሃገሮም", "wordnet", None, None),
            (107558676, "their deep love for their country", "ፍቕሮም ንሃገሮም", "gemini", None, None),  # duplicate ti_sentence!
            (107558676, "she had a deep love for music", "ንሙዚቃ ዓሚቝ ፍቕሪ ነይርዋ", "gemini", "der", "derived"),
            (107558676, "a mother's love", "ፍቕሪ ኣደ", "wordnet", None, None),
            (107558676, "love conquers all", "ፍቕሪ ንኹሉ ይስዕር", "gemini", "dif", "diff"),
            (107558676, "fifth extra example should be capped", "ሓምሻይ ኣብነት", "gemini", "dif", "diff"),
        ],
    )

    # DE words (including non-OdeNet prelinked word and pending unenriched word)
    conn.executemany(
        "INSERT INTO de_words (de_word_id, lemma, lemma_lower, in_odenet, audio, enrichment_status) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (100, "Liebe", "liebe", 1, "https://upload.wikimedia.org/wikipedia/commons/b/b1/De-liebe.ogg", "done"),
            (101, "Hand", "hand", 1, "https://upload.wikimedia.org/wikipedia/commons/7/77/De-Hand.ogg", "done"),
            (102, "Zuneigung", "zuneigung", 1, None, "done"),
            (103, "Fernweh", "fernweh", 0, None, "prelinked"),  # non-OdeNet kept!
            (104, "Unbenutzt", "unbenutzt", 1, None, "pending"),  # unenriched -> dropped!
        ],
    )

    conn.executemany(
        "INSERT INTO de_synsets (odenet_id, wn_synset_id, pos, de_definition, ti_definition, en_description, de_synonyms_json, antonym_odenet_ids_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("odenet-1-n", 107558676, "n", "ein starkes Gefühl der Zuneigung", "ሓያል ፍቕሪ", None, json.dumps(["Liebe", "Zuneigung"]), json.dumps(["odenet-2-n"])),
            ("odenet-2-n", 107559999, "n", "heftige Abneigung", "ጽልኢ", None, json.dumps(["Hass", "Abneigung"]), json.dumps(["odenet-1-n"])),
            ("odenet-3-n", 105564590, "n", "oberes Ende des Arms", "ኢድ", None, json.dumps(["Hand"]), None),
            ("odenet-99-n", None, "n", "Sehnsucht nach fernen Ländern", "ናፍቖት ርሑቕ ሃገራት", None, json.dumps(["Fernweh"]), None),
        ],
    )

    conn.executemany(
        "INSERT INTO de_senses (de_word_id, odenet_id, wn_synset_id, pos, sense_rank) VALUES (?, ?, ?, ?, ?)",
        [
            (100, "odenet-1-n", 107558676, "n", 1),
            (101, "odenet-3-n", 105564590, "n", 1),
        ],
    )

    conn.executemany(
        "INSERT INTO de_sense_translations (de_word_id, odenet_id, wn_synset_id, ti_word_id, source, rank_id) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (100, "odenet-1-n", 107558676, 10, "prelinked", 1),
            (101, "odenet-3-n", 105564590, 13, "existing", 1),
            (102, "odenet-1-n", 107558676, 10, "prelinked", 2),
            (103, "odenet-99-n", None, 10, "prelinked", 1),
        ],
    )

    conn.executemany(
        "INSERT INTO de_examples (odenet_id, wn_synset_id, de_sentence, ti_sentence, example_source, match_flag) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("odenet-1-n", 107558676, "ihre Liebe zur Musik", "ንሙዚቃ ዘለዋ ፍቕሪ", "odenet", None),
            ("odenet-1-n", 107558676, "eine tiefe Liebe", "ዓሚቝ ፍቕሪ", "gemini", "der"),
        ],
    )

    # Spelling variant & inflection redirects
    conn.execute(
        "INSERT INTO ti_spelling_variants (variant_word, canonical_ti_word_id, rules_triggered) VALUES (?, ?, ?)",
        ("ፍቝድ", 15, "labiovelar"),
    )
    conn.execute(
        "INSERT INTO ti_inflections (surface_word, frequency, rank_id, pos, root_code, stem_word, stem_ti_word_id, features_json, explanation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("እነፍርዮም", 13, 0, 2, "frw", "ኣፍረየ", 14, "{}", "1pl imperfective"),
    )

    conn.commit()
    conn.close()


@pytest.fixture()
def compiled_db(tmp_path: Path) -> Path:
    src_db = tmp_path / "src.db"
    out_db = tmp_path / "dictionary.db"
    _build_synthetic_source_db(src_db)
    build_bundle(src_db, out_db)
    return out_db


def _make_settings(db_path: Path, recaptcha_site_key: str | None = None, recaptcha_secret_key: str | None = None) -> Settings:
    return Settings(
        use_sqlite=True,
        sqlite_path=db_path,
        allowed_origins=["*"],
        recaptcha_site_key=recaptcha_site_key,
        recaptcha_secret_key=recaptcha_secret_key,
        recaptcha_min_score=0.5,
        session_secret="test-secret-key-for-hmac",
        session_ttl_seconds=7200,
        rate_window_seconds=600,
        unverified_limit_per_window=2,
        verified_limit_per_window=50,
        abuser_log_interval_seconds=600,
        adsense_client_id="ca-pub-5886573145006031",
        adsense_slot_id="9444906304",
    )


def test_is_clean_ti_word_and_etl_rules(compiled_db: Path) -> None:
    assert is_clean_ti_word("ፍቕሪ") is True
    assert is_clean_ti_word("ተሰማምpart") is False
    assert is_clean_ti_word("") is False

    store = SqliteDictionaryStore(compiled_db)
    store.open()
    try:
        # Excluded unenriched / non-WordNet / unmapped / dirty words
        assert store.get_entry_raw("en", "nonwn") is None
        assert store.get_entry_raw("en", "unenriched") is None
        assert store.get_entry_raw("de", "unbenutzt") is None
        assert store.get_entry_raw("ti", "unmappedti") is None
        assert store.get_entry_raw("ti", "ተሰማምpart") is None

        # Kept non-OdeNet DE word with translations
        fernweh = store.get_entry_raw("de", "fernweh")
        assert fernweh is not None
        assert len(fernweh["senses"]) == 1

        # Shared synset capped at 4 EN examples, deduplicated, clean TI synonyms
        love = store.get_entry_raw("en", "love")
        assert love is not None
        assert love["audio"] == "https://www.tigrinyadictionary.com/en_mp3/l/love_us_1.mp3"
        liebe = store.get_entry_raw("de", "liebe")
        assert liebe is not None
        assert liebe["audio"] == "https://www.tigrinyatranslate.com/static/audio/b/b1/De-liebe.mp3"
        fiqri = store.get_entry_raw("ti", "ፍቕሪ")
        assert fiqri is not None
        assert fiqri["audio"] == "https://www.geezexperience.com/sound/2/1002.mp3"
        first_sid = love["senses"][0][0]
        senses = store.get_senses_raw([first_sid])
        sc = senses[first_sid]
        en_exs = [e for e in sc["ex"] if e["l"] == "en"]
        assert len(en_exs) == 4
        assert len({e["ti"] for e in en_exs if e["ti"]}) == len(en_exs)
        assert "ተሰማምpart" not in sc["syn"].get("ti", [])
        assert "hatred" in sc["ant"].get("en", [])
        assert "Hass" in sc["ant"].get("de", [])
        assert "ጽልኢ" in sc["ant"].get("ti", [])
    finally:
        store.close()


def test_search_suggest_routing_and_strict_pair_filtering(compiled_db: Path) -> None:
    cfg = _make_settings(compiled_db)
    app = create_app(cfg, security=SecurityManager(cfg, dns_verifier=lambda _ip: False))

    with TestClient(app) as client:
        # 1. Suggest multi-language ranking
        s_resp = client.get("/api/suggest?q=lov&dir=auto")
        assert s_resp.status_code == 200
        items = s_resp.json()["items"]
        assert items[0]["word"] == "love"
        assert items[0]["targetDir"] == "en/ti"

        s_var = client.get(f"/api/suggest?q={quote('ፍቝ')}&dir=auto")
        assert s_var.status_code == 200
        v_items = s_var.json()["items"]
        assert any(i["word"] == "ፍቝድ" and i["targetWord"] == "ፍቑድ" and i["kind"] == "variant" for i in v_items)

        # 2. Home search form redirect: dir=auto EN before DE tie-breaker
        r_auto_hand = client.get("/?dir=auto&q=hand", follow_redirects=False)
        assert r_auto_hand.status_code == 302
        assert r_auto_hand.headers["location"] == "/en/ti/hand"

        r_auto_ti = client.get(f"/?dir=auto&q={quote('ፍቕሪ')}", follow_redirects=False)
        assert r_auto_ti.status_code == 302
        assert r_auto_ti.headers["location"] == f"/ti/en/{quote('ፍቕሪ')}"

        # 3. Single-lang shortcut redirects
        assert client.get("/en/love", follow_redirects=False).headers["location"] == "/en/ti/love"
        assert client.get("/de/Liebe", follow_redirects=False).headers["location"] == "/de/ti/Liebe"
        assert client.get(f"/ti/{quote('ፍቕሪ')}", follow_redirects=False).headers["location"] == f"/ti/en/{quote('ፍቕሪ')}"

        # 4. EN/TI lookup: strict visibility (no German!) + 6-sense pagination + 1 ad strictly between senses
        r_en = client.get("/en/ti/love")
        assert r_en.status_code == 200
        html_en = r_en.text
        assert "a strong positive emotion of regard and affection" in html_en
        assert '<span class="underline text-secondary">love</span>' in html_en
        assert '<span class="underline text-secondary font-medium">ፍቕሮም</span>' in html_en
        assert "Show 6 more (6 of 8 shown)" in html_en
        assert "/en/ti/love?limit=12#sense-6" in html_en
        assert html_en.count('class="adsbygoogle"') == 3
        assert (
            html_en.index('id="sense-2"')
            < html_en.index('id="sense-ad-slot-2"')
            < html_en.index('id="sense-3"')
            < html_en.index('id="sense-4"')
            < html_en.index('id="sense-ad-slot-4"')
            < html_en.index('id="sense-5"')
            < html_en.index('id="sense-6"')
            < html_en.index('id="sense-ad-slot-6"')
        )
        assert "Zuneigung" not in html_en
        assert "ihre Liebe zur Musik" not in html_en
        assert "Hass" not in html_en
        # Queried word 'love' and direct translation 'ፍቕሪ' excluded from synonyms
        assert "passion" in html_en
        # Antonyms split into destination (TI) list first, then source (EN) list, inline without language badge or boxes
        assert ">#1<" not in html_en
        assert html_en.count('aria-label="Antonyms"') == 2
        assert html_en.index("ጽልኢ") < html_en.index("hatred")
        assert '<span class="font-mono text-xs text-wf-muted">TI</span>' not in html_en
        assert '<span class="font-mono text-xs text-wf-muted">EN</span>' not in html_en
        assert 'class="font-body text-body-md text-on-surface-variant hover:text-secondary no-underline transition-colors duration-state-change">ጽልኢ</a>' in html_en
        assert 'class="font-body text-body-md text-on-surface-variant hover:text-secondary no-underline transition-colors duration-state-change">passion</a>' in html_en

        # 5. Ambiguous Latin word 'hand' (1 sense) shows Also in Deutsch banner and AdSense slot after #sense-1
        r_hand = client.get("/en/ti/hand")
        assert r_hand.status_code == 200
        assert "Also in Deutsch" in r_hand.text
        assert "/de/ti/hand" in r_hand.text
        assert r_hand.text.count('class="adsbygoogle"') == 1
        assert r_hand.text.index('id="sense-1"') < r_hand.text.index('id="sense-ad-slot-1"')


def test_strict_visibility_de_ti_and_ti_de_bridge_and_redirects(compiled_db: Path) -> None:
    cfg = _make_settings(compiled_db)
    # Use verified Googlebot DNS stub so we can make multiple lookups in one test
    sec = SecurityManager(cfg, dns_verifier=lambda ip: ip == "66.249.66.1")
    app = create_app(cfg, security=sec)
    headers = {"x-forwarded-for": "66.249.66.1", "user-agent": "Googlebot/2.1"}

    with TestClient(app) as client:
        # /de/ti/Liebe: German + Tigrinya ONLY, no English
        r_de = client.get("/de/ti/Liebe", headers=headers)
        assert r_de.status_code == 200
        assert "ein starkes Gefühl der Zuneigung" in r_de.text
        assert 'ihre <span class="underline text-secondary">Liebe</span> zur Musik' in r_de.text
        assert "a strong positive emotion" not in r_de.text
        assert "their love for their country" not in r_de.text

        # /ti/de/ፍቕሪ: Tigrinya + German, NO English sentences (def or examples), EN synonyms on 2nd + line
        r_tide = client.get(f"/ti/de/{quote('ፍቕሪ')}", headers=headers)
        assert r_tide.status_code == 200
        assert "ሓያል ኣወንታዊ ስምዒት ፍቕሪ" in r_tide.text
        assert "ein starkes Gefühl der Zuneigung" in r_tide.text
        assert "a strong positive emotion of regard and affection" not in r_tide.text  # No EN definition sentence
        assert 'ihre <span class="underline text-secondary">Liebe</span> zur Musik' in r_tide.text
        assert "their love for their country" not in r_tide.text  # No EN examples
        assert "Synonyms:" not in r_tide.text
        assert "passion" in r_tide.text  # EN synonym shown inline after TI group with green + icon
        assert "affection" in r_tide.text
        assert "ሓልዮት" in r_tide.text  # TI source synonym inline link
        assert "Zuneigung" in r_tide.text  # DE destination word merged into pill row
        assert r_tide.text.index('aria-label="Synonyms"') < r_tide.text.index("ሓልዮት") < r_tide.text.index('aria-label="English synonyms"') < r_tide.text.index("passion")

        # /ti/en/ፍቕሪ: Tigrinya + English ONLY, no German
        r_tien = client.get(f"/ti/en/{quote('ፍቕሪ')}", headers=headers)
        assert r_tien.status_code == 200
        assert 'their <span class="underline text-secondary">love</span> for their country' in r_tien.text
        assert "ihre Liebe zur Musik" not in r_tien.text
        assert "Zuneigung" not in r_tien.text

        # Spelling variant redirect: ፍቝድ -> ፍቑድ
        r_var = client.get(f"/ti/en/{quote('ፍቝድ')}", headers=headers)
        assert r_var.status_code == 200
        assert "ፍቑድ" in r_var.text
        assert f'<link rel="canonical" href="/ti/en/{quote("ፍቑድ")}"' in r_var.text

        # On-the-fly normalized query: ትርጕም-ኣልቦ -> ትርጉም ኣልቦ
        r_norm = client.get(f"/ti/en/{quote('ትርጕም-ኣልቦ')}", headers=headers)
        assert r_norm.status_code == 200
        assert "ትርጉም ኣልቦ" in r_norm.text

        # Inflected verb redirect: እነፍርዮም -> ኣፍረየ
        r_inf = client.get(f"/ti/en/{quote('እነፍርዮም')}", headers=headers)
        assert r_inf.status_code == 200
        assert "ኣፍረየ" in r_inf.text

        # True not found word -> 404 lookup page
        r_404 = client.get("/en/ti/notarealword", headers=headers)
        assert r_404.status_code == 404
        assert "Word not found" in r_404.text

        # Unsupported page routes forward to main page `/` instead of JSON {"detail": "Not Found"}
        for bad_path in ("/unsupported", "/fr/ti/bonjour", "/en/", "/en/ti/"):
            r_redir = client.get(bad_path, follow_redirects=False)
            assert r_redir.status_code == 302, f"Expected 302 for {bad_path}, got {r_redir.status_code}"
            assert r_redir.headers["location"] == "/"

        for bad_path in ("/en", "/unsupported/nested/page"):
            r_followed = client.get(bad_path, follow_redirects=True)
            assert r_followed.status_code == 200
            assert str(r_followed.url).endswith("/")
            assert "Explore Sample Entries" in r_followed.text
            assert '"Not Found"' not in r_followed.text

        # Missing API/image paths keep 404 JSON instead of returning HTML
        assert client.get("/api/nonexistent").status_code == 404
        assert client.get("/img/nonexistent.png").status_code == 404


def test_security_rate_limits_googlebot_captcha_and_abuser_logging(compiled_db: Path, caplog: pytest.LogCaptureFixture) -> None:
    clock = [1000.0]
    cfg = _make_settings(compiled_db)
    sec = SecurityManager(cfg, dns_verifier=lambda ip: ip == "66.249.66.1", now_fn=lambda: clock[0])
    app = create_app(cfg, security=sec)

    with TestClient(app) as client:
        # 1. Bare GET / is always allowed without rate limit
        for _ in range(10):
            assert client.get("/", headers={"x-forwarded-for": "198.51.100.1"}).status_code == 200

        # 2. Blocked scraper UAs get 410 Gone (never CDN-cacheable!) and appear in robots.txt
        for bot_ua in ("AhrefsBot/7.0", "meta-externalagent/1.1", "meta-externalads/1.0", "meta-webindexer/1.1"):
            bad = client.get("/en/ti/love", headers={"x-forwarded-for": "198.51.100.2", "user-agent": bot_ua})
            assert bad.status_code == 410
            assert "no-store" in (bad.headers.get("cache-control") or "").lower()
        robots_txt = client.get("/robots.txt").text
        assert "User-agent: meta-externalagent\nDisallow: /" in robots_txt
        assert "User-agent: meta-externalads\nDisallow: /" in robots_txt
        assert "User-agent: meta-webindexer\nDisallow: /" in robots_txt

        # 3. Unverified human gets 2 lookups, 3rd returns 429 challenge page and logs X-Forwarded-For
        human_hdrs = {"x-forwarded-for": "203.0.113.10, 66.249.82.194", "user-agent": "Mozilla/5.0"}
        assert client.get("/en/ti/love", headers=human_hdrs).status_code == 200
        assert client.get("/en/ti/hand", headers=human_hdrs).status_code == 200
        with caplog.at_level(logging.INFO, logger="geez.security"):
            caplog.clear()
            chal = client.get("/en/ti/love?limit=6", headers={**human_hdrs, "host": "geez-customer-api-xyz.a.run.app"})
            assert chal.status_code == 429
            assert "Verification Required" in chal.text
            abuser_recs = [json.loads(r.message) for r in caplog.records if "abuser_detected" in r.message]
            blocked_recs = [json.loads(r.message) for r in caplog.records if "lookup_blocked" in r.message]
            assert abuser_recs and abuser_recs[0]["ip"] == "203.0.113.10"
            assert abuser_recs[0]["xff"] == "203.0.113.10, 66.249.82.194"
            assert blocked_recs and blocked_recs[0]["xff"] == "203.0.113.10, 66.249.82.194"
            # 4th request still emits lookup_blocked with xff even while abuser_detected is throttled
            caplog.clear()
            assert client.get("/en/ti/love", headers=human_hdrs).status_code == 429
            assert not any("abuser_detected" in r.message for r in caplog.records)
            blocked_recs_2 = [json.loads(r.message) for r in caplog.records if "lookup_blocked" in r.message]
            assert blocked_recs_2 and blocked_recs_2[0]["xff"] == "203.0.113.10, 66.249.82.194"

        # Ensure challenge page redirect stays root-relative (never leaks Cloud Run .run.app host)
        cfg_recap = _make_settings(
            compiled_db,
            recaptcha_site_key="test-site-key",
            recaptcha_secret_key="test-secret-key",
        )
        sec_recap = SecurityManager(cfg_recap, dns_verifier=lambda _ip: False, now_fn=lambda: clock[0])
        app_recap = create_app(cfg_recap, security=sec_recap)
        with TestClient(app_recap) as recap_client:
            assert recap_client.get("/en/ti/love", headers=human_hdrs).status_code == 200
            assert recap_client.get("/en/ti/hand", headers=human_hdrs).status_code == 200
            chal_recap = recap_client.get(
                "/en/ti/love?limit=12",
                headers={**human_hdrs, "host": "geez-customer-api-xyz.a.run.app"},
            )
            assert chal_recap.status_code == 429
            assert '"/en/ti/love?limit=12"' in chal_recap.text
            assert "geez-customer-api-xyz.a.run.app" not in chal_recap.text

        # 4. Session verify mints __session cookie (preserved by Firebase Hosting) and raises allowance to 50
        v_resp = client.post("/api/v1/session/verify", json={"token": "dev"}, headers=human_hdrs)
        assert v_resp.status_code == 200
        assert SESSION_COOKIE_NAME == "__session"
        assert SESSION_COOKIE_NAME in v_resp.cookies
        assert v_resp.headers.get("cache-control") == "private, no-store"
        assert client.get("/api/v1/lookup?dir=en/ti&term=love", headers=human_hdrs).status_code == 200

        # 5. Verified *.google.com / *.googlebot.com IP bypasses rate limits & captcha regardless of UA
        for ua in ("GoogleOther", "Google-Read-Aloud", "Mozilla/5.0", "Googlebot/2.1"):
            r_g = client.get("/en/ti/love", headers={"x-forwarded-for": "66.249.66.1", "user-agent": ua})
            assert r_g.status_code == 200

        # 6. Negative DNS cache expires in 60s (so transient Cloud Run DNS hiccups recover quickly)
        dns_ok = [False]
        sec_flaky = SecurityManager(cfg, dns_verifier=lambda _ip: dns_ok[0], now_fn=lambda: clock[0])
        app_flaky = create_app(cfg, security=sec_flaky)
        with TestClient(app_flaky) as flaky_client:
            hdrs_proxy = {"x-forwarded-for": "66.249.93.38", "user-agent": "Mozilla/5.0"}
            assert flaky_client.get("/en/ti/love", headers=hdrs_proxy).status_code == 200
            assert flaky_client.get("/en/ti/hand", headers=hdrs_proxy).status_code == 200
            assert flaky_client.get("/en/ti/love", headers=hdrs_proxy).status_code == 429
            dns_ok[0] = True
            clock[0] += 61.0
            assert flaky_client.get("/en/ti/love", headers=hdrs_proxy).status_code == 200


def test_google_proxy_ips_never_get_429_under_prod_recaptcha(compiled_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate real Google proxy/crawler IPs behind Firebase Hosting with reCAPTCHA enabled (limit=2)."""
    import socket
    from app.security import verify_google_dns_sync

    google_ptrs = {
        "66.249.93.38": "google-proxy-66-249-93-38.google.com",
        "66.249.93.132": "google-proxy-66-249-93-132.google.com",
        "74.125.209.201": "google-proxy-74-125-209-201.google.com",
        "74.125.212.142": "google-proxy-74-125-212-142.google.com",
        "66.249.93.225": "google-proxy-66-249-93-225.google.com",
    }
    ptr_to_ip = {host: ip for ip, host in google_ptrs.items()}

    def _fake_gethostbyaddr(ip: str):
        if ip in google_ptrs:
            return (google_ptrs[ip], [], [ip])
        raise socket.herror(1, "Unknown host")

    def _fake_getaddrinfo(host: str, *_args, **_kwargs):
        ip = ptr_to_ip.get(host.rstrip("."))
        if ip:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]
        raise socket.gaierror(2, "Name or service not known")

    monkeypatch.setattr(socket, "gethostbyaddr", _fake_gethostbyaddr)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)

    cfg = _make_settings(
        compiled_db,
        recaptcha_site_key="prod-site-key",
        recaptcha_secret_key="prod-secret-key",
    )
    assert cfg.unverified_limit_per_window == 2
    app = create_app(cfg, security=SecurityManager(cfg, dns_verifier=verify_google_dns_sync))
    uas = ("Googlebot/2.1", "GoogleOther", "Google-Read-Aloud", "APIs-Google", "Mozilla/5.0")

    with TestClient(app) as client:
        for ip in google_ptrs:
            for idx, ua in enumerate(uas):
                resp = client.get(
                    "/en/ti/love",
                    headers={
                        "x-forwarded-for": f"{ip}, 10.0.0.1",
                        "user-agent": ua,
                        "host": "geez-customer-api-uc.a.run.app",
                    },
                )
                assert resp.status_code == 200, f"IP {ip} UA={ua!r} req#{idx+1} got {resp.status_code}"
                assert "Verification Required" not in resp.text

        # Control: non-Google IP still gets 429 on 3rd request
        non_google_hdrs = {"x-forwarded-for": "198.51.100.99, 10.0.0.1", "user-agent": "Mozilla/5.0"}
        assert client.get("/en/ti/love", headers=non_google_hdrs).status_code == 200
        assert client.get("/en/ti/hand", headers=non_google_hdrs).status_code == 200
        assert client.get("/en/ti/love", headers=non_google_hdrs).status_code == 429


def test_firebase_hosting_proxy_cookie_stripping_and_429_recovery(compiled_db: Path) -> None:
    """Simulate Firebase Hosting stripping every cookie except `__session` and rewriting Host to .a.run.app."""
    clock = [2000.0]
    cfg = _make_settings(
        compiled_db,
        recaptcha_site_key="test-site-key",
        recaptcha_secret_key="test-secret-key",
    )
    sec = SecurityManager(cfg, dns_verifier=lambda _ip: False, now_fn=lambda: clock[0])

    # Mock Google reCAPTCHA siteverify endpoint so full /api/v1/session/verify runs end-to-end
    def _recaptcha_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://www.google.com/recaptcha/api/siteverify"
        return httpx.Response(200, json={"success": True, "score": 0.9})

    app = create_app(cfg, security=sec)
    browser_jar: Dict[str, str] = {"other_cookie": "ignored"}

    def _via_firebase_proxy(client: TestClient, method: str, path: str, **kwargs):
        # Firebase Hosting strips all cookies except `__session` and rewrites Host to Cloud Run
        proxied_cookies = (
            {"__session": browser_jar["__session"]} if "__session" in browser_jar else {}
        )
        headers = {
            "x-forwarded-for": "198.51.100.42, 10.0.0.1",
            "x-forwarded-proto": "https",
            "host": "geez-customer-api-uc.a.run.app",
            "user-agent": "Mozilla/5.0",
        }
        client.cookies.clear()
        for k, v in proxied_cookies.items():
            client.cookies.set(k, v)
        resp = client.request(method, path, headers=headers, **kwargs)
        for k, v in resp.cookies.items():
            browser_jar[k] = v
        return resp

    with TestClient(app) as client:
        sec._http_client = httpx.AsyncClient(transport=httpx.MockTransport(_recaptcha_handler))
        # Lookups #1 and #2 succeed without session cookie and without eager reCAPTCHA calls
        r1 = _via_firebase_proxy(client, "GET", "/en/ti/love")
        assert r1.status_code == 200
        assert "/api/v1/session/verify" not in r1.text
        assert "recaptcha/api.js" not in r1.text

        r2 = _via_firebase_proxy(client, "GET", "/en/ti/hand")
        assert r2.status_code == 200

        # Lookup #3 without verifying triggers 429 challenge with root-relative return URL and reCAPTCHA
        r3 = _via_firebase_proxy(client, "GET", "/en/ti/love?limit=12")
        assert r3.status_code == 429
        assert "/api/v1/session/verify" in r3.text
        assert '"/en/ti/love?limit=12"' in r3.text
        assert "geez-customer-api-uc.a.run.app" not in r3.text

        # Challenge submits reCAPTCHA token to /api/v1/session/verify -> sets Secure HttpOnly `__session`
        v = _via_firebase_proxy(client, "POST", "/api/v1/session/verify", json={"token": "tok-123"})
        assert v.status_code == 200
        assert "__session" in browser_jar
        set_cookie_hdr = v.headers.get("set-cookie", "").lower()
        assert "__session=" in set_cookie_hdr
        assert "httponly" in set_cookie_hdr
        assert "secure" in set_cookie_hdr

        # Subsequent lookups through the Firebase proxy (only `__session` survives) all return 200 OK
        for path in [
            "/en/ti/love?limit=12",
            "/de/ti/Liebe",
            f"/ti/en/{quote('ፍቕሪ')}",
            f"/ti/de/{quote('ፍቕሪ')}",
            "/api/v1/lookup?dir=en/ti&term=love",
        ]:
            ok = _via_firebase_proxy(client, "GET", path)
            assert ok.status_code == 200, f"Expected 200 on {path}, got {ok.status_code}"


def test_header_parity_between_static_ui_and_ssr_backend(compiled_db: Path, tmp_path: Path) -> None:
    static_out = tmp_path / "ui_public"
    build_static_frontend(
        templates_dir=API_DIR / "app" / "templates",
        css_src=API_DIR / "app" / "static" / "styles.css",
        out_dir=static_out,
    )

    # Static pages spec: index.html MUST NOT exist in public/
    assert not (static_out / "index.html").exists()

    about_html = (static_out / "about.html").read_text(encoding="utf-8")
    privacy_html = (static_out / "privacy.html").read_text(encoding="utf-8")
    assert 'href="/about" class="hover:text-on-primary no-underline transition-colors duration-state-change active text-on-primary font-semibold" aria-current="page"' in about_html
    assert 'href="/privacy" class="hover:text-on-primary no-underline transition-colors duration-state-change active text-on-primary font-semibold" aria-current="page"' in privacy_html

    cfg = _make_settings(compiled_db)
    app = create_app(cfg)
    with TestClient(app) as client:
        ssr_home = client.get("/").text
        assert '/img/logom.png' in ssr_home
        assert '/img/favicon.ico' in ssr_home
        assert client.get("/img/logom.png").status_code == 200
        assert client.get("/img/favicon.ico").status_code == 200
        assert client.get("/favicon.ico").status_code == 200
        assert "Abyssinica+SIL" in ssr_home
        assert "Abyssinica+SIL" in about_html
        css_resp = client.get("/styles.css")
        assert css_resp.status_code == 200
        assert "Abyssinica SIL" in css_resp.text
        assert "abyssinica-sil-regular" in css_resp.text
        assert re.search(r'href="/styles\.css\?v=[0-9a-f]{8}"', ssr_home)
        assert re.search(r'href="/styles\.css\?v=[0-9a-f]{8}"', about_html)

    def _extract_normalized_header(html_str: str) -> str:
        m = re.search(r"<header\b.*?</header>", html_str, flags=re.DOTALL)
        assert m is not None, "Missing <header> element"
        hdr = m.group(0)
        # Normalize active link attribute/classes for structural comparison
        hdr = re.sub(r'\s*aria-current="page"', "", hdr)
        hdr = hdr.replace(" active text-on-primary font-semibold", "")
        hdr = hdr.replace(" text-on-primary font-semibold", " text-on-dark-muted hover:text-on-primary")
        return re.sub(r"\s+", " ", hdr).strip()

    ssr_hdr = _extract_normalized_header(ssr_home)
    assert _extract_normalized_header(about_html) == ssr_hdr
    assert _extract_normalized_header(privacy_html) == ssr_hdr

    # Verify committed ui/public/about.html and ui/public/privacy.html if built
    real_about = ROOT_DIR / "ui" / "public" / "about.html"
    real_privacy = ROOT_DIR / "ui" / "public" / "privacy.html"
    if real_about.exists() and real_privacy.exists():
        assert not (ROOT_DIR / "ui" / "public" / "index.html").exists()
        assert _extract_normalized_header(real_about.read_text(encoding="utf-8")) == ssr_hdr
        assert _extract_normalized_header(real_privacy.read_text(encoding="utf-8")) == ssr_hdr


def test_real_dictionary_bundle_smoke() -> None:
    real_db = API_DIR / "data" / "dictionary.db"
    if not real_db.exists():
        pytest.skip("Real compiled api/data/dictionary.db not present")

    cfg = _make_settings(real_db)
    cache = DictionaryCache(cfg)
    store = SqliteDictionaryStore(real_db)
    store.open()
    try:
        cache._sqlite_store = store
        love = cache.lookup("en", "ti", "love", limit=6)
        assert love["found"] is True
        assert love["totalSenses"] >= 6
        assert len(love["senses"]) == 6

        liebe = cache.lookup("de", "ti", "Liebe", limit=6)
        assert liebe["found"] is True
        assert liebe["senses"][0]["translations"][0]["word"] == "ፍቕሪ"

        hand_en = cache.lookup("en", "ti", "hand", limit=6)
        assert hand_en["found"] is True
        assert hand_en["audioUrl"] == "https://www.tigrinyadictionary.com/en_mp3/h/hand_us_1.mp3"
        assert any(a["lang"] == "de" for a in hand_en["alsoIn"])

        fiqri_ti_en = cache.lookup("ti", "en", "ፍቕሪ", limit=6)
        assert fiqri_ti_en["found"] is True
        assert fiqri_ti_en["audioUrl"] == "https://www.geezexperience.com/sound/2/1002.mp3"
        assert fiqri_ti_en["senses"][0]["translations"][0]["word"] == "love"

        fiqri_ti_de = cache.lookup("ti", "de", "ፍቕሪ", limit=6)
        assert fiqri_ti_de["found"] is True
        assert fiqri_ti_de["senses"][0]["bridgeDef"] is None
        for s in fiqri_ti_de["senses"]:
            assert len(s["translations"]) <= 8
            assert len(s["srcSynonyms"]) <= 8
            assert len(s["enSynonyms"]) <= 5
            assert all(ex["lang"] == "de" for ex in s["examples"])

        liebe_de_ti = cache.lookup("de", "ti", "Liebe", limit=6)
        assert liebe_de_ti["found"] is True
        for s in liebe_de_ti["senses"]:
            assert s["bridgeDef"] is None
            assert len(s["translations"]) <= 8
            assert len(s["srcSynonyms"]) <= 8
            assert len(s["enSynonyms"]) <= 5
            assert all(ex["lang"] == "de" for ex in s["examples"])

        var = cache.lookup("ti", "en", "ፍቝድ", limit=6)
        assert var["found"] is True
        assert var["canonicalWord"] == "ፍቑድ"
        assert var["redirectedFrom"] is not None

        inf = cache.lookup("ti", "en", "እነፍርዮም", limit=6)
        assert inf["found"] is True
        assert inf["canonicalWord"] == "ኣፍረየ"
    finally:
        store.close()


def test_gcs_db_uri_parsing_and_startup_download(compiled_db: Path, tmp_path: Path) -> None:
    bucket, obj = parse_gcs_uri("gs://geezexperience/web_db/dictionary.db")
    assert bucket == "geezexperience"
    assert obj == "web_db/dictionary.db"
    assert (
        build_gcs_media_url("gs://geezexperience/web_db/dictionary.db")
        == "https://storage.googleapis.com/storage/v1/b/geezexperience/o/web_db%2Fdictionary.db?alt=media"
    )

    with pytest.raises(ValueError):
        parse_gcs_uri("https://example.com/db.sqlite")

    db_bytes = compiled_db.read_bytes()
    target_path = tmp_path / "runtime" / "dictionary.db"
    seen_auth: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if "metadata.google.internal" in str(request.url):
            return httpx.Response(200, json={"access_token": "fake-gcp-token"})
        seen_auth.append(request.headers.get("authorization", ""))
        return httpx.Response(200, content=db_bytes)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
            ok = await ensure_sqlite_db(
                target_path,
                "gs://geezexperience/web_db/dictionary.db",
                http_client=client,
            )
            assert ok is True
            assert target_path.exists()
            assert not target_path.with_name("dictionary.db.tmp").exists()
            assert seen_auth == ["Bearer fake-gcp-token"]

            # Second call is a no-op because file already exists locally
            ok2 = await ensure_sqlite_db(
                target_path,
                "gs://geezexperience/web_db/dictionary.db",
                http_client=client,
            )
            assert ok2 is True
            assert len(seen_auth) == 1

        # Verify DictionaryCache.startup opens downloaded DB cleanly
        cfg = _make_settings(target_path)
        cache = DictionaryCache(cfg)
        await cache.startup()
        try:
            res = cache.lookup("en", "ti", "love", limit=6)
            assert res["found"] is True
        finally:
            await cache.shutdown()

    asyncio.run(_run())


def test_local_dev_unverified_limit_defaults_higher_without_recaptcha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RECAPTCHA_SITE_KEY", raising=False)
    monkeypatch.delenv("RECAPTCHA_SECRET_KEY", raising=False)
    monkeypatch.delenv("UNVERIFIED_LIMIT_PER_WINDOW", raising=False)
    monkeypatch.delenv("SESSION_TTL_SECONDS", raising=False)
    assert get_settings().unverified_limit_per_window == 50

    monkeypatch.setenv("RECAPTCHA_SITE_KEY", "site-key")
    monkeypatch.setenv("RECAPTCHA_SECRET_KEY", "secret-key")
    cfg = get_settings()
    assert cfg.unverified_limit_per_window == 5
    assert cfg.session_ttl_seconds == 86400
    assert cfg.verify_limit_per_window == 3
    assert cfg.captcha_fail_cooldown_seconds == 1800


def test_en_ti_love_ssr_matches_style_layout() -> None:
    real_db = API_DIR / "data" / "dictionary.db"
    if not real_db.exists():
        pytest.skip("Real compiled api/data/dictionary.db not present")

    cfg = _make_settings(real_db)
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/en/ti/love")
        assert resp.status_code == 200
        html = resp.text

        # Stitch Design System palette, typography, and hero band
        assert "Plus+Jakarta+Sans" in html
        assert "Instrument+Serif" in html
        assert "JetBrains+Mono" in html
        assert "Material+Symbols+Outlined" in html
        assert "bg-surface text-on-surface font-body antialiased" in html
        assert "from-primary via-primary-container to-secondary text-on-primary" in html
        assert ">Tigrinya<" in html
        assert "dictionary, thesaurus and translation." in html

        # Core structural IDs and sections matching Stitch desktop + mobile templates
        for marker in (
            'id="mobile-menu-toggle"',
            'id="mobile-nav-dropdown"',
            'id="search-form"',
            'id="entry-headword"',
            'id="listen-btn"',
            'id="font-dec-btn"',
            'id="font-inc-btn"',
            'id="entry-lang-pair"',
            'id="entry-sense-count"',
            'id="sense-cards-container"',
            'id="sense-1"',
            'id="sense-6"',
            'id="discover-more"',
            'id="footer"',
            "Discover more",
        ):
            assert marker in html

        # Top-right EN / DE ↔ TI badge removed; mobile hides hero title when word populated
        assert "EN / DE ↔ TI" not in html
        assert "hidden sm:block text-balance" in html

        # Home page uses 3 example words (welcome, መርሓባ, willkommen)
        home_html = client.get("/").text
        assert "/en/ti/welcome" in home_html
        assert "/ti/en/%E1%88%98%E1%88%AD%E1%88%93%E1%89%A3" in home_html
        assert "/de/ti/willkommen" in home_html
        assert '<h1 class="text-balance">' in home_html

        # 6 sense cards initially rendered + AdSense after every 2 senses (#2, #4, #6) + Show 6 more
        assert 'id="sense-7"' not in html
        assert "Show 6 more (6 of " in html
        assert html.count('class="adsbygoogle"') == 3
        assert (
            html.index('id="sense-2"')
            < html.index('id="sense-ad-slot-2"')
            < html.index('id="sense-3"')
            < html.index('id="sense-4"')
            < html.index('id="sense-ad-slot-4"')
            < html.index('id="sense-5"')
            < html.index('id="sense-6"')
            < html.index('id="sense-ad-slot-6"')
        )

    # Senses without example sentences are placed at the back of the sense list
    store = SqliteDictionaryStore(real_db)
    store.open()
    try:
        cache = DictionaryCache(cfg)
        cache._sqlite_store = store
        full_love = cache.lookup("en", "ti", "love", limit=50)
        has_ex_flags = [bool(s["examples"]) for s in full_love["senses"]]
        seen_no_ex = False
        for flag in has_ex_flags:
            if not flag:
                seen_no_ex = True
            else:
                assert not seen_no_ex, f"Sense with example appeared after sense without example: {has_ex_flags}"
    finally:
        store.close()


def test_contact_form_google_smtp_and_spam_protection(compiled_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _make_settings(compiled_db)

    # 1. Mail builder sanitizes CRLF headers and targets biniamg@gmail.com with Reply-To
    mime_msg = _build_contact_message(
        cfg,
        name="Selam\r\nBcc: evil@example.com",
        sender_email="visitor@example.com\n",
        message="Correction for ፍቕሪ",
        client_ip="198.51.100.5",
    )
    assert mime_msg["To"] == "biniamg@gmail.com"
    assert "visitor@example.com" in mime_msg["Reply-To"]
    assert "\r" not in mime_msg["Subject"]
    assert "\n" not in mime_msg["Subject"]
    assert "Correction for ፍቕሪ" in mime_msg.get_content()

    # 2. Unconfigured SMTP raises MailNotConfiguredError and returns 503 on POST /contact
    with pytest.raises(MailNotConfiguredError):
        asyncio.run(
            send_contact_email(
                cfg,
                name="Selam",
                sender_email="visitor@example.com",
                message="Hello",
                client_ip="127.0.0.1",
            )
        )

    app_unconfigured = create_app(cfg)
    with TestClient(app_unconfigured) as client:
        r_503 = client.post(
            "/contact",
            data={"name": "Selam", "email": "visitor@example.com", "message": "Hello"},
        )
        assert r_503.status_code == 503
        assert "not configured" in r_503.text
        assert "visitor@example.com" in r_503.text  # Form preserves input

    # 3. Configured SMTP sends through smtplib.SMTP_SSL
    sent_calls: list[dict] = []

    class _FakeSMTPSSL:
        def __init__(self, host: str, port: int, timeout: int = 15) -> None:
            sent_calls.append({"host": host, "port": port})

        def __enter__(self) -> "_FakeSMTPSSL":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            sent_calls[-1]["login"] = (user, password)

        def send_message(self, msg: object) -> None:
            sent_calls[-1]["msg"] = msg

    import smtplib

    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    monkeypatch.setenv("SMTP_USER", "biniamg@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "abcd-efgh-ijkl-mnop")
    cfg_smtp = get_settings()
    asyncio.run(
        send_contact_email(
            cfg_smtp,
            name="Selam",
            sender_email="visitor@example.com",
            message="Great dictionary!",
            client_ip="198.51.100.5",
        )
    )
    assert len(sent_calls) == 1
    assert sent_calls[0]["host"] == "smtp.gmail.com"
    assert sent_calls[0]["port"] == 465
    assert sent_calls[0]["login"] == ("biniamg@gmail.com", "abcd-efgh-ijkl-mnop")
    assert sent_calls[0]["msg"]["To"] == "biniamg@gmail.com"

    # 4. Route validation, honeypot drop, success delivery, and hourly rate limit
    delivered: list[dict] = []

    async def _fake_sender(
        _cfg: Settings,
        *,
        name: str,
        sender_email: str,
        message: str,
        client_ip: str,
    ) -> None:
        delivered.append(
            {"name": name, "email": sender_email, "message": message, "ip": client_ip}
        )

    app_ok = create_app(cfg, contact_sender=_fake_sender)
    with TestClient(app_ok) as client:
        # Invalid email rejected cleanly with 400 and preserves message
        r_bad = client.post(
            "/contact",
            data={"name": "Selam", "email": "not-an-email", "message": "Keep this text"},
        )
        assert r_bad.status_code == 400
        assert "Keep this text" in r_bad.text
        assert not delivered

        # Honeypot triggered -> silent 200 thank-you without calling mail sender
        r_bot = client.post(
            "/contact",
            data={"name": "Bot", "email": "bot@spam.test", "message": "Buy now", "website": "http://spam"},
        )
        assert r_bot.status_code == 200
        assert "Thank you for your message" in r_bot.text
        assert not delivered

        # Valid submissions succeed up to contact_rate_limit (5), 6th hits 429
        for idx in range(5):
            r_ok = client.post(
                "/contact",
                data={"name": f"User {idx}", "email": "u@example.com", "message": f"Feedback {idx}"},
            )
            assert r_ok.status_code == 200
            assert "Thank you for your message" in r_ok.text
        assert len(delivered) == 5

        r_limit = client.post(
            "/contact",
            data={"name": "User 6", "email": "u@example.com", "message": "One too many"},
        )
        assert r_limit.status_code == 429
        assert "Too many messages" in r_limit.text
        assert len(delivered) == 5


def test_captcha_cooldown_and_verify_rate_limit_protect_quota(compiled_db: Path) -> None:
    clock = [3000.0]
    cfg = _make_settings(
        compiled_db,
        recaptcha_site_key="prod-site-key",
        recaptcha_secret_key="prod-secret-key",
    )
    sec = SecurityManager(cfg, dns_verifier=lambda _ip: False, now_fn=lambda: clock[0])
    app = create_app(cfg, security=sec)

    siteverify_calls = [0]
    next_score = [0.1]

    def _recaptcha_handler(request: httpx.Request) -> httpx.Response:
        siteverify_calls[0] += 1
        return httpx.Response(200, json={"success": True, "score": next_score[0]})

    with TestClient(app) as client:
        sec._http_client = httpx.AsyncClient(transport=httpx.MockTransport(_recaptcha_handler))

        # 1. Blocked bot UAs get 410 on /api/v1/session/verify without calling Google siteverify
        for ua in ("Shap-User/0.1.0", "Mozilla/5.0 HeadlessChrome/120.0", "Playwright/1.40"):
            resp = client.post(
                "/api/v1/session/verify",
                json={"token": "bot-tok"},
                headers={"x-forwarded-for": "198.51.100.70", "user-agent": ua},
            )
            assert resp.status_code == 410
        assert siteverify_calls[0] == 0

        # 2. Failed reCAPTCHA puts IP into cooldown so subsequent verify/lookup calls spend 0 siteverify quota
        bot_hdrs = {"x-forwarded-for": "198.51.100.71", "user-agent": "Mozilla/5.0 Chrome/159.0.0.0"}
        fail1 = client.post("/api/v1/session/verify", json={"token": "tok-1"}, headers=bot_hdrs)
        assert fail1.status_code == 403
        assert siteverify_calls[0] == 1

        fail2 = client.post("/api/v1/session/verify", json={"token": "tok-2"}, headers=bot_hdrs)
        assert fail2.status_code == 429
        assert fail2.json()["detail"]["code"] == "CAPTCHA_COOLDOWN"
        assert siteverify_calls[0] == 1

        chal_cooldown = client.get("/en/ti/love", headers=bot_hdrs)
        assert chal_cooldown.status_code == 429
        assert "recaptcha/api.js" not in chal_cooldown.text
        assert "/api/v1/session/verify" not in chal_cooldown.text
        assert "<html" not in chal_cooldown.text.lower()
        assert len(chal_cooldown.text) < 200
        assert siteverify_calls[0] == 1

        # After cooldown expires, IP can attempt verification again
        clock[0] += cfg.captcha_fail_cooldown_seconds + 1.0
        next_score[0] = 0.9
        ok_after = client.post("/api/v1/session/verify", json={"token": "tok-3"}, headers=bot_hdrs)
        assert ok_after.status_code == 200
        assert siteverify_calls[0] == 2

        # 3. Verify endpoint rate-limits cookie-clearing loops after verify_limit_per_window (3)
        loop_hdrs = {"x-forwarded-for": "198.51.100.72", "user-agent": "Mozilla/5.0"}
        for i in range(cfg.verify_limit_per_window):
            r = client.post("/api/v1/session/verify", json={"token": f"ok-{i}"}, headers=loop_hdrs)
            assert r.status_code == 200
        calls_before_limit = siteverify_calls[0]
        r_over = client.post("/api/v1/session/verify", json={"token": "ok-over"}, headers=loop_hdrs)
        assert r_over.status_code == 429
        assert r_over.json()["detail"]["code"] == "VERIFY_RATE_LIMIT"
        assert siteverify_calls[0] == calls_before_limit

        # 4. Exceeding verified_limit_per_window serves lightweight 429 text WITHOUT challenge.html
        heavy_hdrs = {"x-forwarded-for": "198.51.100.73", "user-agent": "Mozilla/5.0"}
        v_heavy = client.post("/api/v1/session/verify", json={"token": "heavy-ok"}, headers=heavy_hdrs)
        assert v_heavy.status_code == 200
        for _ in range(cfg.verified_limit_per_window):
            assert client.get("/en/ti/love", headers=heavy_hdrs).status_code == 200
        chal_heavy = client.get("/en/ti/love", headers=heavy_hdrs)
        assert chal_heavy.status_code == 429
        assert "recaptcha/api.js" not in chal_heavy.text
        assert "/api/v1/session/verify" not in chal_heavy.text
        assert "<html" not in chal_heavy.text.lower()
        assert len(chal_heavy.text) < 200

        # 5. Scraper ignoring challenge.html gets full challenge 3 times, then lightweight 429 text
        client.cookies.clear()
        ignorer_hdrs = {"x-forwarded-for": "203.0.113.74", "user-agent": "Mozilla/5.0"}
        for _ in range(cfg.unverified_limit_per_window):
            assert client.get("/en/ti/love", headers=ignorer_hdrs).status_code == 200
        for _ in range(3):
            c_html = client.get("/en/ti/love", headers=ignorer_hdrs)
            assert c_html.status_code == 429
            assert "Verification Required" in c_html.text
            assert "/api/v1/session/verify" in c_html.text
        c_slim = client.get("/en/ti/love", headers=ignorer_hdrs)
        assert c_slim.status_code == 429
        assert "<html" not in c_slim.text.lower()
        assert len(c_slim.text) < 200


def test_gzip_compression_reduces_html_bandwidth(compiled_db: Path) -> None:
    cfg = _make_settings(compiled_db)
    app = create_app(cfg)
    with TestClient(app) as client:
        r_raw = client.get("/en/ti/love", headers={"accept-encoding": "identity"})
        assert r_raw.status_code == 200
        assert r_raw.headers.get("content-encoding") is None

        r_gz = client.get("/en/ti/love", headers={"accept-encoding": "gzip"})
        assert r_gz.status_code == 200
        assert r_gz.headers.get("content-encoding") == "gzip"
        assert "vary" in r_gz.headers and "accept-encoding" in r_gz.headers["vary"].lower()
        assert int(r_gz.headers["content-length"]) < len(r_raw.content) * 0.45
        assert "love" in r_gz.text




