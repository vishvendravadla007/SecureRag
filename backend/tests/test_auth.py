"""Authentication: registration, login, cookies, refresh, logout, rate limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.repositories import UserRepository
from app.services import auth_service
from tests.conftest import auth, login, make_client, register


async def test_register_returns_session_and_sets_cookies(client):
    session = await register(
        client, name="Alice", email="alice@example.com", org="Acme"
    )
    assert session["user"]["email"] == "alice@example.com"
    assert session["user"]["role"] == "owner"
    assert session["accessToken"]
    assert "sr_access_token" in client.cookies
    assert "sr_refresh_token" in client.cookies
    assert client.cookies["sr_tenant"] == session["user"]["organizationId"]


async def test_me_works_with_cookies_only(app):
    async with make_client(app) as client:
        await register(client, name="Alice", email="alice@example.com", org="Acme")
        response = await client.get("/auth/me")  # no Authorization header
        assert response.status_code == 200
        assert response.json()["user"]["email"] == "alice@example.com"


async def test_me_works_with_bearer_token(app):
    async with make_client(app) as cookie_client:
        session = await register(
            cookie_client, name="Alice", email="alice@example.com", org="Acme"
        )
    async with make_client(app) as bearer_client:
        response = await bearer_client.get("/auth/me", headers=auth(session))
        assert response.status_code == 200


async def test_login_with_correct_password(app):
    async with make_client(app) as register_client:
        await register(register_client, name="Alice", email="alice@example.com", org="Acme")
    async with make_client(app) as login_client:
        session = await login(login_client, email="alice@example.com")
        assert session["user"]["email"] == "alice@example.com"
        assert "sr_access_token" in login_client.cookies


async def test_login_with_wrong_password_is_401(app):
    async with make_client(app) as register_client:
        await register(register_client, name="Alice", email="alice@example.com", org="Acme")
    async with make_client(app) as login_client:
        response = await login_client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "wrong-password"},
        )
        assert response.status_code == 401
        body = response.json()
        assert body["error"]["code"] == "INVALID_CREDENTIALS"
        assert body["detail"]  # the Next.js client reads detail directly


async def test_login_unknown_account_is_401(app):
    async with make_client(app) as client:
        response = await client.post(
            "/auth/login",
            json={"email": "ghost@example.com", "password": "password123"},
        )
        assert response.status_code == 401


async def test_signup_alias_matches_register(app):
    async with make_client(app) as client:
        response = await client.post(
            "/auth/signup",
            json={
                "name": "Bob",
                "email": "bob@example.com",
                "password": "password123",
                "organization_name": "Globex",
            },
        )
        assert response.status_code == 201
        assert response.json()["user"]["role"] == "owner"


async def test_duplicate_email_is_409(app):
    async with make_client(app) as first:
        await register(first, name="Alice", email="alice@example.com", org="Acme")
    async with make_client(app) as second:
        response = await second.post(
            "/auth/register",
            json={
                "name": "Alice Again",
                "email": "alice@example.com",
                "password": "password123",
                "organization_name": "Other Org",
            },
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "EMAIL_EXISTS"


async def test_refresh_rotates_tokens(app):
    async with make_client(app) as client:
        await register(client, name="Alice", email="alice@example.com", org="Acme")
        response = await client.post("/auth/refresh")
        assert response.status_code == 200
        body = response.json()
        assert body["accessToken"]


async def test_logout_clears_session(app):
    async with make_client(app) as client:
        await register(client, name="Alice", email="alice@example.com", org="Acme")
        logout = await client.post("/auth/logout")
        assert logout.status_code == 204
        me = await client.get("/auth/me")
        assert me.status_code == 401


def test_clear_auth_cookies_preserves_secure_and_samesite():
    from fastapi import Response

    from app.core.config import Settings
    from app.core.dependencies import clear_auth_cookies

    response = Response()
    settings = Settings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        cookie_secure=True,
        cookie_samesite="none",
    )
    clear_auth_cookies(response, settings)
    set_cookies = response.headers.getlist("set-cookie")
    assert len(set_cookies) == 3
    for header in set_cookies:
        lower = header.lower()
        assert "httponly" in lower
        assert "secure" in lower
        assert "samesite=none" in lower


async def test_protected_route_without_token_is_401(client):
    response = await client.get("/documents")
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "AUTH_REQUIRED"
    assert body["detail"]


async def test_login_rate_limit(app):
    async with make_client(app) as register_client:
        await register(register_client, name="Alice", email="alice@example.com", org="Acme")

    async with make_client(app) as client:
        statuses = []
        for _ in range(6):
            response = await client.post(
                "/auth/login",
                json={"email": "alice@example.com", "password": "wrong-password"},
            )
            statuses.append(response.status_code)
        # attempts 1-5 are bad credentials, the 6th trips the limiter
        assert statuses[:5] == [401] * 5
        assert statuses[5] == 429
        assert response.json()["error"]["code"] == "TOO_MANY_REQUESTS"


async def test_forgot_and_reset_password_flow_single_use_and_expiry(app):
    async with make_client(app) as client:
        await register(client, name="Alice", email="alice@example.com", org="Acme")

        # Unknown email still succeeds cleanly without leaking existence
        unknown = await client.post(
            "/auth/forgot-password", json={"email": "nobody@example.com"}
        )
        assert unknown.status_code == 200
        assert unknown.json()["ok"] is True

        # Known email when debug=False stores hash only and never returns raw token in body
        known = await client.post(
            "/auth/forgot-password", json={"email": "alice@example.com"}
        )
        assert known.status_code == 200
        assert known.json() == {"ok": True, "resetToken": None}

    async with app.state.session_factory() as db:
        user_before = await UserRepository(db).get_by_email("alice@example.com")
        assert user_before is not None
        assert user_before.password_reset_token_hash is not None
        assert len(user_before.password_reset_token_hash) == 64
        raw_token = await auth_service.request_password_reset(
            db, app.state.settings, "alice@example.com"
        )
        assert raw_token is not None

    async with make_client(app) as client:
        ok = await client.post(
            "/auth/reset-password",
            json={"token": raw_token, "newPassword": "UpdatedPassword123!"},
        )
        assert ok.status_code == 200
        assert ok.json() == {"ok": True}

        # Token is single-use
        reused = await client.post(
            "/auth/reset-password",
            json={"token": raw_token, "newPassword": "AnotherPassword123!"},
        )
        assert reused.status_code == 401
        assert reused.json()["error"]["code"] == "AUTH_TOKEN_INVALID"

        # Old password rejected; new password succeeds
        old_login = await client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "password123"},
        )
        assert old_login.status_code == 401

        new_login = await client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "UpdatedPassword123!"},
        )
        assert new_login.status_code == 200

    # Expired token fails and clears stale database fields
    async with app.state.session_factory() as db:
        expired_token = await auth_service.request_password_reset(
            db, app.state.settings, "alice@example.com"
        )
        assert expired_token is not None
        user_exp = await UserRepository(db).get_by_email("alice@example.com")
        assert user_exp is not None
        user_exp.password_reset_expires_at = datetime.now(UTC) - timedelta(minutes=5)
        await db.commit()

    async with make_client(app) as client:
        expired = await client.post(
            "/auth/reset-password",
            json={"token": expired_token, "newPassword": "ShouldNotWork123!"},
        )
        assert expired.status_code == 401
        assert expired.json()["error"]["code"] == "AUTH_TOKEN_EXPIRED"

    async with app.state.session_factory() as db:
        cleared = await UserRepository(db).get_by_email("alice@example.com")
        assert cleared is not None
        assert cleared.password_reset_token_hash is None
        assert cleared.password_reset_expires_at is None
