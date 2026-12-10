"""Regression tests for the security fixes in this round.

Covers:
1. Midtrans webhook fail-closed behaviour (issue #1).
4. CSRF subject binding (issue #4).
6. Reserved usernames / no implicit admin elevation / info leakage (issue #6).
"""
import hashlib
import os

import pytest


@pytest.fixture
def sec_env(tmp_path, monkeypatch):
    """Isolated SQLite-backed store plus a TestClient factory (session cookie pre-set)."""
    from fastapi.testclient import TestClient

    from xiaozhi import dependencies
    from xiaozhi.database.sqlite_store import SQLiteStore
    from xiaozhi.dependencies import SESSION_COOKIE, session_serializer
    from xiaozhi.main import app

    db_file = str(tmp_path / "security_fixes_round2.db")
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_DB_PATH", db_file)

    store = SQLiteStore(db_file)
    monkeypatch.setattr(dependencies, "_store", store)

    def make_client(user=None, follow_redirects=False):
        client = TestClient(app, follow_redirects=follow_redirects)
        if user:
            token = session_serializer.dumps({
                "id": user["id"],
                "username": user["username"],
                "session_version": user.get("session_version", 1),
            })
            client.cookies.set(SESSION_COOKIE, token)
        return client

    return store, make_client



# ── Issue #1: Midtrans webhook signature hardening ───────────────────────────

def _midtrans(monkeypatch, key):
    from xiaozhi.marketplace.payments import midtrans as module
    monkeypatch.setattr(module, "MIDTRANS_SERVER_KEY", key)
    return module.MidtransPaymentProvider()


def _signed_payload(order, gross, key, txn="txn-1", status="settlement"):
    sig = hashlib.sha512(f"{order}200{gross}{key}".encode()).hexdigest()
    return {
        "order_id": order,
        "status_code": "200",
        "gross_amount": gross,
        "signature_key": sig,
        "transaction_status": status,
        "fraud_status": "accept",
        "transaction_id": txn,
    }


@pytest.mark.parametrize("bad_key", ["", "   ", "short", "CHANGE_ME"])
def test_midtrans_rejects_when_server_key_unset_or_weak(monkeypatch, bad_key):
    import asyncio, json
    provider = _midtrans(monkeypatch, bad_key)
    payload = _signed_payload("ORDER-1", "1000.00", bad_key)
    with pytest.raises(PermissionError):
        asyncio.run(provider.verify_webhook({}, json.dumps(payload).encode()))


def test_midtrans_accepts_valid_signature_with_real_key(monkeypatch):
    import asyncio, json
    key = "a-real-midtrans-server-key-0123456789"
    provider = _midtrans(monkeypatch, key)
    payload = _signed_payload("ORDER-2", "20000.00", key)
    event = asyncio.run(provider.verify_webhook({}, json.dumps(payload).encode()))
    assert event.status == "PAID"
    assert event.amount == 20000
    assert event.order_number == "ORDER-2"


def test_midtrans_rejects_forged_signature_with_real_key(monkeypatch):
    import asyncio, json
    key = "a-real-midtrans-server-key-0123456789"
    provider = _midtrans(monkeypatch, key)
    # Attacker computes the signature with an empty key.
    payload = _signed_payload("ORDER-3", "20000.00", "")
    with pytest.raises(PermissionError):
        asyncio.run(provider.verify_webhook({}, json.dumps(payload).encode()))


def test_midtrans_rejects_non_positive_amount(monkeypatch):
    import asyncio, json
    key = "a-real-midtrans-server-key-0123456789"
    provider = _midtrans(monkeypatch, key)
    payload = _signed_payload("ORDER-4", "0.00", key)
    with pytest.raises(ValueError):
        asyncio.run(provider.verify_webhook({}, json.dumps(payload).encode()))


# ── Issue #4: CSRF token subject binding ─────────────────────────────────────

def test_csrf_token_must_match_session_subject(sec_env):
    from fastapi import HTTPException
    from xiaozhi.dependencies import generate_csrf, validate_csrf

    store, _ = sec_env
    alice = store.create_user("csrf_alice", "CsrfAlice123!")
    bob = store.create_user("csrf_bob", "CsrfBob123!")

    anon_token = generate_csrf(None)
    alice_token = generate_csrf(alice)
    bob_token = generate_csrf(bob)

    class _Req:
        pass

    req = _Req()

    # Anonymous token must NOT be usable by a logged-in user.
    with pytest.raises(HTTPException):
        validate_csrf(req, anon_token, alice)

    # A token bound to another user must be rejected.
    with pytest.raises(HTTPException):
        validate_csrf(req, bob_token, alice)

    # The correctly bound token is accepted.
    validate_csrf(req, alice_token, alice)

    # An anonymous token remains valid for anonymous submissions.
    validate_csrf(req, anon_token, None)


# ── Issue #6: reserved usernames, no admin elevation, no info leak ───────────

def test_public_registration_rejects_reserved_usernames(sec_env):
    store, _ = sec_env
    for name in ("admin", "administrator", "root", "system", "superadmin"):
        with pytest.raises(ValueError):
            store.create_user(name, "SomeStrongPass123!")


def test_ensure_admin_user_never_promotes_existing_regular_user(sec_env):
    store, _ = sec_env
    # Simulate someone self-registering a name before provisioning runs.
    squatter = store.create_user("ops_admin", "SquatterPass123!")
    assert squatter["role"] == "user"

    with pytest.raises(ValueError):
        store.ensure_admin_user("ops_admin", "DifferentAdminPass123!")

    # The account must still be a regular user afterwards.
    assert store.get_user(squatter["id"])["role"] == "user"


def test_ensure_admin_user_still_updates_password_for_real_admin(sec_env):
    store, _ = sec_env
    created = store.ensure_admin_user("real_admin", "FirstAdminPass123!")
    assert created["role"] == "admin"

    updated = store.ensure_admin_user("real_admin", "SecondAdminPass123!")
    assert updated["role"] == "admin"

    from xiaozhi.core.security import verify_password
    row = store._get_conn().execute(
        "SELECT password_hash FROM users WHERE id = ?", (updated["id"],)
    ).fetchone()
    assert verify_password("SecondAdminPass123!", row["password_hash"])
    assert not verify_password("FirstAdminPass123!", row["password_hash"])


def test_active_announcement_hides_internal_fields(sec_env):
    from xiaozhi.routers.admin import api_get_active_announcement
    from xiaozhi.services import announcement_service
    from xiaozhi.services.announcement_service import save_announcement

    save_announcement(
        title="Maintenance",
        content="Server maintenance malam ini.",
        category="warning",
        is_active=True,
        updated_by="irsyad03",
    )

    import asyncio
    payload = asyncio.run(api_get_active_announcement())
    assert payload["active"] is True
    data = payload["data"]
    assert set(data.keys()) == {"title", "content", "category", "updated_at"}
    assert "irsyad03" not in str(data)


def test_health_endpoints_do_not_leak_backend_to_anonymous(sec_env):
    store, make_client = sec_env
    client = make_client(None, follow_redirects=False)

    db = client.get("/health/db")
    assert db.status_code == 200
    body = db.json()
    assert body.get("status") in ("healthy", "unhealthy")
    assert "backend" not in body
    assert "store_class" not in body

    storage = client.get("/health/storage")
    assert storage.status_code == 200
    sbody = storage.json()
    assert "has_s3" not in sbody
    assert "endpoint" not in sbody
    assert "bucket_public" not in sbody
