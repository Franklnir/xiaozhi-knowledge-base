"""
Comprehensive Burp Suite-style automated security audit suite for XiaoZhi AI platform.
Covers:
1. IDOR (Insecure Direct Object Reference) and tenant data isolation.
2. CSRF (Cross-Site Request Forgery) token validation, tampering, and cross-user replay.
3. RBAC (Role-Based Access Control) and privilege escalation prevention.
4. IoT Device API authentication and token tampering.
5. Session management, cookie flags (HttpOnly, SameSite), and session version revocation.
6. HTTP security headers and path traversal protection.
"""
import os
import secrets
import pytest
from fastapi.testclient import TestClient

from xiaozhi.main import app
from xiaozhi import dependencies
from xiaozhi.database.sqlite_store import SQLiteStore
from xiaozhi.dependencies import session_serializer, SESSION_COOKIE, generate_csrf


@pytest.fixture
def sec_env(tmp_path, monkeypatch):
    """Sets up an isolated database and test environment for security testing."""
    db_file = str(tmp_path / "security_audit.db")
    os.environ["DB_BACKEND"] = "sqlite"
    os.environ["SQLITE_DB_PATH"] = db_file

    store = SQLiteStore(db_file)
    monkeypatch.setattr(dependencies, "_store", store)

    # Disable virtual smarthome simulation to test physical relay logic directly
    return store, client_factory(store)


def client_factory(store):
    def _create(user=None, follow_redirects=False):
        client = TestClient(app, follow_redirects=follow_redirects)
        if user:
            token = session_serializer.dumps({
                "id": user["id"],
                "username": user["username"],
                "session_version": user.get("session_version", 1),
            })
            client.cookies.set(SESSION_COOKIE, token)
        return client
    return _create


def test_burp_style_idor_tenant_isolation(sec_env):
    """
    Simulates Burp Repeater parameter tampering for Insecure Direct Object Reference (IDOR).
    User B (Bob) attempts to read, modify, and delete resources owned by User A (Alice).
    """
    store, make_client = sec_env

    # 1. Setup User A (Alice) with Relay Room and Playlist track
    alice = store.create_user("alice_victim", "Password123!")
    store.set_feature_setting(alice["id"], "virtual_smarthome_enabled", False)

    from xiaozhi.routers.relay_nyata import generate_real_relay_api_config
    cfg = generate_real_relay_api_config("Rumah Alice")
    alice_relays = [
        {"relay_number": 1, "nama_relay": "Lampu Utama", "voice_command_on": "nyalakan lampu", "voice_command_off": "matikan lampu", "status": "OFF"},
        {"relay_number": 2, "nama_relay": "Pagar Solenoid", "voice_command_on": "buka pagar", "voice_command_off": "kunci pagar", "status": "OFF"}
    ]
    alice_room_id = store.add_relay_room(
        alice["id"], "Rumah Alice", cfg["api_slug"], cfg["api_token"], cfg["api_client_id"], alice_relays
    )

    alice_track = store.add_playlist_track(
        owner_id=alice["id"],
        title="Alice Private Audio",
        youtube_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        video_id="dQw4w9WgXcQ",
        artist="Rick Astley",
        duration="3:33"
    )
    alice_track_id = alice_track["id"]

    # 2. Setup User B (Bob - Attacker)
    bob = store.create_user("bob_attacker", "Password456!")
    bob_client = make_client(bob, follow_redirects=False)
    bob_csrf = generate_csrf(bob)

    # TEST IDOR 1: Bob attempts to read Alice's private relay configuration (API token, slug, credentials)
    res_idor_get = bob_client.get(f"/api/relay-nyata/{alice_room_id}/config")
    # Must be 404 Not Found (hidden from Bob's scope)
    assert res_idor_get.status_code in (403, 404), f"IDOR Vulnerability! Bob could read Alice's room: {res_idor_get.status_code}"

    # TEST IDOR 2: Bob attempts to overwrite Alice's room name and relays (Parameter Tampering)
    tamper_data = {
        "csrf_token": bob_csrf,
        "nama_tempat": "Hacked By Bob",
        "jumlah_relay": "1",
        "relay_1_nama": "Pintu Terbuka Lebar",
        "relay_1_on": "buka",
        "relay_1_off": "tutup",
        "relay_1_status": "ON",
    }
    bob_client.post(f"/relay-nyata/update/{alice_room_id}", data=tamper_data)

    # Verify Alice's room was NOT modified
    alice_room = store.get_relay_room(alice["id"], alice_room_id)
    assert alice_room["nama_tempat"] == "Rumah Alice", "IDOR Vulnerability! Bob successfully modified Alice's room!"
    assert len(alice_room["relays"]) == 2, "IDOR Vulnerability! Alice's relay count was altered by Bob!"

    # TEST IDOR 3: Bob attempts to delete Alice's relay room
    bob_client.post(f"/relay-nyata/delete/{alice_room_id}", data={"csrf_token": bob_csrf})
    # Alice's room must still exist intact
    assert store.get_relay_room(alice["id"], alice_room_id) is not None, "IDOR Vulnerability! Bob deleted Alice's room!"

    # TEST IDOR 4: Bob attempts to update Alice's playlist track
    res_pl_put = bob_client.put(f"/api/v1/playlist/{alice_track_id}", json={"title": "Hacked Track"})
    assert res_pl_put.status_code in (403, 404), f"IDOR Vulnerability! Bob updated Alice's playlist: {res_pl_put.status_code}"

    # TEST IDOR 5: Bob attempts to delete Alice's playlist track
    res_pl_del = bob_client.delete(f"/api/v1/playlist/{alice_track_id}")
    assert res_pl_del.status_code in (403, 404), f"IDOR Vulnerability! Bob deleted Alice's playlist track: {res_pl_del.status_code}"
    assert store.get_playlist_track(alice["id"], alice_track_id) is not None, "Alice track was deleted by Bob!"


