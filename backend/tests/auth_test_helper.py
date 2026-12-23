"""
Shared test helper that creates a real authenticated admin session using the
production AuthService (scrypt hashing + SHA-256 DB session tokens).

No authentication bypass headers or fake auth stubs are used.
"""
from __future__ import annotations

import main


def make_admin_headers(
    client,
    *,
    email: str = "testadmin@example.com",
    password: str = "StrongTest!2026",
    display_name: str = "Test Admin",
) -> dict[str, str]:
    """Ensure a real admin user exists in the active test registry and attach Bearer auth."""
    main.rate_limiter.clear()
    main.auth_service.initialize()
    try:
        user = main.auth_service.get_user_by_email(email)
        user_id = user["user_id"]
    except Exception:
        user = main.auth_service.create_user(
            email=email,
            password=password,
            display_name=display_name,
            global_role="admin",
        )
        user_id = user["user_id"]
    session = main.auth_service.issue_session_for_user(user_id)
    headers = {"Authorization": f"Bearer {session['access_token']}"}
    client.headers.update(headers)
    return headers
