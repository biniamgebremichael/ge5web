# External Black-Box Acceptance Tests

These tests treat the application as an external black box over HTTP/HTTPS (either against local `http://127.0.0.1:8080` before deploying, or live `https://dictionary.geezexperience.com`). They intentionally never import `api/app/*` internals so you can refactor caching, memory limits, or cost optimizations without editing these contract tests.

## Suites

1. **`test_bot_contracts.py`** (Python `httpx` + `pytest`):
   - Verifies `/robots.txt`, `410` rejection of disallowed/headless bots, policy/static routes, all 4 language directions, shortcuts, redirects, and 404 HTML handling.
   - With `--run-rate-limit`: tests spoofed `Googlebot` UA throttling (`429`), failed CAPTCHA cooldown (`403` -> `429`), tiny `429` responses, and `/`/static availability during cooldown.
   - *Note:* Real verified Googlebot DNS (`*.googlebot.com` / `*.google.com`) cannot be simulated from a non-Google IP against live HTTPS; keep `api/tests/test_api.py::test_google_proxy_ips_never_get_429_under_prod_recaptcha` for DNS verification.

2. **`test_user_contracts.py`** (Playwright real browser):
   - Verifies desktop search + autocomplete, direct word links, synonym pill navigation, mobile hamburger menu + `+`/`-` font controls, and unsupported-URL redirects.
   - With `--run-rate-limit --headed`: drives live browser lookups through `challenge.html` reCAPTCHA verification and checks the 50-query / 10-minute window.

## How to run

### 1. Safe live bot checks (no rate-limit lockout on your IP)
```powershell
acceptance_tests\.venv\Scripts\python.exe -m pytest acceptance_tests/test_bot_contracts.py -v --base-url=https://dictionary.geezexperience.com
```

### 2. Full destructive bot + browser contract suite against localhost (recommended before deploying)
Start the API locally first:
```powershell
cd api
$env:USE_SQLITE="true"
$env:SQLITE_DB_PATH="data/dictionary.db"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```
Then run:
```powershell
acceptance_tests\.venv\Scripts\python.exe -m pytest acceptance_tests -v --base-url=http://127.0.0.1:8080 --run-rate-limit --headed --browser-channel=chrome
```

### 3. Safe live checks against production (each file stays within 5 unverified lookups)
Run the two safe suites separately (waiting 10 min between them on the same IP, since Google reCAPTCHA v3 often flags Playwright automation `webdriver` as a bot):
```powershell
acceptance_tests\.venv\Scripts\python.exe -m pytest acceptance_tests/test_bot_contracts.py -v --base-url=https://dictionary.geezexperience.com
```
And cleanly (after 10 min):
```powershell
acceptance_tests\.venv\Scripts\python.exe -m pytest acceptance_tests/test_user_contracts.py -v --base-url=https://dictionary.geezexperience.com --headed --browser-channel=chrome
```

### 4. Test post-reCAPTCHA 50-query limit on live production (`--session-cookie`)
1. Open `https://dictionary.geezexperience.com` in your normal Chrome browser and visit 6 words (`love`, `hand`, `water`, `fire`, `sun`, `moon`) until reCAPTCHA v3 passes silently.
2. In Chrome DevTools (`F12` → Application → Cookies → `https://dictionary.geezexperience.com`), copy the value of `__session`.
3. Run the verified 50-query contract test:
```powershell
acceptance_tests\.venv\Scripts\python.exe -m pytest acceptance_tests/test_user_contracts.py -k "verified_session" -v --base-url=https://dictionary.geezexperience.com --run-rate-limit --session-cookie="<PASTE_SESSION_COOKIE>"
```
*(Warning: passing `--run-rate-limit` against `https://dictionary.geezexperience.com` will trigger the real 10–30 minute rate limit / cooldown on your public IP.)*