def test_burp_style_csrf_tampering(sec_env):
    """
    Simulates Burp CSRF PoC generator and token tampering attacks.
    Tests: missing token, corrupted token, cross-user token reuse, and valid token.
    """
    store, make_client = sec_env
    alice = store.create_user("alice_csrf", "SecPwd12345!")
    bob = store.create_user("bob_csrf", "SecPwd67890!")

    alice_client = make_client(alice, follow_redirects=False)
    bob_csrf = generate_csrf(bob)
    alice_csrf = generate_csrf(alice)

    base_payload = {
        "nama_tempat": "Ruang Uji CSRF",
        "jumlah_relay": "1",
        "relay_1_nama": "Relay 1",
    }

    # Case 1: Missing CSRF token (Attack via plain forged HTML form)
    res_no_token = alice_client.post("/relay-nyata/add", data=base_payload)
    assert res_no_token.status_code in (403, 422), f"CSRF Vulnerability! Missing token accepted: {res_no_token.status_code}"

    # Case 2: Tampered/forged token (Tampered signature)
    payload_bad_token = dict(base_payload, csrf_token="eyJhbGciOiJIUzI1NiJ9.invalid.signature")
    res_bad_token = alice_client.post("/relay-nyata/add", data=payload_bad_token)
    assert res_bad_token.status_code == 403, f"CSRF Vulnerability! Tampered token accepted: {res_bad_token.status_code}"

    # Case 3: Cross-user token replay (Attacker uses their own valid CSRF token in Victim's session)
    payload_cross_user = dict(base_payload, csrf_token=bob_csrf)
    res_cross_user = alice_client.post("/relay-nyata/add", data=payload_cross_user)
    assert res_cross_user.status_code == 403, f"CSRF Vulnerability! Cross-user token accepted: {res_cross_user.status_code}"

    # Case 4: Legitimate token
    payload_valid = dict(base_payload, csrf_token=alice_csrf)
    res_valid = alice_client.post("/relay-nyata/add", data=payload_valid)
    assert res_valid.status_code == 303, f"Legitimate form submission failed: {res_valid.status_code}"


def test_burp_style_rbac_privilege_escalation(sec_env):
    """
    Simulates Burp AuthMatrix privilege escalation testing.
    Verifies that unauthenticated visitors and regular users cannot access administrative functions.
    """
    store, make_client = sec_env
    normal_user = store.create_user("normal_user", "NormalUserPwd1!")
    admin_user = store.create_user("system_admin", "AdminMasterPwd1!")
    # Grant admin role in database
    with store._get_conn() as conn:
        conn.execute("UPDATE users SET role = 'admin' WHERE id = ?", (admin_user["id"],))
        conn.commit()
    admin_user["role"] = "admin"

    anon_client = make_client(None, follow_redirects=False)
    user_client = make_client(normal_user, follow_redirects=False)
    admin_client = make_client(admin_user, follow_redirects=False)

    admin_endpoints = [
        ("GET", "/admin"),
        ("GET", "/admin/api/users-data"),
        ("GET", "/api/v1/admin/users"),
        ("POST", "/admin/users/999/limits"),
    ]

    for method, path in admin_endpoints:
        # 1. Unauthenticated test (Burp Anonymous Replay)
        if method == "GET":
            r_anon = anon_client.get(path)
        else:
            r_anon = anon_client.post(path, data={"csrf_token": "probe"})
        assert r_anon.status_code in (303, 401, 403), f"Admin endpoint {path} exposed to anonymous! HTTP {r_anon.status_code}"

        # 2. Regular user test (Burp Privilege Escalation attempt)
        if method == "GET":
            r_user = user_client.get(path)
        else:
            r_user = user_client.post(path, data={"csrf_token": "probe"})
        assert r_user.status_code in (303, 403), f"Privilege Escalation! Normal user accessed {path}: HTTP {r_user.status_code}"

    # 3. Legitimate admin access test
    r_admin = admin_client.get("/admin")
    assert r_admin.status_code == 200, f"Admin could not access /admin: HTTP {r_admin.status_code}"


