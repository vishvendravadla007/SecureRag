"""Tests for API keys, collection assignment, document activity, profile, and dashboard."""

from __future__ import annotations

import pytest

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


async def test_api_key_list_requires_admin_and_rotate_replaces_key(owner, member):
    owner_client, owner_session = owner
    member_client, member_session = member

    # Member cannot list or rotate keys
    denied = await member_client.get("/api-keys", headers=auth(member_session))
    assert denied.status_code == 403

    created = await owner_client.post(
        "/api-keys",
        json={
            "name": "CI Pipeline",
            "environment": "test",
            "expiration": "30",
            "permissions": ["documents:read"],
        },
        headers=auth(owner_session),
    )
    assert created.status_code == 201
    key_data = created.json()
    old_id = key_data["key"]["id"]
    old_plaintext = key_data["plaintext"]

    # Member cannot rotate
    denied_rotate = await member_client.post(
        f"/api-keys/{old_id}/rotate", headers=auth(member_session)
    )
    assert denied_rotate.status_code == 403

    rotated = await owner_client.post(
        f"/api-keys/{old_id}/rotate", headers=auth(owner_session)
    )
    assert rotated.status_code == 201
    rot_data = rotated.json()
    assert rot_data["key"]["id"] != old_id
    assert rot_data["key"]["name"] == "CI Pipeline"
    assert rot_data["plaintext"] != old_plaintext
    assert rot_data["plaintext"].startswith("sk_test_")

    listed = await owner_client.get("/api-keys", headers=auth(owner_session))
    assert listed.status_code == 200
    ids = [item["id"] for item in listed.json()]
    assert old_id not in ids
    assert rot_data["key"]["id"] in ids

    # Rotating an already-revoked key returns 404
    again = await owner_client.post(
        f"/api-keys/{old_id}/rotate", headers=auth(owner_session)
    )
    assert again.status_code == 404


async def test_collection_assign_documents_and_tenant_isolation(owner, actor_factory):
    client_a, session_a = owner
    client_b, session_b = await actor_factory(
        name="Bob Owner", email="bob@example.org", org="Globex"
    )

    col_a1 = await create_collection(client_a, session_a, name="Source Col")
    col_a2 = await create_collection(client_a, session_a, name="Target Col")
    doc_a = await create_document(
        client_a, session_a, collection_id=col_a1["id"], name="Guide.txt"
    )

    col_b = await create_collection(client_b, session_b, name="Globex Col")
    doc_b = await create_document(
        client_b, session_b, collection_id=col_b["id"], name="Secret.txt"
    )

    # Cross-tenant assignment must fail with 404
    cross = await client_a.post(
        f"/collections/{col_a2['id']}/documents",
        json={"documentIds": [doc_b["id"]]},
        headers=auth(session_a),
    )
    assert cross.status_code == 404

    # Same-tenant assignment succeeds and updates counts
    assign = await client_a.post(
        f"/collections/{col_a2['id']}/documents",
        json={"documentIds": [doc_a["id"]]},
        headers=auth(session_a),
    )
    assert assign.status_code == 200
    assert assign.json()["documentCount"] == 1

    fetched = await client_a.get(f"/documents/{doc_a['id']}", headers=auth(session_a))
    assert fetched.status_code == 200
    assert fetched.json()["collectionId"] == col_a2["id"]


async def test_document_activity_accessible_to_authorized_viewer(owner, member, actor_factory):
    owner_client, owner_session = owner
    member_client, member_session = member
    other_client, other_session = await actor_factory(
        name="Bob Owner", email="bob@example.org", org="Globex"
    )

    col = await create_collection(owner_client, owner_session, name="Shared")
    doc = await create_document(
        owner_client, owner_session, collection_id=col["id"], name="Policy.txt"
    )

    # Member can see internal doc activity
    res = await member_client.get(
        f"/documents/{doc['id']}/activity", headers=auth(member_session)
    )
    assert res.status_code == 200
    assert any(item["action"] == "DOCUMENT_UPLOAD" for item in res.json())

    # Restricted doc hidden from member (404)
    restricted = await create_document(
        owner_client,
        owner_session,
        collection_id=col["id"],
        name="Board.txt",
        classification="restricted",
    )
    hidden = await member_client.get(
        f"/documents/{restricted['id']}/activity", headers=auth(member_session)
    )
    assert hidden.status_code == 404

    # Cross-tenant returns 404
    foreign = await other_client.get(
        f"/documents/{doc['id']}/activity", headers=auth(other_session)
    )
    assert foreign.status_code == 404


