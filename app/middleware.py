"""Security headers, HTTPS enforcement, strict Origin CORS, and per-IP rate limiting."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from app.config import Settings

STRICT_SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "connect-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains; preload",
    "Cache-Control": "no-store",
}


def apply_security_headers(response: Response) -> Response:
    for header_name, header_val in STRICT_SECURITY_HEADERS.items():
        response.headers[header_name] = header_val
    return response


def get_effective_scheme(request: Request, trust_proxy: bool) -> str:
    """Determine request protocol honoring X-Forwarded-Proto ONLY when trust_proxy=True."""
    if trust_proxy:
        forwarded_proto = request.headers.get("X-Forwarded-Proto", "")
        if forwarded_proto:
            first_proto = forwarded_proto.split(",")[0].strip().lower()
            if first_proto in {"http", "https"}:
                return first_proto
    return request.url.scheme.lower()


def get_client_ip(request: Request, trust_proxy: bool) -> str:
    """Extract client IP honoring X-Forwarded-For ONLY when trust_proxy=True."""
    if trust_proxy:
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter returning (allowed, retry_after_seconds)."""

    def __init__(
        self,
        max_events: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_events = max_events
        self.window_seconds = window_seconds
        self.clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = deque()
            self._buckets[key] = bucket
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def check(self, key: str) -> tuple[bool, int]:
        """Inspect without recording an event (used for failed-auth lockout check)."""
        now = self.clock()
        with self._lock:
            bucket = self._prune(key, now)
            if len(bucket) >= self.max_events:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return False, retry_after
            return True, 0

    def allow(self, key: str) -> tuple[bool, int]:
        """Check and consume 1 unit if within limit."""
        now = self.clock()
        with self._lock:
            bucket = self._prune(key, now)
            if len(bucket) >= self.max_events:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return False, retry_after
            bucket.append(now)
            return True, 0

    def record_event(self, key: str) -> tuple[int, int]:
        """Record an event (e.g. failed auth attempt) and return (current_count, retry_after)."""
        now = self.clock()
        with self._lock:
            bucket = self._prune(key, now)
            bucket.append(now)
            if len(bucket) >= self.max_events:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                return len(bucket), retry_after
            return len(bucket), 0


class SecurityAndCorsMiddleware:
    """
    ASGI middleware enforcing:
    - HTTPS requirement on `/panel`, `/public/*`, and `/admin/*` in production
    - Strict single-origin CORS (`PUBLIC_BASE_URL`, no wildcards) on `/admin/*` and `/panel`
      (and zero CORS on `/webhook`)
    - Strict CSP, HSTS, X-Frame-Options, nosniff, no-referrer, and no-store headers
    """

    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings
        self.allowed_origin = settings.allowed_origin

    @staticmethod
    def _is_protected_ui_or_admin(path: str) -> bool:
        return (
            path == "/"
            or path == "/index.html"
            or path.startswith("/paginas/")
            or path == "/panel"
            or path.startswith("/panel/")
            or path.startswith("/public/")
            or path == "/admin"
            or path.startswith("/admin/")
        )

    @staticmethod
    def _is_catalog_document(path: str) -> bool:
        return path.startswith("/catalogos/")

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        path = request.url.path
        is_webhook = path == "/webhook" or path.startswith("/webhook/")
        is_admin = path == "/admin" or path.startswith("/admin/")
        is_panel = path == "/panel" or path.startswith("/panel/") or path.startswith("/public/")

        # 1. Enforce HTTPS on /panel and /admin/* in production
        if self.settings.is_production and (is_panel or is_admin):
            scheme = get_effective_scheme(request, self.settings.trust_proxy)
            if scheme != "https":
                if is_panel and request.method in {"GET", "HEAD"}:
                    host = request.headers.get("host", "")
                    if host:
                        target_url = f"https://{host}{request.url.path}"
                        if request.url.query:
                            target_url = f"{target_url}?{request.url.query}"
                        resp = apply_security_headers(RedirectResponse(url=target_url, status_code=308))
                        await resp(scope, receive, send)
                        return
                resp = apply_security_headers(
                    JSONResponse({"ok": False, "error": "Se requiere conexión HTTPS."}, status_code=403)
                )
                await resp(scope, receive, send)
                return

        # 2. Strict Origin CORS (never applied to /webhook)
        origin = request.headers.get("Origin")
        cors_headers: dict[str, str] = {}
        if not is_webhook and origin:
            if origin.rstrip("/") != self.allowed_origin:
                resp = JSONResponse({"ok": False, "error": "Origen CORS no permitido."}, status_code=403)
                if is_admin or is_panel:
                    apply_security_headers(resp)
                await resp(scope, receive, send)
                return

            cors_headers["Access-Control-Allow-Origin"] = self.allowed_origin
            cors_headers["Vary"] = "Origin"

            if request.method == "OPTIONS":
                preflight = Response(status_code=204)
                preflight.headers.update(cors_headers)
                preflight.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
                preflight.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
                preflight.headers["Access-Control-Max-Age"] = "600"
                if is_admin or is_panel:
                    apply_security_headers(preflight)
                await preflight(scope, receive, send)
                return

        should_add_sec_headers = self._is_protected_ui_or_admin(path)
        is_catalog_doc = self._is_catalog_document(path)

        async def _send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                existing_names = {k.decode("latin-1").lower() for k, _ in raw_headers}

                if should_add_sec_headers:
                    for h_name, h_val in STRICT_SECURITY_HEADERS.items():
                        if h_name.lower() not in existing_names:
                            raw_headers.append((h_name.lower().encode("latin-1"), h_val.encode("latin-1")))
                            existing_names.add(h_name.lower())
                elif is_catalog_doc:
                    for h_name, h_val in (
                        ("X-Content-Type-Options", "nosniff"),
                        ("Referrer-Policy", "no-referrer"),
                    ):
                        if h_name.lower() not in existing_names:
                            raw_headers.append((h_name.lower().encode("latin-1"), h_val.encode("latin-1")))
                            existing_names.add(h_name.lower())

                for c_name, c_val in cors_headers.items():
                    if c_name.lower() not in existing_names:
                        raw_headers.append((c_name.lower().encode("latin-1"), c_val.encode("latin-1")))

                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, _send_wrapper)
