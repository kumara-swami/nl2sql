from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    and_,
    create_engine,
    delete,
    desc,
    func,
    select,
    update,
)
from sqlalchemy.pool import NullPool

from config import AppSettings
from .passwords import (
    PasswordPolicyError,
    generate_opaque_token,
    hash_password,
    hash_token,
    validate_password_policy,
    verify_password,
)


_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[^@\s]{2,24}$")

VALID_GLOBAL_ROLES = frozenset({"admin", "user"})
VALID_USER_STATUSES = frozenset({"active", "disabled", "locked"})
VALID_WORKSPACE_ROLES = frozenset({"owner", "member"})


class AuthError(RuntimeError):
    """Authentication failure (maps to HTTP 401)."""


class AuthorizationError(PermissionError):
    """Authorization failure (maps to HTTP 403)."""


class AuthConflictError(RuntimeError):
    """Registration/membership conflict (maps to HTTP 409)."""


class AuthNotFoundError(LookupError):
    """Requested user/membership not found (maps to HTTP 404)."""


class AuthValidationError(ValueError):
    """Invalid user/auth payload (maps to HTTP 400)."""


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: str
    email: str
    display_name: str
    global_role: str
    status: str
    session_id: str

    @property
    def is_admin(self) -> bool:
        return self.global_role == "admin"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "email": self.email,
            "display_name": self.display_name,
            "global_role": self.global_role,
            "status": self.status,
        }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _normalize_email(email: str) -> str:
    cleaned = str(email or "").strip().casefold()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise AuthValidationError("Please provide a valid email address.")
    return cleaned