async def test_profile_update_change_password_and_notifications_and_dashboard(owner):
    client, session = owner

    # Update profile
    prof = await client.patch(
        "/auth/profile",
        json={"name": "Alice Updated", "department": "Security"},
        headers=auth(session),
    )
    assert prof.status_code == 200
    assert prof.json()["user"]["name"] == "Alice Updated"
    assert prof.json()["user"]["department"] == "Security"

    # Change password - wrong current fails
    bad_pw = await client.post(
        "/auth/change-password",
        json={"currentPassword": "wrong-password", "newPassword": "NewPassword123!"},
        headers=auth(session),
    )
    assert bad_pw.status_code == 400

    # Change password - valid succeeds and allows login with new password
    good_pw = await client.post(
        "/auth/change-password",
        json={"currentPassword": "password123", "newPassword": "NewPassword123!"},
        headers=auth(session),
    )
    assert good_pw.status_code == 200

    relogin = await client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "NewPassword123!", "remember": False},
    )
    assert relogin.status_code == 200

    # Notifications returns real audit-derived events
    notifs = await client.get("/notifications", headers=auth(session))
    assert notifs.status_code == 200
    assert len(notifs.json()) >= 1

    # Dashboard returns extended real stats
    dash = await client.get("/analytics/dashboard", headers=auth(session))
    assert dash.status_code == 200
    stats = dash.json()["stats"]
    assert "processedDocuments" in stats
    assert "failedDocuments" in stats
    assert "collections" in stats


async def test_move_document_syncs_vector_collection_scope(owner):
    client, session = owner
    col_src = await create_collection(client, session, name="Src Scope")
    col_dst = await create_collection(client, session, name="Dst Scope")

    uploaded = await client.post(
        "/documents/upload",
        data={"collection_id": col_src["id"], "classification": "internal"},
        files={
            "file": (
                "review.txt",
                b"Access reviews occur quarterly for all admins.",
                "text/plain",
            )
        },
        headers=auth(session),
    )
    assert uploaded.status_code == 201
    doc_id = uploaded.json()["id"]

    moved = await client.patch(
        f"/documents/{doc_id}",
        json={"collectionId": col_dst["id"]},
        headers=auth(session),
    )
    assert moved.status_code == 200
    assert moved.json()["collectionId"] == col_dst["id"]

    hits = await client.post(
        "/search/retrieve",
        json={"query": "quarterly", "topK": 5},
        headers=auth(session),
    )
    assert hits.status_code == 200
    rows = hits.json()
    assert len(rows) >= 1
    assert rows[0]["collectionId"] == col_dst["id"]


async def test_api_responses_include_security_headers(owner):
    client, _ = owner
    res = await client.get("/health")
    assert res.status_code == 200
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("x-frame-options") == "DENY"
    assert res.headers.get("referrer-policy") == "strict-origin-when-cross-origin"


async def test_dashboard_handles_fractional_storage_sizes(owner):
    client, session = owner
    col = await create_collection(client, session, name="Fractional")
    uploaded = await client.post(
        "/documents/upload",
        data={"collection_id": col["id"], "classification": "internal"},
        files={"file": ("two_mb.txt", b"policy line " * 160_000, "text/plain")},
        headers=auth(session),
    )
    assert uploaded.status_code == 201
    dash = await client.get("/analytics/dashboard", headers=auth(session))
    assert dash.status_code == 200
    storage = dash.json()["stats"]["storage"]
    assert isinstance(storage["value"], float)
    assert storage["value"] > 0.0


async def test_response_validation_500_preserves_cors_headers(app):
    from fastapi.testclient import TestClient

    @app.get("/_test_invalid_response", response_model=int)
    async def _invalid_response():
        return "not-an-integer"  # type: ignore[return-value]

    with TestClient(app, raise_server_exceptions=False) as tc:
        res = tc.get("/_test_invalid_response", headers={"Origin": "http://localhost:3000"})
    assert res.status_code == 500
    assert res.headers.get("access-control-allow-origin") == "http://localhost:3000"


async def test_openapi_exposes_http_bearer_security_scheme(app):
    schemes = app.openapi().get("components", {}).get("securitySchemes", {})
    assert "HTTPBearer" in schemes
    assert schemes["HTTPBearer"]["type"] == "http"
    assert schemes["HTTPBearer"]["scheme"] == "bearer"
