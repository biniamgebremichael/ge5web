from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, Optional, Tuple

import httpx

if TYPE_CHECKING:
    from fastapi import Request

from app.config import Settings

logger = logging.getLogger("geez.security")

# Firebase Hosting strips all incoming cookies except `__session` when rewriting to Cloud Run
SESSION_COOKIE_NAME = "__session"
LEGACY_SESSION_COOKIE_NAME = "geez_sid"

_BLOCKED_BOT_UAS = (
    "ahrefsbot",
    "ahrefssiteaudit",
    "amazonbot",
    "amzn-user",
    "amzn-searchbot",
    "semrushbot",
    "mj12bot",
    "dotbot",
    "bytespider",
    "petalbot",
    "gptbot",
    "ccbot",
    "meta-externalagent",
    "meta-externalads",
    "meta-webindexer",
    "shap-user",
    "headlesschrome",
    "playwright",
    "puppeteer",
    "scrapy",
    "python-requests",
    "python-urllib",
    "curl/",
    "wget/",
    "go-http-client",
)

DnsVerifier = Callable[[str], bool]


def extract_client_ip(request: Request) -> str:
    """Extract real client IP from X-Forwarded-For or socket peer."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "0.0.0.0"


def ip_bucket_key(ip: str) -> str:
    """Return /24 prefix for IPv4 or /64 for IPv6 to bind session cookies safely."""
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 4:
            net = ipaddress.ip_network(f"{ip}/24", strict=False)
            return str(net.network_address)
        net = ipaddress.ip_network(f"{ip}/64", strict=False)
        return str(net.network_address)
    except ValueError:
        return ip


def verify_google_dns_sync(ip: str) -> bool:
    """Verify reverse+forward DNS confirms IP belongs to Googlebot/Google."""
    try:
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return False
    except ValueError:
        return False

    try:
        hostname, _aliases, _ = socket.gethostbyaddr(ip)
    except OSError:
        return False

    host_lower = hostname.rstrip(".").lower()
    if not (host_lower.endswith(".googlebot.com") or host_lower.endswith(".google.com")):
        return False

    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return False

    resolved_ips = {info[4][0] for info in infos if info and info[4]}
    return ip in resolved_ips


@dataclass
class AccessDecision:
    allowed: bool
    reason: str
    is_googlebot: bool = False
    has_valid_session: bool = False
    status_code: int = 200
    remaining: int = 0
    show_challenge: bool = False


class SecurityManager:
    """In-memory IP rate limiter, verified Googlebot allowlist, reCAPTCHA v3 sessions, and throttled abuser logging."""

    def __init__(
        self,
        settings: Settings,
        dns_verifier: Optional[DnsVerifier] = None,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self._settings = settings
        self._dns_verifier = dns_verifier or verify_google_dns_sync
        self._now = now_fn or time.time

        self._google_dns_cache: "OrderedDict[str, Tuple[bool, float]]" = OrderedDict()
        self._ip_windows: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._verify_windows: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._captcha_cooldowns: "OrderedDict[str, float]" = OrderedDict()
        self._contact_windows: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._abusers: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._max_tracked_ips = 5000
        self._max_abusers = 2000

        self._http_client: Optional[httpx.AsyncClient] = None

    async def startup(self) -> None:
        self._http_client = httpx.AsyncClient(timeout=5.0)

    async def shutdown(self) -> None:
        self.flush_abuser_logs()
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    def is_recaptcha_configured(self) -> bool:
        site_key = self._settings.recaptcha_site_key or ""
        secret_key = self._settings.recaptcha_secret_key or ""
        if not site_key or not secret_key:
            return False
        if " " in site_key or " " in secret_key:
            return False
        if site_key.startswith("YOUR_") or secret_key.startswith("YOUR_"):
            return False
        return True

    def sign_session_cookie(self, client_ip: str) -> str:
        """Create an HMAC-signed session token bound to the client's IP subnet."""
        exp = int(self._now()) + self._settings.session_ttl_seconds
        subnet = ip_bucket_key(client_ip)
        payload = f"{subnet}:{exp}"
        sig = hmac.new(
            self._settings.session_secret.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]
        return f"{payload}:{sig}"

    def verify_session_cookie(self, token: Optional[str], client_ip: str) -> bool:
        """Validate HMAC signature, expiry, and IP subnet binding."""
        if not token:
            return False
        parts = token.rsplit(":", 2)
        if len(parts) != 3:
            return False
        subnet, exp_str, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if exp <= int(self._now()):
            return False
        if subnet != ip_bucket_key(client_ip):
            return False

        expected_sig = hmac.new(
            self._settings.session_secret.encode("utf-8"),
            f"{subnet}:{exp_str}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]
        return hmac.compare_digest(sig, expected_sig)

    async def is_verified_googlebot(self, client_ip: str, user_agent: str = "") -> bool:
        """Check cached reverse+forward DNS for *.googlebot.com or *.google.com regardless of UA."""
        now = self._now()
        cached = self._google_dns_cache.get(client_ip)
        if cached is not None:
            is_valid, exp = cached
            if exp > now:
                self._google_dns_cache.move_to_end(client_ip)
                return is_valid
            del self._google_dns_cache[client_ip]

        loop = asyncio.get_running_loop()
        is_valid = await loop.run_in_executor(None, self._dns_verifier, client_ip)
        ttl = 86400.0 if is_valid else 60.0
        self._google_dns_cache[client_ip] = (is_valid, now + ttl)
        while len(self._google_dns_cache) > 2000:
            self._google_dns_cache.popitem(last=False)
        return is_valid

    @staticmethod
    def is_blocked_bot_ua(user_agent: str) -> bool:
        ua_lower = user_agent.lower()
        return any(bot in ua_lower for bot in _BLOCKED_BOT_UAS)

    def _record_window_hit(
        self,
        store: "OrderedDict[str, Deque[float]]",
        client_ip: str,
        now: float,
        window: int,
    ) -> int:
        dq = store.get(client_ip)
        if dq is None:
            dq = deque()
            store[client_ip] = dq
        else:
            store.move_to_end(client_ip)

        cutoff = now - window
        while dq and dq[0] <= cutoff:
            dq.popleft()
        dq.append(now)

        while len(store) > self._max_tracked_ips:
            store.popitem(last=False)

        return len(dq)

    def _record_ip_hit(self, client_ip: str, now: float) -> int:
        return self._record_window_hit(
            self._ip_windows,
            client_ip,
            now,
            self._settings.rate_window_seconds,
        )

    def check_contact_rate_limit(self, client_ip: str) -> bool:
        """Return True if this IP is within the hourly contact-form submission budget."""
        hits = self._record_window_hit(
            self._contact_windows,
            client_ip,
            self._now(),
            self._settings.contact_rate_window_seconds,
        )
        return hits <= self._settings.contact_rate_limit

    def _record_abuser(
        self,
        client_ip: str,
        user_agent: str,
        reason: str,
        count: int,
        *,
        xff: str = "",
        socket_ip: str = "",
    ) -> None:
        now = self._now()
        rec = self._abusers.get(client_ip)
        if rec is None:
            rec = {
                "ip": client_ip,
                "xff": xff[:180],
                "socketIp": socket_ip,
                "ua": user_agent[:180],
                "reason": reason,
                "blockedCount": 1,
                "windowHits": count,
                "lastLoggedAt": 0.0,
                "pendingLog": True,
            }
            self._abusers[client_ip] = rec
        else:
            self._abusers.move_to_end(client_ip)
            rec["xff"] = xff[:180]
            rec["socketIp"] = socket_ip
            rec["ua"] = user_agent[:180]
            rec["reason"] = reason
            rec["blockedCount"] += 1
            rec["windowHits"] = max(rec["windowHits"], count)
            rec["pendingLog"] = True

        while len(self._abusers) > self._max_abusers:
            self._abusers.popitem(last=False)

        if now - rec["lastLoggedAt"] >= self._settings.abuser_log_interval_seconds:
            self._emit_abuser_warning(rec, now)

    def _emit_abuser_warning(self, rec: Dict[str, Any], now: float) -> None:
        payload = {
            "event": "abuser_detected",
            "ip": rec["ip"],
            "xff": rec.get("xff", ""),
            "socketIp": rec.get("socketIp", ""),
            "userAgent": rec["ua"],
            "reason": rec["reason"],
            "blockedCount": rec["blockedCount"],
            "windowHits": rec["windowHits"],
        }
        logger.warning(json.dumps(payload, ensure_ascii=False))
        rec["lastLoggedAt"] = now
        rec["pendingLog"] = False

    def flush_abuser_logs(self) -> None:
        """Emit any unlogged abuser counts on container shutdown."""
        now = self._now()
        for rec in self._abusers.values():
            if rec.get("pendingLog"):
                self._emit_abuser_warning(rec, now)

    def _block_lookup(
        self,
        request: Request,
        *,
        client_ip: str,
        user_agent: str,
        reason: str,
        status_code: int,
        hits: int,
        has_valid_session: bool = False,
        show_challenge: bool = False,
    ) -> AccessDecision:
        xff = request.headers.get("x-forwarded-for", "")
        socket_ip = request.client.host if request.client and request.client.host else ""
        self._record_abuser(
            client_ip,
            user_agent,
            reason,
            hits,
            xff=xff,
            socket_ip=socket_ip,
        )
        logger.info(
            json.dumps(
                {
                    "event": "lookup_blocked",
                    "status": status_code,
                    "reason": reason,
                    "ip": client_ip,
                    "xff": xff[:180],
                    "socketIp": socket_ip,
                    "path": request.url.path[:120],
                    "userAgent": user_agent[:180],
                },
                ensure_ascii=False,
            )
        )
        return AccessDecision(
            allowed=False,
            reason=reason,
            has_valid_session=has_valid_session,
            status_code=status_code,
            remaining=0,
            show_challenge=show_challenge,
        )

    async def check_lookup_access(self, request: Request) -> AccessDecision:
        """Evaluate bot rules, Googlebot DNS allowlist, session cookie, and IP rate limit."""
        client_ip = extract_client_ip(request)
        user_agent = request.headers.get("user-agent", "")

        if self.is_blocked_bot_ua(user_agent):
            return self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="blocked_bot_ua",
                status_code=410,
                hits=1,
            )

        cookie_token = request.cookies.get(SESSION_COOKIE_NAME) or request.cookies.get(
            LEGACY_SESSION_COOKIE_NAME
        )
        has_session = self.verify_session_cookie(cookie_token, client_ip)

        if has_session:
            now = self._now()
            hits = self._record_ip_hit(client_ip, now)
            limit = self._settings.verified_limit_per_window
            if hits > limit:
                return self._block_lookup(
                    request,
                    client_ip=client_ip,
                    user_agent=user_agent,
                    reason="verified_rate_limit",
                    status_code=429,
                    hits=hits,
                    has_valid_session=True,
                )
            return AccessDecision(
                allowed=True,
                reason="valid_session",
                has_valid_session=True,
                status_code=200,
                remaining=max(0, limit - hits),
            )

        if await self.is_verified_googlebot(client_ip, user_agent):
            return AccessDecision(
                allowed=True,
                reason="verified_googlebot",
                is_googlebot=True,
                status_code=200,
            )

        now = self._now()
        if self.is_in_captcha_cooldown(client_ip, now=now):
            return self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="captcha_cooldown",
                status_code=429,
                hits=1,
            )

        hits = self._record_ip_hit(client_ip, now)

        unverified_limit = self._settings.unverified_limit_per_window
        if hits > unverified_limit:
            return self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="captcha_required",
                status_code=429,
                hits=hits,
                # Serve full challenge.html only on initial blocks; scrapers ignoring it get lightweight 429 text.
                show_challenge=(hits <= unverified_limit + 3),
            )

        return AccessDecision(
            allowed=True,
            reason="first_unverified_allowed",
            has_valid_session=False,
            status_code=200,
            remaining=max(0, unverified_limit - hits),
        )

    def is_in_captcha_cooldown(self, client_ip: str, *, now: Optional[float] = None) -> bool:
        """Return True if this IP recently failed reCAPTCHA and is still in cooldown."""
        current = self._now() if now is None else now
        exp = self._captcha_cooldowns.get(client_ip)
        if exp is None:
            return False
        if exp <= current:
            del self._captcha_cooldowns[client_ip]
            return False
        self._captcha_cooldowns.move_to_end(client_ip)
        return True

    def record_captcha_failure(self, client_ip: str) -> None:
        """Temporarily lock out an IP after failing reCAPTCHA to avoid repeat siteverify calls."""
        ttl = self._settings.captcha_fail_cooldown_seconds
        if ttl <= 0:
            return
        self._captcha_cooldowns[client_ip] = self._now() + ttl
        self._captcha_cooldowns.move_to_end(client_ip)
        while len(self._captcha_cooldowns) > self._max_tracked_ips:
            self._captcha_cooldowns.popitem(last=False)

    def check_captcha_verify_allowed(self, request: Request) -> Tuple[bool, str, int]:
        """Gate /api/v1/session/verify before calling Google siteverify."""
        client_ip = extract_client_ip(request)
        user_agent = request.headers.get("user-agent", "")

        if self.is_blocked_bot_ua(user_agent):
            self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="blocked_bot_ua",
                status_code=410,
                hits=1,
            )
            return False, "blocked_bot_ua", 410

        now = self._now()
        if self.is_in_captcha_cooldown(client_ip, now=now):
            self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="captcha_cooldown",
                status_code=429,
                hits=1,
            )
            return False, "captcha_cooldown", 429

        hits = self._record_window_hit(
            self._verify_windows,
            client_ip,
            now,
            self._settings.rate_window_seconds,
        )
        if hits > self._settings.verify_limit_per_window:
            self._block_lookup(
                request,
                client_ip=client_ip,
                user_agent=user_agent,
                reason="verify_rate_limit",
                status_code=429,
                hits=hits,
            )
            return False, "verify_rate_limit", 429

        return True, "ok", 200

    async def verify_recaptcha_v3(self, token: str, client_ip: str) -> Tuple[bool, float]:
        """Verify a reCAPTCHA v3 token with Google siteverify."""
        if not self.is_recaptcha_configured():
            return True, 1.0

        if not token:
            return False, 0.0

        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=5.0)

        resp = await self._http_client.post(
            "https://www.google.com/recaptcha/api/siteverify",
            data={
                "secret": self._settings.recaptcha_secret_key,
                "response": token,
                "remoteip": client_ip,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        success = bool(data.get("success", False))
        score = float(data.get("score", 0.0))
        return (success and score >= self._settings.recaptcha_min_score), score
