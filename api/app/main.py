from __future__ import annotations

import hashlib
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Tuple
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.cache import DictionaryCache, PAIR_METADATA
from app.config import Settings, get_settings
from app.mailer import ContactSender, MailNotConfiguredError, send_contact_email
from app.security import SESSION_COOKIE_NAME, SecurityManager, extract_client_ip

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
contact_logger = logging.getLogger("geez.contact")

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"

ADS_TXT_CONTENT = "google.com, pub-5886573145006031, DIRECT, f08c47fec0942fa0\n"
ROBOTS_TXT_CONTENT = """User-agent: Mediapartners-Google
Allow: /

User-agent: Googlebot
Allow: /

User-agent: Bingbot
Disallow:

User-agent: Amazonbot
Disallow: /

User-agent: Amzn-User
Disallow: /

User-agent: Amzn-SearchBot
Disallow: /

User-agent: AhrefsBot
Disallow: /

User-agent: AhrefsSiteAudit
Disallow: /

User-agent: meta-externalagent
Disallow: /

User-agent: meta-externalads
Disallow: /

User-agent: meta-webindexer
Disallow: /

User-agent: *
Disallow: /
"""


class SessionVerifyBody(BaseModel):
    token: str = ""


def _clamp_limit(raw_limit: int, default: int = 6, minimum: int = 1, maximum: int = 100) -> int:
    if raw_limit < minimum:
        return default
    return min(raw_limit, maximum)


def _resolve_pair(direction: str, term: str, dict_cache: DictionaryCache) -> Tuple[str, str]:
    if direction in PAIR_METADATA:
        parts = direction.split("/", 1)
        return parts[0], parts[1]
    return dict_cache.resolve_auto_direction(term)