class AuthService:
    """
    Persistent user, session, workspace-membership RBAC, and audit-event store.

    Shares ``registry.db`` with ``DatasetRegistry`` so authentication, RBAC,
    and workspace metadata back up and restore atomically in single-instance
    SQLite deployments. Only scrypt password hashes and SHA-256 token digests
    are persisted — never plaintext passwords or raw tokens.
    """

    def __init__(self, registry_path_getter, settings: AppSettings):
        self._registry_path_getter = registry_path_getter
        self.settings = settings
        self._metadata = MetaData()

        self._users = Table(
            "users",
            self._metadata,
            Column("user_id", String(64), primary_key=True),
            Column("email", String(254), unique=True, nullable=False),
            Column("display_name", String(128), nullable=False),
            Column("password_hash", Text, nullable=False),
            Column("global_role", String(16), nullable=False, default="user"),
            Column("status", String(16), nullable=False, default="active"),
            Column("failed_login_attempts", Integer, nullable=False, default=0),
            Column("locked_until", String(64), nullable=True),
            Column("created_at", String(64), nullable=False),
            Column("updated_at", String(64), nullable=False),
            Column("last_login_at", String(64), nullable=True),
        )
        self._workspace_members = Table(
            "workspace_members",
            self._metadata,
            Column("workspace_id", String(64), primary_key=True),
            Column(
                "user_id",
                String(64),
                ForeignKey("users.user_id", ondelete="CASCADE"),
                primary_key=True,
            ),
            Column("role", String(16), nullable=False, default="member"),
            Column("added_by", String(64), nullable=True),
            Column("created_at", String(64), nullable=False),
        )
        self._sessions = Table(
            "auth_sessions",
            self._metadata,
            Column("session_id", String(64), primary_key=True),
            Column(
                "user_id",
                String(64),
                ForeignKey("users.user_id", ondelete="CASCADE"),
                nullable=False,
            ),
            Column("access_token_hash", String(64), unique=True, nullable=False),
            Column("refresh_token_hash", String(64), unique=True, nullable=False),
            Column("access_expires_at", String(64), nullable=False),
            Column("refresh_expires_at", String(64), nullable=False),
            Column("revoked_at", String(64), nullable=True),
            Column("created_at", String(64), nullable=False),
            Column("last_used_at", String(64), nullable=False),
            Column("user_agent", String(256), nullable=True),
            Column("client_ip", String(64), nullable=True),
        )
        self._audit_events = Table(
            "audit_events",
            self._metadata,
            Column("event_id", String(64), primary_key=True),
            Column("timestamp", String(64), nullable=False),
            Column("request_id", String(64), nullable=True),
            Column("user_id", String(64), nullable=True),
            Column("action", String(64), nullable=False),
            Column("resource_type", String(64), nullable=True),
            Column("resource_id", String(128), nullable=True),
            Column("workspace_id", String(64), nullable=True),
            Column("outcome", String(16), nullable=False),
            Column("client_ip", String(64), nullable=True),
            Column("metadata_json", Text, nullable=True),
        )
        self._initialized_path: Path | None = None
        # Dummy hash for uniform-time comparison when login email does not exist
        self._dummy_hash = hash_password(
            f"Dummy!{generate_opaque_token(12)}",
            n=self.settings.scrypt_n,
            r=self.settings.scrypt_r,
            p=self.settings.scrypt_p,
        )

    def _get_engine(self):
        reg_path = Path(self._registry_path_getter()).resolve()
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        return create_engine(
            f"sqlite:///{reg_path}",
            poolclass=NullPool,
            connect_args={"timeout": 15.0},
        )

    def initialize(self) -> None:
        reg_path = Path(self._registry_path_getter()).resolve()
        if self._initialized_path == reg_path and reg_path.exists():
            return
        engine = self._get_engine()
        try:
            self._metadata.create_all(engine)
            self._initialized_path = reg_path
        finally:
            engine.dispose()

    def count_users(self) -> int:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                return int(conn.execute(select(func.count()).select_from(self._users)).scalar_one())
        finally:
            engine.dispose()

    def bootstrap_admin_if_configured(self) -> dict[str, Any] | None:
        email = self.settings.admin_bootstrap_email
        password = self.settings.admin_bootstrap_password
        if not email or not password:
            return None
        if self.count_users() > 0:
            return None
        return self.create_user(
            email=email,
            password=password,
            display_name=self.settings.admin_bootstrap_name,
            global_role="admin",
        )

    def create_user(
        self,
        *,
        email: str,
        password: str,
        display_name: str | None = None,
        global_role: str = "user",
    ) -> dict[str, Any]:
        self.initialize()
        norm_email = _normalize_email(email)
        try:
            validate_password_policy(password, email=norm_email)
        except PasswordPolicyError as exc:
            raise AuthValidationError(str(exc)) from exc

        role = str(global_role or "user").strip().casefold()
        if role not in VALID_GLOBAL_ROLES:
            raise AuthValidationError(f"Invalid global role '{role}'.")

        clean_name = (display_name or norm_email.split("@", 1)[0]).strip()[:128]
        if not clean_name:
            raise AuthValidationError("Display name cannot be empty.")

        pw_hash = hash_password(
            password,
            n=self.settings.scrypt_n,
            r=self.settings.scrypt_r,
            p=self.settings.scrypt_p,
        )
        now = _iso(_utc_now())
        user_id = f"usr_{uuid4().hex[:12]}"

        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                exists = conn.execute(
                    select(self._users.c.user_id).where(self._users.c.email == norm_email)
                ).first()
                if exists is not None:
                    raise AuthConflictError("An account with this email already exists.")
                conn.execute(
                    self._users.insert().values(
                        user_id=user_id,
                        email=norm_email,
                        display_name=clean_name,
                        password_hash=pw_hash,
                        global_role=role,
                        status="active",
                        failed_login_attempts=0,
                        locked_until=None,
                        created_at=now,
                        updated_at=now,
                        last_login_at=None,
                    )
                )
            return self.get_user_by_id(user_id)
        finally:
            engine.dispose()

    def register_user(
        self,
        *,
        email: str,
        password: str,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        """Register a user; promotes ONLY the very first user on an empty DB to admin."""
        if not self.settings.allow_public_registration:
            raise AuthorizationError("Public registration is disabled by server configuration.")
        is_first_user = self.count_users() == 0
        role = "admin" if is_first_user else "user"
        return self.create_user(
            email=email,
            password=password,
            display_name=display_name,
            global_role=role,
        )

    def get_user_by_id(self, user_id: str) -> dict[str, Any]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(
                        self._users.c.user_id,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                        self._users.c.failed_login_attempts,
                        self._users.c.locked_until,
                        self._users.c.created_at,
                        self._users.c.updated_at,
                        self._users.c.last_login_at,
                    ).where(self._users.c.user_id == user_id)
                ).mappings().first()
            if row is None:
                raise AuthNotFoundError("User not found.")
            return dict(row)
        finally:
            engine.dispose()

    def list_users(self, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    select(
                        self._users.c.user_id,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                        self._users.c.failed_login_attempts,
                        self._users.c.locked_until,
                        self._users.c.created_at,
                        self._users.c.updated_at,
                        self._users.c.last_login_at,
                    )
                    .order_by(self._users.c.created_at)
                    .limit(limit)
                    .offset(offset)
                ).mappings().all()
            return [dict(r) for r in rows]
        finally:
            engine.dispose()

    def update_user_status(self, user_id: str, status: str) -> dict[str, Any]:
        self.initialize()
        clean_status = str(status or "").strip().casefold()
        if clean_status not in VALID_USER_STATUSES:
            raise AuthValidationError(f"Invalid status '{clean_status}'.")
        now = _iso(_utc_now())
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                exists = conn.execute(
                    select(self._users.c.user_id).where(self._users.c.user_id == user_id)
                ).first()
                if exists is None:
                    raise AuthNotFoundError("User not found.")
                values: dict[str, Any] = {"status": clean_status, "updated_at": now}
                if clean_status == "active":
                    values["failed_login_attempts"] = 0
                    values["locked_until"] = None
                conn.execute(
                    update(self._users)
                    .where(self._users.c.user_id == user_id)
                    .values(**values)
                )
                if clean_status in {"disabled", "locked"}:
                    conn.execute(
                        update(self._sessions)
                        .where(
                            and_(
                                self._sessions.c.user_id == user_id,
                                self._sessions.c.revoked_at.is_(None),
                            )
                        )
                        .values(revoked_at=now)
                    )
            return self.get_user_by_id(user_id)
        finally:
            engine.dispose()

    def update_user_global_role(self, user_id: str, global_role: str) -> dict[str, Any]:
        self.initialize()
        clean_role = str(global_role or "").strip().casefold()
        if clean_role not in VALID_GLOBAL_ROLES:
            raise AuthValidationError(f"Invalid global role '{clean_role}'.")
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                res = conn.execute(
                    update(self._users)
                    .where(self._users.c.user_id == user_id)
                    .values(global_role=clean_role, updated_at=_iso(_utc_now()))
                )
                if res.rowcount == 0:
                    raise AuthNotFoundError("User not found.")
            return self.get_user_by_id(user_id)
        finally:
            engine.dispose()

    def authenticate(
        self,
        *,
        email: str,
        password: str,
        user_agent: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        try:
            norm_email = _normalize_email(email)
        except AuthValidationError as exc:
            verify_password(str(password or ""), self._dummy_hash)
            raise AuthError("Invalid email or password.") from exc

        now_dt = _utc_now()
        now_iso = _iso(now_dt)
        auth_error_msg: str | None = None
        result_payload: dict[str, Any] | None = None
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                user_row = conn.execute(
                    select(self._users).where(self._users.c.email == norm_email)
                ).mappings().first()

                if user_row is None:
                    verify_password(str(password or ""), self._dummy_hash)
                    auth_error_msg = "Invalid email or password."
                elif user_row["status"] == "disabled":
                    auth_error_msg = "This account is disabled."
                else:
                    locked_until = _parse_iso(user_row["locked_until"])
                    if locked_until is not None and locked_until > now_dt:
                        auth_error_msg = "This account is temporarily locked due to failed login attempts."
                    elif not verify_password(str(password or ""), user_row["password_hash"]):
                        attempts = int(user_row["failed_login_attempts"] or 0) + 1
                        updates: dict[str, Any] = {
                            "failed_login_attempts": attempts,
                            "updated_at": now_iso,
                        }
                        if attempts >= self.settings.max_login_failures:
                            updates["locked_until"] = _iso(
                                now_dt + timedelta(minutes=self.settings.lockout_minutes)
                            )
                            updates["status"] = "locked"
                        conn.execute(
                            update(self._users)
                            .where(self._users.c.user_id == user_row["user_id"])
                            .values(**updates)
                        )
                        auth_error_msg = "Invalid email or password."
                    else:
                        # Clear lockout counter on success
                        conn.execute(
                            update(self._users)
                            .where(self._users.c.user_id == user_row["user_id"])
                            .values(
                                failed_login_attempts=0,
                                locked_until=None,
                                status="active",
                                last_login_at=now_iso,
                                updated_at=now_iso,
                            )
                        )
                        tokens = self._issue_session_locked(
                            conn=conn,
                            user_id=user_row["user_id"],
                            now_dt=now_dt,
                            user_agent=user_agent,
                            client_ip=client_ip,
                        )
                        result_payload = {
                            **tokens,
                            "user": {
                                "user_id": user_row["user_id"],
                                "email": user_row["email"],
                                "display_name": user_row["display_name"],
                                "global_role": user_row["global_role"],
                                "status": "active",
                            },
                        }
            # Raise strictly AFTER engine.begin() commits failed-attempt/lockout updates!
            if auth_error_msg is not None:
                raise AuthError(auth_error_msg)
            return result_payload  # type: ignore[return-value]
        finally:
            engine.dispose()

    def _issue_session_locked(
        self,
        *,
        conn,
        user_id: str,
        now_dt: datetime,
        user_agent: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        access_token = generate_opaque_token(32)
        refresh_token = generate_opaque_token(32)
        access_exp = now_dt + timedelta(minutes=self.settings.access_token_ttl_minutes)
        refresh_exp = now_dt + timedelta(days=self.settings.refresh_token_ttl_days)
        session_id = f"ses_{uuid4().hex[:16]}"
        now_iso = _iso(now_dt)

        conn.execute(
            self._sessions.insert().values(
                session_id=session_id,
                user_id=user_id,
                access_token_hash=hash_token(access_token),
                refresh_token_hash=hash_token(refresh_token),
                access_expires_at=_iso(access_exp),
                refresh_expires_at=_iso(refresh_exp),
                revoked_at=None,
                created_at=now_iso,
                last_used_at=now_iso,
                user_agent=(user_agent or "")[:256] or None,
                client_ip=(client_ip or "")[:64] or None,
            )
        )
        return {
            "session_id": session_id,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": int(self.settings.access_token_ttl_minutes * 60),
            "access_expires_at": _iso(access_exp),
            "refresh_expires_at": _iso(refresh_exp),
        }

    def issue_session_for_user(
        self,
        user_id: str,
        *,
        user_agent: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        now_dt = _utc_now()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                user_row = conn.execute(
                    select(self._users).where(self._users.c.user_id == user_id)
                ).mappings().first()
                if user_row is None or user_row["status"] != "active":
                    raise AuthError("User account is not active.")
                tokens = self._issue_session_locked(
                    conn=conn,
                    user_id=user_id,
                    now_dt=now_dt,
                    user_agent=user_agent,
                    client_ip=client_ip,
                )
            return {
                **tokens,
                "user": {
                    "user_id": user_row["user_id"],
                    "email": user_row["email"],
                    "display_name": user_row["display_name"],
                    "global_role": user_row["global_role"],
                    "status": user_row["status"],
                },
            }
        finally:
            engine.dispose()

    def verify_access_token(self, access_token: str) -> AuthenticatedUser:
        if not access_token or len(access_token) < 16:
            raise AuthError("Authentication required.")
        self.initialize()
        token_digest = hash_token(access_token)
        now_dt = _utc_now()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    select(
                        self._sessions.c.session_id,
                        self._sessions.c.access_expires_at,
                        self._sessions.c.revoked_at,
                        self._sessions.c.last_used_at,
                        self._users.c.user_id,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                    )
                    .select_from(
                        self._sessions.join(
                            self._users,
                            self._sessions.c.user_id == self._users.c.user_id,
                        )
                    )
                    .where(self._sessions.c.access_token_hash == token_digest)
                ).mappings().first()

                if row is None:
                    raise AuthError("Invalid authentication token.")
                if row["revoked_at"] is not None:
                    raise AuthError("Session has been revoked.")
                exp_dt = _parse_iso(row["access_expires_at"])
                if exp_dt is None or exp_dt <= now_dt:
                    raise AuthError("Authentication token has expired.")
                if row["status"] != "active":
                    raise AuthError("User account is inactive.")

                last_used_dt = _parse_iso(row["last_used_at"])
                if last_used_dt is None or (now_dt - last_used_dt).total_seconds() >= 60.0:
                    conn.execute(
                        update(self._sessions)
                        .where(self._sessions.c.session_id == row["session_id"])
                        .values(last_used_at=_iso(now_dt))
                    )
            return AuthenticatedUser(
                user_id=row["user_id"],
                email=row["email"],
                display_name=row["display_name"],
                global_role=row["global_role"],
                status=row["status"],
                session_id=row["session_id"],
            )
        finally:
            engine.dispose()

    def refresh_session(
        self,
        refresh_token: str,
        *,
        user_agent: str | None = None,
        client_ip: str | None = None,
    ) -> dict[str, Any]:
        """Rotate refresh token atomically; revokes old session."""
        if not refresh_token or len(refresh_token) < 16:
            raise AuthError("Invalid refresh token.")
        self.initialize()
        digest = hash_token(refresh_token)
        now_dt = _utc_now()
        now_iso = _iso(now_dt)
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    select(
                        self._sessions.c.session_id,
                        self._sessions.c.user_id,
                        self._sessions.c.refresh_expires_at,
                        self._sessions.c.revoked_at,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                    )
                    .select_from(
                        self._sessions.join(
                            self._users,
                            self._sessions.c.user_id == self._users.c.user_id,
                        )
                    )
                    .where(self._sessions.c.refresh_token_hash == digest)
                ).mappings().first()

                if row is None or row["revoked_at"] is not None:
                    raise AuthError("Refresh token is invalid or revoked.")
                exp_dt = _parse_iso(row["refresh_expires_at"])
                if exp_dt is None or exp_dt <= now_dt:
                    raise AuthError("Refresh token has expired.")
                if row["status"] != "active":
                    raise AuthError("User account is inactive.")

                conn.execute(
                    update(self._sessions)
                    .where(self._sessions.c.session_id == row["session_id"])
                    .values(revoked_at=now_iso)
                )
                tokens = self._issue_session_locked(
                    conn=conn,
                    user_id=row["user_id"],
                    now_dt=now_dt,
                    user_agent=user_agent,
                    client_ip=client_ip,
                )
            return {
                **tokens,
                "user": {
                    "user_id": row["user_id"],
                    "email": row["email"],
                    "display_name": row["display_name"],
                    "global_role": row["global_role"],
                    "status": row["status"],
                },
            }
        finally:
            engine.dispose()

    def revoke_session_by_id(self, session_id: str) -> None:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    update(self._sessions)
                    .where(
                        and_(
                            self._sessions.c.session_id == session_id,
                            self._sessions.c.revoked_at.is_(None),
                        )
                    )
                    .values(revoked_at=_iso(_utc_now()))
                )
        finally:
            engine.dispose()

    def revoke_session_by_refresh_token(self, refresh_token: str) -> None:
        if not refresh_token:
            return
        self.initialize()
        digest = hash_token(refresh_token)
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    update(self._sessions)
                    .where(
                        and_(
                            self._sessions.c.refresh_token_hash == digest,
                            self._sessions.c.revoked_at.is_(None),
                        )
                    )
                    .values(revoked_at=_iso(_utc_now()))
                )
        finally:
            engine.dispose()

    def expire_session_for_testing(self, session_id: str) -> None:
        """Move a session's access expiry into the past (used strictly in unit tests)."""
        self.initialize()
        past = _iso(_utc_now() - timedelta(minutes=5))
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                conn.execute(
                    update(self._sessions)
                    .where(self._sessions.c.session_id == session_id)
                    .values(access_expires_at=past)
                )
        finally:
            engine.dispose()

    # ------------------------------------------------------------
    # Workspace Membership & RBAC
    # ------------------------------------------------------------

    def set_workspace_member(
        self,
        *,
        workspace_id: str,
        user_id: str,
        role: str,
        added_by: str | None = None,
    ) -> dict[str, Any]:
        self.initialize()
        clean_role = str(role or "").strip().casefold()
        if clean_role not in VALID_WORKSPACE_ROLES:
            raise AuthValidationError(f"Invalid workspace role '{clean_role}'. Use 'owner' or 'member'.")
        # Ensure user exists
        user = self.get_user_by_id(user_id)
        now = _iso(_utc_now())
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                existing = conn.execute(
                    select(self._workspace_members).where(
                        and_(
                            self._workspace_members.c.workspace_id == workspace_id,
                            self._workspace_members.c.user_id == user_id,
                        )
                    )
                ).first()
                if existing is not None:
                    conn.execute(
                        update(self._workspace_members)
                        .where(
                            and_(
                                self._workspace_members.c.workspace_id == workspace_id,
                                self._workspace_members.c.user_id == user_id,
                            )
                        )
                        .values(role=clean_role)
                    )
                else:
                    conn.execute(
                        self._workspace_members.insert().values(
                            workspace_id=workspace_id,
                            user_id=user_id,
                            role=clean_role,
                            added_by=added_by,
                            created_at=now,
                        )
                    )
            return {
                "workspace_id": workspace_id,
                "user_id": user_id,
                "email": user["email"],
                "display_name": user["display_name"],
                "role": clean_role,
                "added_by": added_by,
                "created_at": now,
            }
        finally:
            engine.dispose()

    def remove_workspace_member(self, workspace_id: str, user_id: str) -> None:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.begin() as conn:
                res = conn.execute(
                    delete(self._workspace_members).where(
                        and_(
                            self._workspace_members.c.workspace_id == workspace_id,
                            self._workspace_members.c.user_id == user_id,
                        )
                    )
                )
                if res.rowcount == 0:
                    raise AuthNotFoundError("Workspace membership not found.")
        finally:
            engine.dispose()

    def get_workspace_role(self, workspace_id: str, user: AuthenticatedUser) -> str | None:
        if user.is_admin:
            return "admin"
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(self._workspace_members.c.role).where(
                        and_(
                            self._workspace_members.c.workspace_id == workspace_id,
                            self._workspace_members.c.user_id == user.user_id,
                        )
                    )
                ).first()
            return str(row[0]) if row is not None else None
        finally:
            engine.dispose()

    def get_accessible_workspace_roles(self, user: AuthenticatedUser) -> dict[str, str]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    select(
                        self._workspace_members.c.workspace_id,
                        self._workspace_members.c.role,
                    ).where(self._workspace_members.c.user_id == user.user_id)
                ).all()
            return {str(r[0]): str(r[1]) for r in rows}
        finally:
            engine.dispose()

    def list_workspace_members(self, workspace_id: str) -> list[dict[str, Any]]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    select(
                        self._workspace_members.c.workspace_id,
                        self._workspace_members.c.user_id,
                        self._workspace_members.c.role,
                        self._workspace_members.c.added_by,
                        self._workspace_members.c.created_at,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                    )
                    .select_from(
                        self._workspace_members.join(
                            self._users,
                            self._workspace_members.c.user_id == self._users.c.user_id,
                        )
                    )
                    .where(self._workspace_members.c.workspace_id == workspace_id)
                    .order_by(self._workspace_members.c.created_at)
                ).mappings().all()
            return [dict(r) for r in rows]
        finally:
            engine.dispose()

    def require_workspace_role(
        self,
        workspace_id: str,
        user: AuthenticatedUser,
        allowed_roles: set[str] | frozenset[str],
    ) -> str:
        role = self.get_workspace_role(workspace_id, user)
        if role is None or role not in allowed_roles:
            raise AuthorizationError(
                f"Access denied for workspace '{workspace_id}'."
            )
        return role

    def get_user_by_email(self, email: str) -> dict[str, Any]:
        norm_email = _normalize_email(email)
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    select(
                        self._users.c.user_id,
                        self._users.c.email,
                        self._users.c.display_name,
                        self._users.c.global_role,
                        self._users.c.status,
                    ).where(self._users.c.email == norm_email)
                ).mappings().first()
            if row is None:
                raise AuthNotFoundError("User not found.")
            return dict(row)
        finally:
            engine.dispose()

    # ------------------------------------------------------------
    # Audit Events
    # ------------------------------------------------------------

    def record_audit_event(
        self,
        *,
        action: str,
        outcome: str,
        user_id: str | None = None,
        request_id: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        workspace_id: str | None = None,
        client_ip: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.initialize()
            safe_meta = {}
            if isinstance(metadata, dict):
                for k, v in metadata.items():
                    if re.search(r"password|token|secret|cookie|auth|row", str(k), re.IGNORECASE):
                        continue
                    safe_meta[str(k)[:64]] = str(v)[:256] if v is not None else None
            engine = self._get_engine()
            try:
                with engine.begin() as conn:
                    conn.execute(
                        self._audit_events.insert().values(
                            event_id=f"aud_{uuid4().hex[:16]}",
                            timestamp=_iso(_utc_now()),
                            request_id=(request_id or "")[:64] or None,
                            user_id=user_id,
                            action=str(action)[:64],
                            resource_type=str(resource_type)[:64] if resource_type else None,
                            resource_id=str(resource_id)[:128] if resource_id else None,
                            workspace_id=str(workspace_id)[:64] if workspace_id else None,
                            outcome=str(outcome)[:16],
                            client_ip=(client_ip or "")[:64] or None,
                            metadata_json=json.dumps(safe_meta) if safe_meta else None,
                        )
                    )
            finally:
                engine.dispose()
        except Exception:
            # Never break the main request path if audit persistence encounters a transient error
            pass

    def list_audit_events(self, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        self.initialize()
        engine = self._get_engine()
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    select(self._audit_events)
                    .order_by(desc(self._audit_events.c.timestamp))
                    .limit(min(500, max(1, limit)))
                    .offset(max(0, offset))
                ).mappings().all()
            results = []
            for r in rows:
                item = dict(r)
                raw_meta = item.pop("metadata_json", None)
                item["metadata"] = json.loads(raw_meta) if raw_meta else {}
                results.append(item)
            return results
        finally:
            engine.dispose()
