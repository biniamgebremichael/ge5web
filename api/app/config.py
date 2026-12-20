from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

DEFAULT_SQLITE_PATH = Path(__file__).resolve().parents[1] / "data" / "dictionary.db"


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_csv(value: Optional[str], default: str = "*") -> List[str]:
    raw = value if value is not None else default
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or ["*"]


@dataclass(frozen=True)
class Settings:
    """Runtime configuration loaded from environment variables."""

    use_sqlite: bool
    sqlite_path: Path
    allowed_origins: List[str]

    # Security, Rate Limiting & reCAPTCHA v3
    recaptcha_site_key: Optional[str]
    recaptcha_secret_key: Optional[str]
    recaptcha_min_score: float
    session_secret: str
    session_ttl_seconds: int
    rate_window_seconds: int
    unverified_limit_per_window: int
    verified_limit_per_window: int
    abuser_log_interval_seconds: int

    # AdSense
    adsense_client_id: str
    adsense_slot_id: str

    # Optional GCS SQLite bundle URI (e.g. gs://geezexperience/web_db/dictionary.db)
    gcs_db_uri: Optional[str] = None
    verify_limit_per_window: int = 3
    captcha_fail_cooldown_seconds: int = 1800

    # Contact Form / Google SMTP
    contact_to_email: str = "biniamg@gmail.com"
    contact_from_email: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    contact_rate_limit: int = 5
    contact_rate_window_seconds: int = 3600


def get_settings() -> Settings:
    """Build settings from environment variables."""
    sqlite_path = Path(os.getenv("SQLITE_DB_PATH") or str(DEFAULT_SQLITE_PATH))
    gcs_db_uri = (os.getenv("GCS_DB_URI") or "").strip() or None
    recaptcha_site_key = os.getenv("RECAPTCHA_SITE_KEY") or None
    recaptcha_secret_key = os.getenv("RECAPTCHA_SECRET_KEY") or None
    default_unverified = "5" if (recaptcha_site_key and recaptcha_secret_key) else "50"
    return Settings(
        use_sqlite=_parse_bool(os.getenv("USE_SQLITE"), default=sqlite_path.exists() or bool(gcs_db_uri)),
        sqlite_path=sqlite_path,
        gcs_db_uri=gcs_db_uri,
        allowed_origins=_parse_csv(os.getenv("ALLOWED_ORIGINS"), default="*"),
        recaptcha_site_key=recaptcha_site_key,
        recaptcha_secret_key=recaptcha_secret_key,
        recaptcha_min_score=float(os.getenv("RECAPTCHA_MIN_SCORE", "0.5")),
        session_secret=os.getenv("SESSION_SECRET") or secrets.token_hex(32),
        session_ttl_seconds=int(os.getenv("SESSION_TTL_SECONDS", "86400")),
        rate_window_seconds=int(os.getenv("RATE_WINDOW_SECONDS", "600")),
        unverified_limit_per_window=int(os.getenv("UNVERIFIED_LIMIT_PER_WINDOW", default_unverified)),
        verified_limit_per_window=int(os.getenv("VERIFIED_LIMIT_PER_WINDOW", "50")),
        verify_limit_per_window=int(os.getenv("CAPTCHA_VERIFY_LIMIT_PER_WINDOW", "3")),
        captcha_fail_cooldown_seconds=int(os.getenv("CAPTCHA_FAIL_COOLDOWN_SECONDS", "1800")),
        abuser_log_interval_seconds=int(os.getenv("ABUSER_LOG_INTERVAL_SECONDS", "600")),
        adsense_client_id=os.getenv("ADSENSE_CLIENT_ID", "ca-pub-5886573145006031"),
        adsense_slot_id=os.getenv("ADSENSE_SLOT_ID", "9444906304"),
        contact_to_email=(os.getenv("CONTACT_TO_EMAIL") or "biniamg@gmail.com").strip(),
        contact_from_email=(os.getenv("CONTACT_FROM_EMAIL") or "").strip(),
        smtp_host=(os.getenv("SMTP_HOST") or "smtp.gmail.com").strip(),
        smtp_port=int(os.getenv("SMTP_PORT", "465")),
        smtp_user=(os.getenv("SMTP_USER") or "").strip() or None,
        smtp_password=(os.getenv("SMTP_PASSWORD") or "").strip() or None,
        contact_rate_limit=int(os.getenv("CONTACT_RATE_LIMIT", "5")),
        contact_rate_window_seconds=int(os.getenv("CONTACT_RATE_WINDOW_SECONDS", "3600")),
    )
