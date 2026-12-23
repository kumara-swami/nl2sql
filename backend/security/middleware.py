from __future__ import annotations

from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import re
import threading
import time
from typing import Any
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from config import AppSettings


request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)

_SECRET_KEY_RE = re.compile(
    r"(password|passwd|secret|token|authorization|cookie|api[_-]?key|credential|raw_rows)",
    re.IGNORECASE,
)
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def sanitize_log_value(key: str, value: Any) -> Any:
    if _SECRET_KEY_RE.search(str(key)):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: sanitize_log_value(k, v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_log_value(key, item) for item in value[:50]]
    return value


class JsonLogFormatter(logging.Formatter):
    """Structured JSON log formatter with request ID, user ID, and secret redaction."""

    _RESERVED = frozenset({
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
        "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
        "created", "msecs", "relativeCreated", "thread", "threadName",
        "processName", "process", "message", "asctime", "taskName",
    })

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
        }
        uid = user_id_var.get()
        if uid:
            payload["user_id"] = uid
        for key, value in record.__dict__.items():
            if key in self._RESERVED or key.startswith("_"):
                continue
            payload[key] = sanitize_log_value(key, value)
        if record.exc_info:
            payload["exception_type"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
        return json.dumps(payload, default=str)


def configure_logging(settings: AppSettings) -> None:
    """Configure root/application logging cleanly once."""
    root = logging.getLogger("nl_to_sql")
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        if settings.log_format == "json":
            handler.setFormatter(JsonLogFormatter())
        else:
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
            )
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            if settings.log_format == "json":
                handler.setFormatter(JsonLogFormatter())


def get_client_ip(request: Request, *, trusted_proxy_headers: bool = False) -> str:
    """Extract client IP safely without trusting spoofable headers unless configured."""
    if trusted_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "").strip()
        if forwarded:
            return forwarded.split(",", 1)[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter (single-instance)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}
        self._last_cleanup = time.monotonic()

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def check(self, key: str, limit: int, window_s: float = 60.0) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_s
        with self._lock:
            # Periodic opportunistic pruning to bound memory usage
            if now - self._last_cleanup > 300.0:
                stale_keys = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
                for k in stale_keys:
                    self._hits.pop(k, None)
                self._last_cleanup = now

            bucket = self._hits.get(key)
            if bucket is None:
                bucket = deque()
                self._hits[key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_s - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assign X-Request-ID, enforce body-size cap, log status/latency, sanitize crashes."""

    def __init__(
        self,
        app,
        settings: AppSettings,
        rate_limiter: SlidingWindowRateLimiter,
        logger: logging.Logger,
    ):
        super().__init__(app)
        self.settings = settings
        self.rate_limiter = rate_limiter
        self.logger = logger

    def _classify_rate_limit(self, path: str, method: str) -> tuple[str, int] | None:
        if path in {"/health", "/health/live", "/health/ready", "/"}:
            return None
        if path.startswith("/auth/login") or path.startswith("/auth/register") or path.startswith("/auth/refresh"):
            return ("auth", self.settings.rate_limit_auth_per_min)
        if path.startswith("/upload"):
            return ("upload", self.settings.rate_limit_upload_per_min)
        if method == "POST" and (path == "/query" or path.endswith("/messages")):
            return ("query", self.settings.rate_limit_query_per_min)
        return ("default", self.settings.rate_limit_default_per_min)

    async def dispatch(self, request: Request, call_next):
        incoming_id = request.headers.get("x-request-id", "").strip()
        req_id = incoming_id if _SAFE_REQUEST_ID_RE.match(incoming_id) else uuid4().hex
        token_rid = request_id_var.set(req_id)
        token_uid = user_id_var.set(None)
        started = time.perf_counter()
        client_ip = get_client_ip(
            request,
            trusted_proxy_headers=self.settings.trusted_proxy_headers,
        )
        path = request.url.path
        method = request.method

        try:
            # 1. Request body Content-Length cap
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    length_val = int(content_length)
                except ValueError:
                    return JSONResponse(
                        status_code=400,
                        content={"success": False, "detail": "Invalid Content-Length header.", "request_id": req_id},
                    )
                if length_val > self.settings.max_request_body_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "success": False,
                            "detail": "Request payload exceeds maximum allowed size.",
                            "request_id": req_id,
                        },
                    )

            # 2. Sliding-window rate limiting (skip CORS preflight)
            if self.settings.rate_limit_enabled and method != "OPTIONS":
                bucket_spec = self._classify_rate_limit(path, method)
                if bucket_spec is not None:
                    bucket_name, limit = bucket_spec
                    allowed, retry_after = self.rate_limiter.check(
                        f"{bucket_name}:{client_ip}",
                        limit=limit,
                        window_s=60.0,
                    )
                    if not allowed:
                        self.logger.warning(
                            "rate_limit_exceeded",
                            extra={
                                "event": "rate_limit_exceeded",
                                "bucket": bucket_name,
                                "path": path,
                                "method": method,
                                "client_ip": client_ip,
                                "retry_after_s": retry_after,
                            },
                        )
                        return JSONResponse(
                            status_code=429,
                            headers={
                                "Retry-After": str(retry_after),
                                "X-Request-ID": req_id,
                            },
                            content={
                                "success": False,
                                "error_category": "rate_limited",
                                "detail": "Too many requests. Please slow down and try again.",
                                "retry_after_seconds": retry_after,
                                "request_id": req_id,
                            },
                        )

            response = await call_next(request)
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            response.headers["X-Request-ID"] = req_id

            # Security headers
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            if not path.startswith(("/docs", "/redoc")):
                response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
            if path.startswith(("/auth/", "/admin/")):
                response.headers["Cache-Control"] = "no-store"
                response.headers["Pragma"] = "no-cache"
            if self.settings.is_production or self.settings.cookie_secure:
                response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

            self.logger.info(
                "http_request",
                extra={
                    "event": "http_request",
                    "method": method,
                    "path": path,
                    "status_code": response.status_code,
                    "latency_ms": latency_ms,
                    "client_ip": client_ip,
                },
            )
            return response
        except Exception:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            self.logger.exception(
                "unhandled_exception",
                extra={
                    "event": "unhandled_exception",
                    "method": method,
                    "path": path,
                    "latency_ms": latency_ms,
                    "client_ip": client_ip,
                },
            )
            return JSONResponse(
                status_code=500,
                headers={"X-Request-ID": req_id},
                content={
                    "success": False,
                    "error_category": "internal_error",
                    "detail": "An internal server error occurred.",
                    "request_id": req_id,
                },
            )
        finally:
            request_id_var.reset(token_rid)
            user_id_var.reset(token_uid)
