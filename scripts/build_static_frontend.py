"""Build deterministic static frontend pages (`ui/public/about.html`, `ui/public/privacy.html`)
using the exact same Jinja2 templates and CSS as the FastAPI SSR backend.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT_DIR = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = ROOT_DIR / "api" / "app" / "templates"
STATIC_CSS_SRC = ROOT_DIR / "api" / "app" / "static" / "styles.css"
UI_PUBLIC_DIR = ROOT_DIR / "ui" / "public"


def build_static_frontend(
    templates_dir: Path = TEMPLATES_DIR,
    css_src: Path = STATIC_CSS_SRC,
    out_dir: Path = UI_PUBLIC_DIR,
) -> None:
    """Render static HTML pages and copy compiled `styles.css` into `ui/public/`."""
    out_dir.mkdir(parents=True, exist_ok=True)

    # Guard against accidentally committing public/index.html which would block `/` Cloud Run SSR rewrite
    index_html = out_dir / "index.html"
    if index_html.exists():
        index_html.unlink()

    css_version = ""
    if css_src.exists():
        css_bytes = css_src.read_bytes()
        css_version = hashlib.sha256(css_bytes).hexdigest()[:8]
        (out_dir / "styles.css").write_bytes(css_bytes)

    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )

    pages = [
        (
            "about.html",
            "about.html",
            {
                "title": "About — Tigrinya Dictionary",
                "description": "About the English, German (Deutsch), and Tigrinya WordNet-backed dictionary.",
                "active_page": "about",
                "current_dir": "auto",
                "canonical_url": "/about",
                "include_ads": False,
                "adsense_client_id": "",
                "adsense_slot_id": "",
                "recaptcha_site_key": None,
                "query": "",
                "autofocus_search": False,
                "css_version": css_version,
            },
        ),
        (
            "privacy.html",
            "privacy.html",
            {
                "title": "Privacy Policy — Tigrinya Dictionary",
                "description": "Privacy policy, AdSense cookie disclosure, and reCAPTCHA v3 information.",
                "active_page": "privacy",
                "current_dir": "auto",
                "canonical_url": "/privacy",
                "include_ads": False,
                "adsense_client_id": "",
                "adsense_slot_id": "",
                "recaptcha_site_key": None,
                "query": "",
                "autofocus_search": False,
                "css_version": css_version,
            },
        ),
    ]

    for tpl_name, out_name, ctx in pages:
        rendered = env.get_template(tpl_name).render(**ctx)
        (out_dir / out_name).write_text(rendered, encoding="utf-8")
        print(f"Built {out_dir / out_name}")


if __name__ == "__main__":
    build_static_frontend()
