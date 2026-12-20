from __future__ import annotations

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

# Standard desktop Chrome UA so Playwright Chromium is not flagged as HeadlessChrome (410)
DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@pytest.fixture(scope="module")
def browser(headed: bool, browser_channel: str | None):
    with sync_api.sync_playwright() as p:
        launch_kwargs = {"headless": not headed}
        if browser_channel:
            launch_kwargs["channel"] = browser_channel
        try:
            b = p.chromium.launch(**launch_kwargs)
        except Exception:
            # Fallback to bundled Chromium if Chrome/Edge channel isn't installed
            b = p.chromium.launch(headless=not headed)
        yield b
        b.close()


@pytest.fixture(scope="module")
def user_context(browser, base_url: str, session_cookie: str | None):
    """Shared browser context so `__session` cookie persists just like a real user's browser."""
    context = browser.new_context(user_agent=DESKTOP_UA, viewport={"width": 1280, "height": 800})
    if session_cookie:
        context.add_cookies([{"name": "__session", "value": session_cookie, "url": f"{base_url}/"}])
    yield context
    context.close()


def _goto_lookup(page, url: str) -> int:
    """Navigate to a page; if reCAPTCHA challenge.html appears, wait for automatic verification redirect."""
    resp = page.goto(url, wait_until="domcontentloaded")
    assert resp is not None
    if resp.status == 429 and "Verification Required" in page.content():
        has_recap = page.locator("script[src*='recaptcha/api.js']").count() > 0
        if has_recap:
            page.wait_for_selector("#entry-headword, h1", timeout=15000)
            # After challenge redirects back, current page is the lookup result
            if page.locator("#entry-headword").count() > 0:
                return 200
    return resp.status


def test_browser_home_search_autocomplete_and_lookup(user_context, base_url: str) -> None:
    page = user_context.new_page()
    page.set_viewport_size({"width": 1280, "height": 800})
    try:
        resp = page.goto(f"{base_url}/", wait_until="domcontentloaded")
        assert resp is not None and resp.status == 200

        search_input = page.locator("#search-q")
        search_input.wait_for(state="visible")
        search_input.fill("love")

        # Autocomplete suggestions appear for partial/exact query
        suggest = page.locator("#suggest-list")
        suggest.wait_for(state="visible", timeout=5000)
        assert suggest.locator("li").count() >= 1

        # Submit search and verify rendered dictionary entry
        page.locator("#search-form button[type='submit']").click()
        page.wait_for_url("**/en/ti/**", timeout=10000)
        if "Verification Required" in page.content() and page.locator("script[src*='recaptcha/api.js']").count() > 0:
            page.wait_for_selector("#entry-headword", timeout=15000)
        assert page.locator("#entry-headword").inner_text().strip().lower() == "love"
        assert page.locator("#sense-cards-container .sense-card").count() >= 1
        assert page.locator("#listen-btn").is_visible()
    finally:
        page.close()


def test_browser_direct_word_links_and_synonym_navigation(user_context, base_url: str) -> None:
    page = user_context.new_page()
    page.set_viewport_size({"width": 1280, "height": 800})
    try:
        # 2 direct lookups + 1 pill click (+1 home search + 1 mobile lookup = 5 total safe lookups)
        for path, expected_text in (
            ("/de/ti/Liebe", "ፍቕሪ"),
            ("/ti/de/%E1%8D%8D%E1%89%95%E1%88%AA", "Liebe"),
        ):
            status = _goto_lookup(page, f"{base_url}{path}")
            assert status == 200, f"{path} returned {status}"
            assert expected_text in page.content()

        # Click first translation/word pill in sense #1 and verify clean navigation
        first_pill = page.locator("#sense-1 a[href^='/']").first
        href = first_pill.get_attribute("href")
        assert href
        with page.expect_navigation(wait_until="domcontentloaded"):
            first_pill.click()
        if "Verification Required" in page.content() and page.locator("script[src*='recaptcha/api.js']").count() > 0:
            page.wait_for_selector("#entry-headword", timeout=15000)
        assert page.locator("#entry-headword").is_visible()
    finally:
        page.close()


def test_browser_mobile_hamburger_and_font_size_controls(user_context, base_url: str) -> None:
    page = user_context.new_page()
    page.set_viewport_size({"width": 390, "height": 844})
    try:
        status = _goto_lookup(page, f"{base_url}/en/ti/love")
        assert status == 200, f"/en/ti/love returned {status}"

        # Mobile hamburger toggles navigation links
        toggle = page.locator("#mobile-menu-toggle")
        dropdown = page.locator("#mobile-nav-dropdown")
        assert toggle.is_visible()
        assert dropdown.is_hidden()
        toggle.click()
        assert dropdown.is_visible()

        # Mobile + / - buttons resize root document font (scaling rem typography)
        inc_btn = page.locator("#font-inc-btn")
        dec_btn = page.locator("#font-dec-btn")
        assert inc_btn.is_visible() and dec_btn.is_visible()

        initial_px = float(page.evaluate("() => parseFloat(getComputedStyle(document.documentElement).fontSize)"))
        inc_btn.click()
        bigger_px = float(page.evaluate("() => parseFloat(getComputedStyle(document.documentElement).fontSize)"))
        assert bigger_px > initial_px
        dec_btn.click()
        dec_btn.click()
        smaller_px = float(page.evaluate("() => parseFloat(getComputedStyle(document.documentElement).fontSize)"))
        assert smaller_px < bigger_px
    finally:
        page.close()


def test_browser_unsupported_route_redirects_to_home(user_context, base_url: str) -> None:
    page = user_context.new_page()
    page.set_viewport_size({"width": 1280, "height": 800})
    try:
        page.goto(f"{base_url}/unsupported-browser-path-xyz", wait_until="domcontentloaded")
        assert page.url.rstrip("/") == base_url.rstrip("/")
        assert page.locator("#search-q").is_visible()
    finally:
        page.close()


