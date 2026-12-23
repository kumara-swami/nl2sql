from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets


_SCRYPT_PREFIX = "scrypt"
_DKLEN = 32
_SALT_BYTES = 16
_UPPER_RE = re.compile(r"[A-Z]")
_LOWER_RE = re.compile(r"[a-z]")
_DIGIT_RE = re.compile(r"\d")
_SPECIAL_RE = re.compile(r"[^A-Za-z0-9\s]")


class PasswordPolicyError(ValueError):
    """Raised when a password violates minimum security requirements."""


def validate_password_policy(password: str, email: str | None = None) -> None:
    """Validate password strength before hashing and storage."""
    if not isinstance(password, str):
        raise PasswordPolicyError("Password must be a string.")
    if len(password) < 10:
        raise PasswordPolicyError("Password must be at least 10 characters long.")
    if len(password) > 128:
        raise PasswordPolicyError("Password must be at most 128 characters long.")
    if not password.strip():
        raise PasswordPolicyError("Password cannot be whitespace only.")
    if not _UPPER_RE.search(password):
        raise PasswordPolicyError("Password must include at least one uppercase letter.")
    if not _LOWER_RE.search(password):
        raise PasswordPolicyError("Password must include at least one lowercase letter.")
    if not _DIGIT_RE.search(password):
        raise PasswordPolicyError("Password must include at least one digit.")
    if not _SPECIAL_RE.search(password):
        raise PasswordPolicyError("Password must include at least one special character.")
    if email:
        local_part = email.split("@", 1)[0].strip().casefold()
        if len(local_part) >= 4 and local_part in password.casefold():
            raise PasswordPolicyError("Password must not contain your email username.")


def hash_password(
    password: str,
    *,
    n: int = 16384,
    r: int = 8,
    p: int = 1,
) -> str:
    """Hash password with OpenSSL-backed stdlib scrypt and per-user CSPRNG salt."""
    salt = secrets.token_bytes(_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=int(n),
        r=int(r),
        p=int(p),
        dklen=_DKLEN,
        maxmem=64 * 1024 * 1024,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    hash_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"{_SCRYPT_PREFIX}$n={int(n)},r={int(r)},p={int(p)}${salt_b64}${hash_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify password against stored scrypt hash using constant-time comparison."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != _SCRYPT_PREFIX:
        return False
    try:
        params = dict(item.split("=", 1) for item in parts[1].split(","))
        n = int(params["n"])
        r = int(params["r"])
        p = int(params["p"])
        salt = base64.urlsafe_b64decode(parts[2].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[3].encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, KeyError, TypeError):
        return False


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a URL-safe CSPRNG token (default: 256 bits of entropy)."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Compute SHA-256 hex digest of an opaque high-entropy bearer/refresh token."""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Constant-time string equality check."""
    return hmac.compare_digest(str(a or "").encode("utf-8"), str(b or "").encode("utf-8"))
