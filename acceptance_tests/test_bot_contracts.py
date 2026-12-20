from __future__ import annotations

from urllib.parse import quote, urlparse

import httpx
import pytest


def _is_local_target(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


@pytest.fixture(scope="module")
def http(base_url: str) -> httpx.Client:
    with httpx.Client(base_url=base_url, timeout=15.0, follow_redirects=False) as client:
        yield client


def test_robots_txt_allows_google_and_disallows_scrapers(http: httpx.Client) -> None:
    resp = http.get("/robots.txt", headers={"User-Agent": "Mozilla/5.0"})
    assert resp.status_code == 200
    body = resp.text
    assert "User-agent: Googlebot\nAllow: /" in body
    assert "User-agent: Mediapartners-Google\nAllow: /" in body
    for blocked in (
        "Amazonbot",
        "AhrefsBot",
        "meta-externalagent",
        "meta-externalads",
        "meta-webindexer",
        "*",
    ):
        assert f"User-agent: {blocked}\nDisallow: /" in body


_HUMAN_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@pytest.mark.parametrize(
    "bot_ua",
    [
        "AhrefsBot/7.0",
        "Amazonbot/0.1",
        "meta-externalagent/1.1",
        "meta-externalads/1.0",
        "meta-webindexer/1.1",
        "curl/8.0.1",
        "python-requests/2.31.0",
        "Shap-User/0.1.0",
        "Mozilla/5.0 HeadlessChrome/120.0.0.0 Safari/537.36",
    ],
)
def test_disallowed_non_google_bots_blocked_with_410(http: httpx.Client, bot_ua: str) -> None:
    lookup = http.get("/en/ti/love", headers={"User-Agent": bot_ua})
    assert lookup.status_code == 410, f"{bot_ua} got {lookup.status_code} on lookup"
    assert "no-store" in (lookup.headers.get("cache-control") or "").lower(), (
        f"410 response for {bot_ua} must include Cache-Control: no-store so CDNs do not poison human users!"
    )

    verify = http.post(
        "/api/v1/session/verify",
        json={"token": "bot-attempt"},
        headers={"User-Agent": bot_ua},
    )
    assert verify.status_code == 410, f"{bot_ua} got {verify.status_code} on verify"


def test_bot_410_does_not_poison_human_users(http: httpx.Client) -> None:
    """A 410 for a blocked bot must never cause a subsequent Chrome user to receive cached 410."""
    bot = http.get("/en/ti/love", headers={"User-Agent": "AhrefsBot/7.0"})
    assert bot.status_code == 410
    human = http.get("/en/ti/love", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert human.status_code == 200, f"Human user got {human.status_code} after bot hit (CDN cache poisoning!)"
    assert "ፍቕሪ" in human.text
    assert "pagead2.googlesyndication.com/pagead/js/adsbygoogle.js" in human.text


def test_home_and_static_assets_always_accessible(http: httpx.Client) -> None:
    for path in ("/", "/about", "/privacy", "/contact", "/ads.txt", "/robots.txt", "/styles.css", "/favicon.ico", "/img/logom.png"):
        resp = http.get(path, headers={"User-Agent": _HUMAN_CHROME_UA})
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"

    # Policy/static pages must not serve AdSense script
    for no_ad_path in ("/about", "/privacy", "/contact"):
        html = http.get(no_ad_path, headers={"User-Agent": _HUMAN_CHROME_UA}).text
        assert "pagead2.googlesyndication.com/pagead/js/adsbygoogle.js" not in html


def test_direct_word_links_and_language_directions(http: httpx.Client) -> None:
    # Remaining 3 directions (/en/ti/love is covered above to keep safe suite <= 5 lookups)
    cases = [
        ("/de/ti/Liebe", "ፍቕሪ", None),
        (f"/ti/en/{quote('ፍቕሪ')}", "love", ".mp3"),
        (f"/ti/de/{quote('ፍቕሪ')}", "Liebe", None),
    ]
    for path, expected_word, expected_audio in cases:
        resp = http.get(path, headers={"User-Agent": _HUMAN_CHROME_UA})
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        assert expected_word in resp.text
        assert "pagead2.googlesyndication.com/pagead/js/adsbygoogle.js" in resp.text
        if expected_audio:
            assert expected_audio in resp.text


def test_shortcuts_missing_words_and_unsupported_routes(http: httpx.Client) -> None:
    # Single-language shortcuts redirect cleanly to canonical direction
    r_en = http.get("/en/love", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert r_en.status_code in (301, 302, 307)
    assert "/en/ti/" in r_en.headers.get("location", "")

    r_ti = http.get(f"/ti/{quote('ፍቕሪ')}", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert r_ti.status_code in (301, 302, 307)
    assert "/ti/en/" in r_ti.headers.get("location", "")

    # Unsupported top-level page redirects to / instead of raw JSON 404
    r_bad = http.get("/unsupported-contract-route-xyz", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert r_bad.status_code in (301, 302, 307)
    assert r_bad.headers.get("location", "").endswith("/")

    # Missing dictionary word returns 404 HTML page (not 500 or raw JSON)
    r_miss = http.get("/en/ti/zzzznotawordxyz123", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert r_miss.status_code == 404
    assert "Word not found" in r_miss.text


def test_verified_googlebot_dns_contract_note(base_url: str) -> None:
    """Verified Googlebot DNS (*.googlebot.com / *.google.com) requires a genuine Google IP."""
    if not _is_local_target(base_url):
        pytest.skip(
            "Verified Googlebot reverse+forward DNS bypass cannot be proven from a non-Google client IP "
            "against live HTTPS; verify via Search Console URL Inspection / api/tests/test_api.py."
        )
    pytest.skip("Run api/tests/test_api.py::test_google_proxy_ips_never_get_429_under_prod_recaptcha for DNS mock verification.")


def test_spoofed_googlebot_ua_cannot_bypass_rate_limit(http: httpx.Client, run_rate_limit: bool) -> None:
    if not run_rate_limit:
        pytest.skip("Pass --run-rate-limit to test 429 enforcement against live target.")

    statuses = []
    # Exceed unverified window (default 5 in prod / 50 without recaptcha) while spoofing Googlebot UA
    for i in range(60):
        resp = http.get(f"/en/ti/love?probe={i}", headers={"User-Agent": "Googlebot/2.1"})
        statuses.append(resp.status_code)
        if resp.status_code == 429:
            break
    assert 429 in statuses, f"Spoofed Googlebot UA from non-Google IP was never throttled: {statuses[-5:]}"


def test_invalid_captcha_triggers_cooldown_and_keeps_home_open(
    http: httpx.Client,
    base_url: str,
    run_rate_limit: bool,
) -> None:
    if not run_rate_limit:
        pytest.skip("Pass --run-rate-limit to test CAPTCHA cooldown & 429 enforcement.")

    # Invalid/empty token returns 403 or 429 when reCAPTCHA is active (never issues __session)
    v1 = http.post("/api/v1/session/verify", json={"token": "invalid-bot-token"}, headers={"User-Agent": _HUMAN_CHROME_UA})
    if _is_local_target(base_url) and v1.status_code == 200:
        pytest.skip("Target localhost server has reCAPTCHA disabled (set RECAPTCHA_SITE_KEY/SECRET_KEY to test).")
    assert v1.status_code in (403, 429)
    assert "__session" not in v1.cookies

    # Subsequent verify must be rejected without granting session
    v2 = http.post("/api/v1/session/verify", json={"token": "invalid-bot-token-2"}, headers={"User-Agent": _HUMAN_CHROME_UA})
    assert v2.status_code == 429

    # Lookup for cooled-down IP returns tiny 429 plain text without reCAPTCHA script
    cooled = http.get("/en/ti/love", headers={"User-Agent": _HUMAN_CHROME_UA})
    assert cooled.status_code == 429
    assert "recaptcha/api.js" not in cooled.text
    assert len(cooled.text) < 200

    # Home and static routes must remain 200 even while lookup IP is in cooldown
    assert http.get("/", headers={"User-Agent": _HUMAN_CHROME_UA}).status_code == 200
    assert http.get("/about", headers={"User-Agent": _HUMAN_CHROME_UA}).status_code == 200