def test_browser_human_captcha_and_50_query_window(
    browser,
    base_url: str,
    run_rate_limit: bool,
    session_cookie: str | None,
    request: pytest.FixtureRequest,
) -> None:
    """Drive lookups in a real browser until challenge appears, verify reCAPTCHA + 50-query limit."""
    if not run_rate_limit:
        pytest.skip("Pass --run-rate-limit (and preferably --headed) to test live reCAPTCHA + 50-query limit.")
    if session_cookie:
        pytest.skip("Using --session-cookie; covered by test_browser_verified_session_50_query_window.")

    # When run alongside earlier safe lookup tests on the same IP, ~12 of the 50 window hits are already used.
    shared_session = len(request.session.items) > 1
    min_expected_hits = 35 if shared_session else 50

    context = browser.new_context(user_agent=DESKTOP_UA, viewport={"width": 1280, "height": 800})
    page = context.new_page()
    words = [
        "love", "hand", "water", "fire", "sun", "moon", "star", "earth", "tree", "book",
        "house", "bread", "milk", "peace", "truth", "heart", "mind", "time", "day", "night",
        "work", "life", "light", "sound", "word", "name", "road", "door", "wind", "rain",
        "sea", "stone", "gold", "iron", "bird", "fish", "lion", "horse", "sheep", "goat",
        "seed", "fruit", "flower", "leaf", "root", "sky", "cloud", "mountain", "river", "valley",
        "brother", "sister", "mother", "father", "friend", "teacher", "student", "city",
    ]
    try:
        saw_challenge = False
        verified_hits = 0
        for idx, w in enumerate(words):
            resp = page.goto(f"{base_url}/en/ti/{w}?test={idx}", wait_until="domcontentloaded")
            assert resp is not None
            if resp.status == 429:
                has_recap = page.locator("script[src*='recaptcha/api.js']").count() > 0
                if has_recap and "Verification Required" in page.content():
                    saw_challenge = True
                    # Give reCAPTCHA v3 challenge.html time to auto-execute & redirect back
                    try:
                        page.wait_for_url(f"**/en/ti/{w}*", timeout=12000)
                        verified_hits += 1
                    except Exception:
                        pytest.fail(
                            "Hit challenge.html (429) in automated browser, and reCAPTCHA v3 did not pass "
                            "(run with --headed --browser-channel=chrome or inspect score)."
                        )
                else:
                    # Verified rate limit (>50 within 10 minutes), local no-captcha 50-query limit, or cooldown
                    assert verified_hits >= min_expected_hits, (
                        f"Hit 429 limit prematurely at query #{idx + 1} (verified_hits={verified_hits}, "
                        f"min_expected={min_expected_hits})"
                    )
                    return
            else:
                assert resp.status in (200, 404)
                verified_hits += 1

        if saw_challenge:
            pytest.fail("Exceeded 58 queries without hitting the 50-query verified limit!")
    finally:
        context.close()


def test_browser_verified_session_50_query_window(
    browser,
    base_url: str,
    run_rate_limit: bool,
    session_cookie: str | None,
    request: pytest.FixtureRequest,
) -> None:
    """Verify post-reCAPTCHA browsing using a real `__session` cookie up to the 50-query / 10-min limit."""
    if not run_rate_limit or not session_cookie:
        pytest.skip("Pass --run-rate-limit --session-cookie=<__session> to test verified 50-query limit.")

    shared_session = len(request.session.items) > 1
    min_expected_hits = 40 if shared_session else 44

    context = browser.new_context(user_agent=DESKTOP_UA, viewport={"width": 1280, "height": 800})
    context.add_cookies([{"name": "__session", "value": session_cookie, "url": f"{base_url}/"}])
    page = context.new_page()
    words = [
        "love", "hand", "water", "fire", "sun", "moon", "star", "earth", "tree", "book",
        "house", "bread", "milk", "peace", "truth", "heart", "mind", "time", "day", "night",
        "work", "life", "light", "sound", "word", "name", "road", "door", "wind", "rain",
        "sea", "stone", "gold", "iron", "bird", "fish", "lion", "horse", "sheep", "goat",
        "seed", "fruit", "flower", "leaf", "root", "sky", "cloud", "mountain", "river", "valley",
        "brother", "sister", "mother", "father", "friend", "teacher", "student", "city",
    ]
    try:
        verified_hits = 0
        for idx, w in enumerate(words):
            resp = page.goto(f"{base_url}/en/ti/{w}?verified={idx}", wait_until="domcontentloaded")
            assert resp is not None
            body = page.content()
            if resp.status == 429:
                # Verified session must never be asked to solve CAPTCHA again
                assert "recaptcha/api.js" not in body
                assert "/api/v1/session/verify" not in body
                assert verified_hits >= min_expected_hits, (
                    f"Hit 429 prematurely at verified lookup #{idx + 1} (verified_hits={verified_hits}, "
                    f"expected >= {min_expected_hits}). Did you already consume lookups in this 10-min window?"
                )
                # Home and static policy routes must still stay open at 200
                home_resp = page.goto(f"{base_url}/", wait_until="domcontentloaded")
                assert home_resp is not None and home_resp.status == 200
                about_resp = page.goto(f"{base_url}/about", wait_until="domcontentloaded")
                assert about_resp is not None and about_resp.status == 200
                return
            assert resp.status in (200, 404)
            assert "Verification Required" not in body
            verified_hits += 1

        pytest.fail("Completed 58 verified lookups without hitting the 50-query / 10-min rate limit!")
    finally:
        context.close()
