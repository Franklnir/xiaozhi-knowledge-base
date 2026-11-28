"""MCP admin routes retain authentication and CSRF checks after extraction."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from xiaozhi.routers import admin, admin_mcp


def _client():
    app = FastAPI()
    app.include_router(admin.router)
    return TestClient(app)


def test_mcp_health_requires_admin(monkeypatch):
    client = _client()

    def deny(_request):
        raise HTTPException(status_code=403)

    monkeypatch.setattr(admin_mcp, "require_admin", deny)
    assert client.get("/admin/api/mcp/health").status_code == 403

    class Store:
        def list_xiaozhi_tokens(self):
            return []

    monkeypatch.setattr(admin_mcp, "require_admin", lambda _request: {"id": 1, "role": "admin"})
    monkeypatch.setattr(admin_mcp, "get_store", lambda: Store())
    response = client.get("/admin/api/mcp/health")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["health"]["total_stored_endpoints"] == 0


def test_mcp_disconnect_checks_csrf_before_mutation(monkeypatch):
    client = _client()
    deleted = []

    class Store:
        def delete_xiaozhi_token(self, user_id):
            deleted.append(user_id)
            return True

    monkeypatch.setattr(admin_mcp, "require_admin", lambda _request: {"id": 1, "role": "admin"})
    monkeypatch.setattr(admin_mcp, "get_store", lambda: Store())

    def deny_csrf(*_args):
        raise HTTPException(status_code=403)

    monkeypatch.setattr(admin_mcp, "validate_csrf", deny_csrf)
    path = "/admin/api/mcp/disconnect/12"
    assert client.post(path, data={"csrf_token": "invalid"}).status_code == 403
    assert deleted == []

    monkeypatch.setattr(admin_mcp, "validate_csrf", lambda *_args: None)
    monkeypatch.setattr(admin_mcp, "cancel_mcp_bridges", lambda *_args: None)
    monkeypatch.setattr(admin_mcp, "clear_mcp_state", lambda *_args: None)
    monkeypatch.setattr(admin_mcp, "signal_mcp_reload", lambda: None)
    response = client.post(path, data={"csrf_token": "valid"})
    assert response.status_code == 200
    assert response.json()["deleted"] is True
    assert deleted == [12]
