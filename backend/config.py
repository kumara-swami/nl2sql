from __future__ import annotations

from dataclasses import dataclass
import os
from urllib.parse import urlparse


VALID_APP_ENVS = frozenset({"development", "staging", "production", "test"})
VALID_SAMESITE = frozenset({"lax", "strict", "none"})
VALID_LOG_FORMATS = frozenset({"json", "text"})


class ConfigurationError(RuntimeError):
    """Raised when mandatory or security-critical configuration is invalid."""


def _parse_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().casefold()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"Invalid boolean value for {name}: expected true/false.")


def _parse_int(name: str, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid integer value for {name}.") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}.")
    if maximum is not None and value > maximum:
        raise ConfigurationError(f"{name} must be <= {maximum}.")
    return value


def _parse_float(name: str, default: float, minimum: float = 0.01) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Invalid float value for {name}.") from exc
    if value < minimum:
        raise ConfigurationError(f"{name} must be >= {minimum}.")
    return value


def _parse_origins(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = raw.strip()
    if not cleaned:
        return default
    origins = tuple(item.strip().rstrip("/") for item in cleaned.split(",") if item.strip())
    return origins or default


@dataclass(frozen=True)
class AppSettings:
    """Centralized, validated runtime settings for the NL-to-SQL backend."""

    app_env: str
    cors_allowed_origins: tuple[str, ...]
    cors_allow_credentials: bool
    auth_enabled: bool
    allow_public_registration: bool
    access_token_ttl_minutes: int
    refresh_token_ttl_days: int
    cookie_secure: bool
    cookie_samesite: str
    refresh_cookie_name: str
    max_login_failures: int
    lockout_minutes: int
    scrypt_n: int
    scrypt_r: int
    scrypt_p: int
    max_request_body_bytes: int
    rate_limit_enabled: bool
    rate_limit_default_per_min: int
    rate_limit_auth_per_min: int
    rate_limit_upload_per_min: int
    rate_limit_query_per_min: int
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_s: float
    ollama_num_ctx: int
    ollama_keep_alive: str
    expose_docs: bool
    log_level: str
    log_format: str
    trusted_proxy_headers: bool
    admin_bootstrap_email: str | None
    admin_bootstrap_password: str | None
    admin_bootstrap_name: str

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_staging(self) -> bool:
        return self.app_env == "staging"


def _is_localhost_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").casefold()
        return host in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


def validate_settings(settings: AppSettings) -> AppSettings:
    """Validate mandatory and security-critical environment invariants."""
    if settings.app_env not in VALID_APP_ENVS:
        raise ConfigurationError(
            f"APP_ENV must be one of {sorted(VALID_APP_ENVS)}."
        )

    if settings.cookie_samesite not in VALID_SAMESITE:
        raise ConfigurationError(
            f"COOKIE_SAMESITE must be one of {sorted(VALID_SAMESITE)}."
        )

    if settings.log_format not in VALID_LOG_FORMATS:
        raise ConfigurationError(
            f"LOG_FORMAT must be one of {sorted(VALID_LOG_FORMATS)}."
        )

    # Validate CORS allowlist
    if not settings.cors_allowed_origins:
        raise ConfigurationError("CORS_ALLOWED_ORIGINS must specify at least one origin.")
    for origin in settings.cors_allowed_origins:
        if origin == "*":
            if settings.is_production or settings.is_staging:
                raise ConfigurationError("Wildcard CORS origin '*' is forbidden in staging/production.")
            if settings.cors_allow_credentials:
                raise ConfigurationError("CORS wildcard '*' cannot be combined with allow_credentials=true.")
            continue
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ConfigurationError(f"Invalid CORS origin URL: '{origin}'.")
        if settings.is_production and parsed.scheme != "https":
            raise ConfigurationError("Production CORS origins must use HTTPS.")
        if settings.is_production and _is_localhost_url(origin):
            raise ConfigurationError("Production CORS_ALLOWED_ORIGINS must not contain localhost URLs.")

    # Validate auth invariants
    if (settings.is_production or settings.is_staging) and not settings.auth_enabled:
        raise ConfigurationError("AUTH_ENABLED cannot be false in staging or production.")
    if settings.is_production and not settings.cookie_secure:
        raise ConfigurationError("COOKIE_SECURE must be true in production.")
    if settings.cookie_samesite == "none" and not settings.cookie_secure:
        raise ConfigurationError("COOKIE_SAMESITE=none requires COOKIE_SECURE=true.")

    # Validate Ollama URL
    parsed_ollama = urlparse(settings.ollama_base_url)
    if parsed_ollama.scheme not in {"http", "https"} or not parsed_ollama.netloc:
        raise ConfigurationError("OLLAMA_BASE_URL must be a valid http:// or https:// URL.")
    if not settings.ollama_model.strip():
        raise ConfigurationError("OLLAMA_MODEL must not be empty.")
    if settings.is_production and not os.getenv("OLLAMA_BASE_URL", "").strip():
        raise ConfigurationError("OLLAMA_BASE_URL must be explicitly set in production.")
    if settings.is_production and _is_localhost_url(settings.ollama_base_url):
        raise ConfigurationError(
            "Production OLLAMA_BASE_URL must point to a configured model service host, not localhost."
        )

    # Validate bootstrap admin completeness
    if bool(settings.admin_bootstrap_email) != bool(settings.admin_bootstrap_password):
        raise ConfigurationError(
            "Both ADMIN_BOOTSTRAP_EMAIL and ADMIN_BOOTSTRAP_PASSWORD must be set together."
        )

    return settings


def get_settings(*, strict: bool = True) -> AppSettings:
    """Build AppSettings from environment variables and validate invariants."""
    app_env = os.getenv("APP_ENV", "development").strip().casefold() or "development"
    default_origins = (
        ("http://localhost:5173", "http://127.0.0.1:5173")
        if app_env in {"development", "test"}
        else ()
    )
    cors_origins = _parse_origins(os.getenv("CORS_ALLOWED_ORIGINS", ""), default_origins)
    default_cookie_secure = app_env in {"production", "staging"}
    default_expose_docs = app_env in {"development", "test"}
    default_ollama_url = (
        "http://localhost:11434" if app_env in {"development", "test"} else ""
    )
    ollama_base_url = os.getenv("OLLAMA_BASE_URL", default_ollama_url).strip().rstrip("/")
    bootstrap_email = os.getenv("ADMIN_BOOTSTRAP_EMAIL", "").strip() or None
    bootstrap_password = os.getenv("ADMIN_BOOTSTRAP_PASSWORD", "").strip() or None

    settings = AppSettings(
        app_env=app_env,
        cors_allowed_origins=cors_origins,
        cors_allow_credentials=_parse_bool("CORS_ALLOW_CREDENTIALS", True),
        auth_enabled=_parse_bool("AUTH_ENABLED", True),
        allow_public_registration=_parse_bool("ALLOW_PUBLIC_REGISTRATION", True),
        access_token_ttl_minutes=_parse_int("ACCESS_TOKEN_TTL_MINUTES", 30, minimum=1, maximum=1440),
        refresh_token_ttl_days=_parse_int("REFRESH_TOKEN_TTL_DAYS", 7, minimum=1, maximum=90),
        cookie_secure=_parse_bool("COOKIE_SECURE", default_cookie_secure),
        cookie_samesite=(os.getenv("COOKIE_SAMESITE", "lax").strip().casefold() or "lax"),
        refresh_cookie_name=(os.getenv("REFRESH_COOKIE_NAME", "nl2sql_refresh").strip() or "nl2sql_refresh"),
        max_login_failures=_parse_int("AUTH_MAX_LOGIN_FAILURES", 5, minimum=1, maximum=50),
        lockout_minutes=_parse_int("AUTH_LOCKOUT_MINUTES", 15, minimum=1, maximum=1440),
        scrypt_n=_parse_int("AUTH_SCRYPT_N", 16384, minimum=1024, maximum=1048576),
        scrypt_r=_parse_int("AUTH_SCRYPT_R", 8, minimum=1, maximum=64),
        scrypt_p=_parse_int("AUTH_SCRYPT_P", 1, minimum=1, maximum=16),
        max_request_body_bytes=_parse_int(
            "MAX_REQUEST_BODY_BYTES",
            30 * 1024 * 1024,
            minimum=1024,
            maximum=200 * 1024 * 1024,
        ),
        rate_limit_enabled=_parse_bool("RATE_LIMIT_ENABLED", True),
        rate_limit_default_per_min=_parse_int("RATE_LIMIT_DEFAULT_PER_MIN", 120, minimum=1),
        rate_limit_auth_per_min=_parse_int("RATE_LIMIT_AUTH_PER_MIN", 20, minimum=1),
        rate_limit_upload_per_min=_parse_int("RATE_LIMIT_UPLOAD_PER_MIN", 20, minimum=1),
        rate_limit_query_per_min=_parse_int("RATE_LIMIT_QUERY_PER_MIN", 30, minimum=1),
        ollama_base_url=ollama_base_url,
        ollama_model=(os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b").strip() or "qwen2.5:1.5b"),
        ollama_timeout_s=_parse_float("OLLAMA_TIMEOUT_S", 120.0, minimum=1.0),
        ollama_num_ctx=_parse_int("OLLAMA_NUM_CTX", 4096, minimum=512, maximum=32768),
        ollama_keep_alive=(os.getenv("OLLAMA_KEEP_ALIVE", "15m").strip() or "15m"),
        expose_docs=_parse_bool("EXPOSE_API_DOCS", default_expose_docs),
        log_level=(os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"),
        log_format=(os.getenv("LOG_FORMAT", "json").strip().casefold() or "json"),
        trusted_proxy_headers=_parse_bool("TRUSTED_PROXY_HEADERS", False),
        admin_bootstrap_email=bootstrap_email,
        admin_bootstrap_password=bootstrap_password,
        admin_bootstrap_name=(os.getenv("ADMIN_BOOTSTRAP_NAME", "Administrator").strip() or "Administrator"),
    )
    return validate_settings(settings) if strict else settings