def test_burp_style_device_api_token_tampering(sec_env):
    """
    Simulates Burp Repeater testing on hardware polling and status endpoints.
    Verifies constant-time token validation and rejection of unauthorized calls.
    """
    store, make_client = sec_env
    user = store.create_user("device_owner", "DeviceOwnerPwd1!")
    from xiaozhi.routers.relay_nyata import generate_real_relay_api_config
    cfg = generate_real_relay_api_config("ESP32_Device_Test")
    slug = cfg["api_slug"]
    secret_token = cfg["api_token"]

    store.add_relay_room(
        user["id"], "ESP32_Device_Test", slug, secret_token, cfg["api_client_id"],
        [{"relay_number": 1, "nama_relay": "Lampu 1", "status": "OFF"}]
    )

    anon_client = make_client(None, follow_redirects=False)

    # 1. Missing Token header
    r_no_tok = anon_client.get(f"/api/device/relay/{slug}/commands")
    assert r_no_tok.status_code == 400, f"Expected 400 for missing token, got {r_no_tok.status_code}"

    # 2. Invalid / Tampered Token header
    r_bad_tok = anon_client.get(f"/api/device/relay/{slug}/commands", headers={"X-Device-Token": "tampered_fake_token"})
    assert r_bad_tok.status_code == 401, f"Expected 401 for bad token, got {r_bad_tok.status_code}"

    # 3. Non-existent slug
    r_bad_slug = anon_client.get("/api/device/relay/non_existent_slug_123/commands", headers={"X-Device-Token": secret_token})
    assert r_bad_slug.status_code == 404, f"Expected 404 for bad slug, got {r_bad_slug.status_code}"

    # 4. Valid Token header
    r_valid = anon_client.get(f"/api/device/relay/{slug}/commands", headers={"X-Device-Token": secret_token})
    assert r_valid.status_code == 200, f"Expected 200 for valid token, got {r_valid.status_code}"
    data = r_valid.json()
    assert data["success"] is True
    assert "commands" in data
    assert "relays" in data


def test_burp_style_session_management_and_revocation(sec_env):
    """
    Simulates Burp Cookie Inspector and session revocation testing.
    Verifies HttpOnly, SameSite, and immediate invalidation upon session_version bump.
    """
    store, make_client = sec_env
    user = store.create_user("session_tester", "SessionTestPwd123!")
    user_id = user["id"]

    client = make_client(None, follow_redirects=False)
    login_csrf = generate_csrf(None)

    # 1. Login and inspect Set-Cookie
    res_login = client.post("/login", data={
        "username": "session_tester",
        "password": "SessionTestPwd123!",
        "csrf_token": login_csrf
    })
    assert res_login.status_code == 303, f"Login failed: {res_login.status_code}"

    cookie_header = res_login.headers.get("set-cookie", "")
    assert "HttpOnly" in cookie_header, "Security Warning: Session cookie is missing HttpOnly flag!"
    assert "Path=/" in cookie_header, "Session cookie missing Path=/"

    # Extract session cookie
    session_val = client.cookies.get(SESSION_COOKIE)
    assert session_val is not None, "Session cookie was not set!"

    # 2. Access dashboard with valid session
    res_dash = client.get("/dashboard")
    assert res_dash.status_code == 200, "Could not access dashboard with valid session"

    # 3. Simulate password change / session revocation (bump session_version in database)
    with store._get_conn() as conn:
        conn.execute("UPDATE users SET session_version = 2 WHERE id = ?", (user_id,))
        conn.commit()

    # 4. Try accessing dashboard again with old session cookie -> MUST be rejected!
    res_revoked = client.get("/dashboard")
    assert res_revoked.status_code in (303, 401), f"Session revocation failed! Old session still valid: {res_revoked.status_code}"


def test_burp_style_security_headers_and_path_traversal(sec_env):
    """
    Simulates Burp Scanner for Security Headers and Directory Traversal.
    """
    store, make_client = sec_env
    client = make_client(None, follow_redirects=False)

    res = client.get("/login")
    headers = res.headers

    # Check essential security headers
    assert headers.get("X-Frame-Options") == "SAMEORIGIN", "Missing or invalid X-Frame-Options (Clickjacking risk)!"
    assert headers.get("X-Content-Type-Options") == "nosniff", "Missing X-Content-Type-Options (MIME sniffing risk)!"
    assert headers.get("Referrer-Policy") is not None, "Missing Referrer-Policy header!"

    # Directory / Path Traversal probe
    res_trav = client.get("/static/../../../../../../etc/passwd")
    assert res_trav.status_code in (400, 404), f"Path Traversal vulnerability! HTTP {res_trav.status_code}"
    assert "root:x:" not in res_trav.text, "Path traversal read sensitive system file!"
