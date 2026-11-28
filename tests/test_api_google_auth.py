from fastapi.testclient import TestClient

from xiaozhi import dependencies
from xiaozhi.database.sqlite_store import SQLiteStore
from xiaozhi.main import app
from xiaozhi.routers import api_v1_auth
from xiaozhi.services import firebase_service


class _GoogleTokenResponse:
    ok = True

    def json(self):
        return {"sub": "google-test-id", "email": "relay@example.test", "name": "Relay Test"}


def test_google_register_then_login_uses_same_account(tmp_path, monkeypatch):
    store = SQLiteStore(str(tmp_path / "google_auth.db"))
    monkeypatch.setattr(dependencies, "_store", store)
    monkeypatch.setattr(api_v1_auth, "enforce_predefined_limit", lambda *_: None)
    monkeypatch.setattr(api_v1_auth.requests, "get", lambda *_, **__: _GoogleTokenResponse())
    monkeypatch.setattr(firebase_service, "sync_firebase_user", lambda *_, **__: None)

    client = TestClient(app)
    registered = client.post("/api/v1/auth/google", json={"id_token": "fake", "action": "register"})
    assert registered.status_code == 200
    assert registered.headers["X-Request-ID"].startswith("req-")
    user_id = registered.json()["data"]["user"]["id"]

    logged_in = client.post("/api/v1/auth/google", json={"id_token": "fake", "action": "login"})
    assert logged_in.status_code == 200
    assert logged_in.json()["data"]["user"]["id"] == user_id
    assert logged_in.headers["X-Request-ID"] != registered.headers["X-Request-ID"]