def create_app(
    settings: Optional[Settings] = None,
    cache: Optional[DictionaryCache] = None,
    security: Optional[SecurityManager] = None,
    contact_sender: Optional[ContactSender] = None,
) -> FastAPI:
    """Create and configure the Tigrinya Dictionary SSR + API FastAPI application."""
    cfg = settings or get_settings()
    dict_cache = cache or DictionaryCache(cfg)
    sec = security or SecurityManager(cfg)
    mail_sender: ContactSender = contact_sender or send_contact_email
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    styles_path = STATIC_DIR / "styles.css"
    css_version = hashlib.sha256(styles_path.read_bytes()).hexdigest()[:8] if styles_path.exists() else ""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await dict_cache.startup()
        await sec.startup()
        try:
            yield
        finally:
            await sec.shutdown()
            await dict_cache.shutdown()

    app = FastAPI(
        title="Multi-Language Tigrinya Dictionary",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=6)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    def _base_ctx(
        *,
        title: str,
        description: str,
        active_page: str = "",
        current_dir: str = "auto",
        canonical_url: Optional[str] = None,
        include_ads: bool = False,
        query: str = "",
        autofocus_search: bool = False,
    ) -> Dict[str, Any]:
        return {
            "title": title,
            "description": description,
            "active_page": active_page,
            "current_dir": current_dir if current_dir in PAIR_METADATA or current_dir == "auto" else "auto",
            "canonical_url": canonical_url,
            "include_ads": include_ads,
            "adsense_client_id": cfg.adsense_client_id,
            "adsense_slot_id": cfg.adsense_slot_id,
            "recaptcha_site_key": cfg.recaptcha_site_key if sec.is_recaptcha_configured() else None,
            "query": query,
            "autofocus_search": autofocus_search,
            "css_version": css_version,
        }

    # --- Static Assets & Policy Routes (No Captcha) ---

    @app.get("/health")
    async def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "languagesLoaded": len(dict_cache.get_languages()),
        }

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        ico_path = STATIC_DIR / "img" / "favicon.ico"
        if ico_path.exists():
            return FileResponse(
                ico_path,
                media_type="image/x-icon",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(status_code=204, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/img/{filename}")
    async def static_img(filename: str) -> Response:
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(status_code=404, detail="Image not found")
        img_path = STATIC_DIR / "img" / filename
        if not img_path.is_file():
            raise HTTPException(status_code=404, detail="Image not found")
        return FileResponse(
            img_path,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/styles.css")
    async def styles_css() -> Response:
        css_path = STATIC_DIR / "styles.css"
        if not css_path.exists():
            raise HTTPException(status_code=404, detail="styles.css not built")
        return FileResponse(
            css_path,
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/ads.txt", response_class=PlainTextResponse)
    async def ads_txt() -> PlainTextResponse:
        return PlainTextResponse(ADS_TXT_CONTENT, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/robots.txt", response_class=PlainTextResponse)
    async def robots_txt() -> PlainTextResponse:
        return PlainTextResponse(ROBOTS_TXT_CONTENT, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/about", response_class=HTMLResponse)
    async def about_page(request: Request) -> HTMLResponse:
        ctx = _base_ctx(
            title="About — Tigrinya Dictionary",
            description="About the English, German (Deutsch), and Tigrinya WordNet-backed dictionary.",
            active_page="about",
            canonical_url="/about",
        )
        return templates.TemplateResponse(
            request,
            "about.html",
            ctx,
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/privacy", response_class=HTMLResponse)
    async def privacy_page(request: Request) -> HTMLResponse:
        ctx = _base_ctx(
            title="Privacy Policy — Tigrinya Dictionary",
            description="Privacy policy, AdSense cookie disclosure, and reCAPTCHA v3 information.",
            active_page="privacy",
            canonical_url="/privacy",
        )
        return templates.TemplateResponse(
            request,
            "privacy.html",
            ctx,
            headers={"Cache-Control": "public, max-age=300"},
        )

    def _render_contact(
        request: Request,
        *,
        submitted: bool = False,
        error: Optional[str] = None,
        form_data: Optional[Dict[str, str]] = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        ctx = _base_ctx(
            title="Contact — Tigrinya Dictionary",
            description="Contact Tigrinya Dictionary with feedback or corrections.",
            active_page="contact",
            canonical_url="/contact",
        )
        ctx["submitted"] = submitted
        ctx["error"] = error
        ctx["form_data"] = form_data or {"name": "", "email": "", "message": ""}
        return templates.TemplateResponse(request, "contact.html", ctx, status_code=status_code)

    @app.get("/contact", response_class=HTMLResponse)
    async def contact_page(request: Request) -> HTMLResponse:
        return _render_contact(request)

    @app.post("/contact", response_class=HTMLResponse)
    async def contact_submit(request: Request) -> HTMLResponse:
        raw_body = (await request.body()).decode("utf-8", errors="replace")
        form = parse_qs(raw_body)
        name = (form.get("name") or [""])[0].strip()[:100]
        email = (form.get("email") or [""])[0].strip()[:150]
        message = (form.get("message") or [""])[0].strip()[:2000]
        honeypot = (form.get("website") or [""])[0].strip()
        recaptcha_token = (form.get("recaptcha_token") or [""])[0].strip()
        form_data = {"name": name, "email": email, "message": message}
        client_ip = extract_client_ip(request)

        # Silent drop for bots filling hidden honeypot field
        if honeypot:
            contact_logger.info("contact_honeypot_dropped ip=%s", client_ip)
            return _render_contact(request, submitted=True)

        if not name or not message or not _EMAIL_RE.match(email):
            return _render_contact(
                request,
                error="Please provide your name, a valid email address, and a message.",
                form_data=form_data,
                status_code=400,
            )

        if not sec.check_contact_rate_limit(client_ip):
            return _render_contact(
                request,
                error="Too many messages sent recently. Please try again later.",
                form_data=form_data,
                status_code=429,
            )

        if sec.is_recaptcha_configured():
            try:
                ok, _score = await sec.verify_recaptcha_v3(recaptcha_token, client_ip)
            except Exception:
                ok = False
            if not ok:
                return _render_contact(
                    request,
                    error="Security verification failed. Please reload the page and try again.",
                    form_data=form_data,
                    status_code=403,
                )

        try:
            await mail_sender(
                cfg,
                name=name,
                sender_email=email,
                message=message,
                client_ip=client_ip,
            )
        except MailNotConfiguredError:
            contact_logger.error("contact_smtp_not_configured ip=%s", client_ip)
            return _render_contact(
                request,
                error="Contact email delivery is not configured on the server yet.",
                form_data=form_data,
                status_code=503,
            )
        except Exception:
            contact_logger.exception("contact_smtp_send_failed ip=%s", client_ip)
            return _render_contact(
                request,
                error="Unable to send your message right now. Please try again later.",
                form_data=form_data,
                status_code=502,
            )

        contact_logger.info(
            "contact_email_sent name=%r email=%r len=%d ip=%s",
            name,
            email,
            len(message),
            client_ip,
        )
        return _render_contact(request, submitted=True)

    # --- Home & Search Form Redirect ---

    @app.get("/", response_class=HTMLResponse)
    async def home(
        request: Request,
        dir: str = Query(default="auto"),
        q: str = Query(default=""),
    ) -> Response:
        clean_dir = dir if dir in PAIR_METADATA or dir == "auto" else "auto"
        clean_q = q.strip()
        if not clean_q:
            ctx = _base_ctx(
                title="Tigrinya Dictionary — English, Deutsch & ትግርኛ",
                description="Fast WordNet-backed dictionary for English ↔ Tigrinya and Deutsch ↔ Tigrinya.",
                active_page="home",
                current_dir=clean_dir,
                canonical_url="/",
                include_ads=False,
                autofocus_search=True,
            )
            return templates.TemplateResponse(
                request,
                "home.html",
                ctx,
                headers={"Cache-Control": "public, max-age=300"},
            )

        if len(clean_q) > 80:
            ctx = _base_ctx(
                title="Invalid Query — Tigrinya Dictionary",
                description="Search query must be 80 characters or fewer.",
                active_page="home",
                current_dir=clean_dir,
                query=clean_q[:80],
            )
            return templates.TemplateResponse(
                request,
                "home.html",
                ctx,
                status_code=400,
                headers={"Cache-Control": "private, no-store"},
            )

        lang1, lang2 = _resolve_pair(clean_dir, clean_q, dict_cache)
        return RedirectResponse(
            url=f"/{lang1}/{lang2}/{quote(clean_q, safe='')}",
            status_code=302,
        )

    # --- JSON API Endpoints ---

    @app.get("/api/suggest")
    async def api_suggest(
        response: Response,
        q: str = Query(default=""),
        dir: str = Query(default="auto"),
        limit: int = Query(default=12),
    ) -> Dict[str, Any]:
        clean_q = q.strip()
        if not clean_q or len(clean_q) > 80:
            return {"items": []}
        safe_limit = _clamp_limit(limit, default=12, minimum=1, maximum=20)
        response.headers["Cache-Control"] = "public, max-age=300"
        return {"items": dict_cache.suggest(clean_q, direction=dir, limit=safe_limit)}

    @app.post("/api/v1/session/verify")
    async def verify_session(body: SessionVerifyBody, request: Request) -> JSONResponse:
        allowed, deny_reason, deny_status = sec.check_captcha_verify_allowed(request)
        if not allowed:
            raise HTTPException(
                status_code=deny_status,
                detail={"code": deny_reason.upper(), "message": "Verification temporarily unavailable."},
            )

        client_ip = extract_client_ip(request)
        ok, score = await sec.verify_recaptcha_v3(body.token, client_ip)
        if not ok:
            sec.record_captcha_failure(client_ip)
            sec._record_abuser(
                client_ip,
                request.headers.get("user-agent", ""),
                "recaptcha_failed",
                1,
                xff=request.headers.get("x-forwarded-for", ""),
                socket_ip=request.client.host if request.client and request.client.host else "",
            )
            raise HTTPException(
                status_code=403,
                detail={"code": "CAPTCHA_FAILED", "message": "reCAPTCHA verification failed.", "score": score},
            )

        resp = JSONResponse({"ok": True, "score": score}, headers={"Cache-Control": "private, no-store"})
        cookie_val = sec.sign_session_cookie(client_ip)
        is_https = request.headers.get("x-forwarded-proto", request.url.scheme).lower() == "https"
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=cfg.session_ttl_seconds,
            httponly=True,
            samesite="lax",
            secure=is_https,
            path="/",
        )
        return resp

    @app.get("/api/v1/lookup")
    async def lookup_api(
        request: Request,
        response: Response,
        dir: str = Query(default="auto"),
        term: str = Query(default=""),
        limit: int = Query(default=6),
    ) -> Dict[str, Any]:
        decision = await sec.check_lookup_access(request)
        if not decision.allowed:
            raise HTTPException(
                status_code=decision.status_code,
                detail={"code": decision.reason.upper(), "message": "Access throttled or verification required."},
            )
        clean_term = term.strip()
        if not clean_term:
            raise HTTPException(
                status_code=400,
                detail={"code": "EMPTY_TERM", "message": "Query parameter 'term' is required."},
            )
        if len(clean_term) > 80:
            raise HTTPException(
                status_code=400,
                detail={"code": "TERM_TOO_LONG", "message": "Search term must be 80 characters or fewer."},
            )
        if dir != "auto" and dir not in PAIR_METADATA:
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_DIRECTION", "message": f"Unsupported direction: {dir}"},
            )
        lang1, lang2 = _resolve_pair(dir, clean_term, dict_cache)
        safe_limit = _clamp_limit(limit, default=6, minimum=1, maximum=100)
        response.headers["Cache-Control"] = "private, no-store"
        return dict_cache.lookup(lang1, lang2, clean_term, limit=safe_limit)

    # --- Canonical SSR Lookup Routes (registered before single-lang shortcuts) ---

    async def _handle_lookup_ssr(
        lang1: str,
        lang2: str,
        word: str,
        request: Request,
        limit: int,
    ) -> Response:
        pair = f"{lang1}/{lang2}"
        decision = await sec.check_lookup_access(request)
        if not decision.allowed:
            if decision.reason == "blocked_bot_ua":
                return PlainTextResponse(
                    "Gone",
                    status_code=410,
                    headers={"Cache-Control": "private, no-store", "Vary": "User-Agent"},
                )
            if not decision.show_challenge:
                return PlainTextResponse(
                    "Too Many Requests. Please wait and try again.",
                    status_code=decision.status_code,
                    headers={"Cache-Control": "private, no-store"},
                )
            ctx = _base_ctx(
                title="Verification Required — Tigrinya Dictionary",
                description="Quick verification to continue browsing the dictionary.",
                current_dir=pair,
            )
            ctx["reason"] = decision.reason
            ctx["return_url"] = (
                f"{request.url.path}?{request.url.query}" if request.url.query else request.url.path
            )
            return templates.TemplateResponse(
                request,
                "challenge.html",
                ctx,
                status_code=decision.status_code,
                headers={"Cache-Control": "private, no-store"},
            )

        clean_word = word.strip()
        if not clean_word:
            return RedirectResponse(url="/", status_code=302)
        if len(clean_word) > 80:
            raise HTTPException(status_code=400, detail="Search term must be 1 to 80 characters.")

        safe_limit = _clamp_limit(limit, default=6, minimum=1, maximum=100)
        result = dict_cache.lookup(lang1, lang2, clean_word, limit=safe_limit)
        canonical_encoded = quote(result["canonicalWord"], safe="")
        canonical_url = f"/{lang1}/{lang2}/{canonical_encoded}"
        # Only verify via challenge page once unverified budget is exceeded to conserve reCAPTCHA quota.
        auto_verify = False

        title = (
            f"{result['canonicalWord']} ({result['pairLabel']}) — Tigrinya Dictionary"
            if result["found"]
            else f"Word not found: {clean_word} — Tigrinya Dictionary"
        )
        description = (
            f"{result['canonicalWord']} in {result['pairLabel']}: meanings, translations, synonyms, and examples."
            if result["found"]
            else f"No entry found for {clean_word} in {result['pairLabel']}."
        )

        ctx = _base_ctx(
            title=title,
            description=description,
            current_dir=pair,
            canonical_url=canonical_url,
            include_ads=result["found"] and len(result["senses"]) > 0,
            query=clean_word,
        )
        ctx["result"] = result
        ctx["canonical_encoded"] = canonical_encoded
        ctx["auto_verify_captcha"] = auto_verify

        return templates.TemplateResponse(
            request,
            "lookup.html",
            ctx,
            status_code=200 if result["found"] else 404,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/en/ti/{word:path}", response_class=HTMLResponse)
    async def lookup_en_ti(word: str, request: Request, limit: int = Query(default=6)) -> Response:
        return await _handle_lookup_ssr("en", "ti", word, request, limit)

    @app.get("/de/ti/{word:path}", response_class=HTMLResponse)
    async def lookup_de_ti(word: str, request: Request, limit: int = Query(default=6)) -> Response:
        return await _handle_lookup_ssr("de", "ti", word, request, limit)

    @app.get("/ti/en/{word:path}", response_class=HTMLResponse)
    async def lookup_ti_en(word: str, request: Request, limit: int = Query(default=6)) -> Response:
        return await _handle_lookup_ssr("ti", "en", word, request, limit)

    @app.get("/ti/de/{word:path}", response_class=HTMLResponse)
    async def lookup_ti_de(word: str, request: Request, limit: int = Query(default=6)) -> Response:
        return await _handle_lookup_ssr("ti", "de", word, request, limit)

    # --- Single-Language Shortcut Routes ---

    @app.get("/en/{word:path}")
    async def shortcut_en(word: str) -> RedirectResponse:
        clean = word.strip()
        if not clean:
            return RedirectResponse(url="/", status_code=302)
        return RedirectResponse(url=f"/en/ti/{quote(clean, safe='')}", status_code=302)

    @app.get("/de/{word:path}")
    async def shortcut_de(word: str) -> RedirectResponse:
        clean = word.strip()
        if not clean:
            return RedirectResponse(url="/", status_code=302)
        return RedirectResponse(url=f"/de/ti/{quote(clean, safe='')}", status_code=302)

    @app.get("/ti/{word:path}")
    async def shortcut_ti(word: str) -> RedirectResponse:
        clean = word.strip()
        if not clean:
            return RedirectResponse(url="/", status_code=302)
        return RedirectResponse(url=f"/ti/en/{quote(clean, safe='')}", status_code=302)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
        if (
            exc.status_code == 404
            and request.url.path != "/"
            and not request.url.path.startswith(("/api/", "/img/"))
        ):
            return RedirectResponse(url="/", status_code=302)
        headers = dict(getattr(exc, "headers", None) or {})
        headers.setdefault("Cache-Control", "private, no-store")
        return JSONResponse(
            {"detail": exc.detail},
            status_code=exc.status_code,
            headers=headers,
        )

    return app


app = create_app()
