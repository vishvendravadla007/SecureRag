"""Step 7 security regression tests."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.permissions import Role
from app.services import oauth_service
from app.services.audit_service import sanitize_metadata
from tests.conftest import auth, create_collection, create_document


@pytest.fixture
async def owner(actor_factory):
    return await actor_factory(name="Alice Owner", email="alice@example.com", org="Acme")


@pytest.fixture
async def member(owner, actor_factory):
    return await actor_factory(
        name="Mallory Member",
        email="mallory@example.com",
        role="member",
        invited_by=owner,
    )


@pytest.fixture
async def viewer(owner, actor_factory):
    return await actor_factory(
        name="Vera Viewer",
        email="vera@example.com",
        role="viewer",
        invited_by=owner,
    )


async def test_oauth_rejects_disabled_user(app, owner, monkeypatch):
    client, session = owner
    app.state.settings.google_client_id = "test-cid"
    app.state.settings.google_client_secret = "test-csecret"
    app.state.settings.google_redirect_uri = "http://localhost:8000/api/v1/auth/oauth/google/callback"

    # Create and then disable a second member so the owner isn't blocked by CANNOT_MODIFY_SELF.
    invite = await client.post(
        "/users/invite",
        json={"email": "bob.disabled@example.com", "role": "member", "department": "Eng"},
        headers=auth(session),
    )
    assert invite.status_code == 201
    bob_id = invite.json()["id"]
    invite_token = invite.json()["inviteToken"]

    accepted = await client.post(
        "/auth/accept-invite",
        json={"token": invite_token, "name": "Bob", "password": "Password123!"},
    )
    assert accepted.status_code == 200

    disabled = await client.patch(
        f"/users/{bob_id}",
        json={"status": "disabled"},
        headers=auth(session),
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "disabled"

    async def fake_exchange(_settings, _provider, _code):
        return {
            "provider": "google",
            "provider_id": "sub-bob",
            "email": "bob.disabled@example.com",
            "name": "Bob",
        }

    monkeypatch.setattr(oauth_service, "exchange_and_load_user", fake_exchange)

    start = await client.get("/auth/oauth/google", follow_redirects=False)
    assert start.status_code == 302
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]

    callback = await client.get(
        "/auth/oauth/google/callback",
        params={"code": "auth-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 403
    assert callback.json()["error"]["code"] == "ACCOUNT_DISABLED"

    # Confirm the disabled user was not reactivated.
    bob_row = await client.get(f"/users/{bob_id}", headers=auth(session))
    assert bob_row.status_code == 200
    assert bob_row.json()["status"] == "disabled"


async def test_oauth_state_bound_to_provider_and_error_not_reflected(app):
    app.state.settings.google_client_id = "test-cid"
    app.state.settings.google_client_secret = "test-csecret"
    app.state.settings.google_redirect_uri = "http://localhost:8000/api/v1/auth/oauth/google/callback"
    app.state.settings.github_client_id = "gh-cid"
    app.state.settings.github_client_secret = "gh-csecret"
    app.state.settings.github_redirect_uri = "http://localhost:8000/api/v1/auth/oauth/github/callback"

    from tests.conftest import make_client

    async with make_client(app) as anon:
        start = await anon.get("/auth/oauth/google", follow_redirects=False)
        assert start.status_code == 302
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]

        # Replaying Google's state cookie against GitHub's callback must fail.
        replay = await anon.get(
            "/auth/oauth/github/callback",
            params={"code": "some-code", "state": state},
            follow_redirects=False,
        )
        assert replay.status_code == 400
        assert replay.json()["error"]["code"] == "OAUTH_STATE_INVALID"

        # Untrusted error query string must not be echoed into the response.
        xss_probe = "<script>alert(1)</script>"
        denied = await anon.get(
            "/auth/oauth/google/callback",
            params={"error": xss_probe},
            follow_redirects=False,
        )
        assert denied.status_code == 400
        assert denied.json()["error"]["code"] == "OAUTH_DENIED"
        assert xss_probe not in denied.text


async def test_cookie_csrf_blocks_untrusted_origin_allows_trusted_and_bearer(owner):
    client, session = owner

    # Untrusted cross-site Origin with cookie auth (no Bearer header) -> 403
    blocked_origin = await client.post(
        "/collections",
        json={"name": "Evil CSRF"},
        headers={"Origin": "https://evil.example"},
    )
    assert blocked_origin.status_code == 403
    assert blocked_origin.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

    # Sandboxed iframe opaque "null" origin -> 403
    blocked_null = await client.post(
        "/collections",
        json={"name": "Null Origin CSRF"},
        headers={"Origin": "null"},
    )
    assert blocked_null.status_code == 403
    assert blocked_null.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

    # Untrusted Referer without Origin -> 403
    blocked_referer = await client.post(
        "/collections",
        json={"name": "Referer CSRF"},
        headers={"Referer": "https://attacker.invalid/exploit.html"},
    )
    assert blocked_referer.status_code == 403
    assert blocked_referer.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

    # Sec-Fetch-Site: cross-site without Origin/Referer -> 403
    blocked_fetch = await client.post(
        "/collections",
        json={"name": "FetchSite CSRF"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert blocked_fetch.status_code == 403
    assert blocked_fetch.json()["error"]["code"] == "CSRF_ORIGIN_DENIED"

    # Allowed frontend origin with cookie auth -> 201
    allowed_cookie = await client.post(
        "/collections",
        json={"name": "Trusted Origin"},
        headers={"Origin": "http://localhost:3000"},
    )
    assert allowed_cookie.status_code == 201

    # Explicit Bearer authentication is exempt from cookie CSRF check
    allowed_bearer = await client.post(
        "/collections",
        json={"name": "Bearer Client"},
        headers={**auth(session), "Origin": "https://external-cli.example"},
    )
    assert allowed_bearer.status_code == 201


async def test_non_admin_cannot_modify_notification_settings(owner, member, viewer):
    owner_client, owner_session = owner
    member_client, member_session = member
    viewer_client, viewer_session = viewer

    for role_client, role_session in (
        (member_client, member_session),
        (viewer_client, viewer_session),
    ):
        resp = await role_client.put(
            "/settings/notifications",
            json={
                "securityAlerts": False,
                "documentProcessingAlerts": False,
                "memberJoinedAlerts": False,
                "usageThresholdAlerts": False,
                "weeklyDigest": False,
                "productUpdates": True,
            },
            headers=auth(role_session),
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "INSUFFICIENT_ROLE"

    ok = await owner_client.put(
        "/settings/notifications",
        json={
            "securityAlerts": True,
            "documentProcessingAlerts": False,
            "memberJoinedAlerts": True,
            "usageThresholdAlerts": True,
            "weeklyDigest": False,
            "productUpdates": True,
        },
        headers=auth(owner_session),
    )
    assert ok.status_code == 200
    assert ok.json()["weeklyDigest"] is False
    assert ok.json()["productUpdates"] is True


async def test_notifications_do_not_leak_restricted_document_titles(owner, member):
    owner_client, owner_session = owner
    member_client, member_session = member

    collection = await create_collection(owner_client, owner_session, name="Board")
    await create_document(
        owner_client,
        owner_session,
        collection_id=collection["id"],
        name="Public_Company_Handbook.pdf",
        classification="public",
    )
    await create_document(
        owner_client,
        owner_session,
        collection_id=collection["id"],
        name="Executive_Layoff_Plan_Restricted.pdf",
        classification="restricted",
    )

    member_notifs = await member_client.get("/notifications", headers=auth(member_session))
    assert member_notifs.status_code == 200
    member_titles = [item["title"] for item in member_notifs.json()]
    assert any("Public_Company_Handbook.pdf" in title for title in member_titles)
    assert all("Executive_Layoff_Plan_Restricted.pdf" not in title for title in member_titles)

    owner_notifs = await owner_client.get("/notifications", headers=auth(owner_session))
    assert owner_notifs.status_code == 200
    owner_titles = [item["title"] for item in owner_notifs.json()]
    assert any("Executive_Layoff_Plan_Restricted.pdf" in title for title in owner_titles)


def test_audit_sanitize_metadata_drops_sensitive_suffixes_and_keys():
    cleaned = sanitize_metadata(
        {
            "reset_token": "secret-reset-123",
            "client_secret": "shhh",
            "github_oauth_token": "gho_abc",
            "private_key": "pem",
            "oauth_state": "state-xyz",
            "tokens": 42,
            "file_type": "pdf",
            "role": Role.ADMIN.value,
        }
    )
    assert "reset_token" not in cleaned
    assert "client_secret" not in cleaned
    assert "github_oauth_token" not in cleaned
    assert "private_key" not in cleaned
    assert "oauth_state" not in cleaned
    assert cleaned["tokens"] == "42"
    assert cleaned["file_type"] == "pdf"
    assert cleaned["role"] == "ADMIN"
