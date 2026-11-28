"""Relay project download keeps its access checks after router extraction."""

import io
import zipfile

from fastapi.testclient import TestClient

from xiaozhi.main import app
from xiaozhi.routers import relay_project_zip


def test_project_zip_requires_own_room(monkeypatch):
    class Store:
        def get_relay_room(self, owner_id, room_id):
            return {"nama_tempat": "Dapur", "api_slug": "dapur", "jumlah_relay": 2} if room_id == 7 else None

    monkeypatch.setattr(relay_project_zip, "get_store", lambda: Store())
    client = TestClient(app)
    path = "/api/relay-nyata/7/download-project-zip"

    monkeypatch.setattr(relay_project_zip, "get_current_user", lambda request: None)
    denied = client.get(path)
    assert denied.status_code == 401
    assert denied.headers["x-request-id"]

    monkeypatch.setattr(relay_project_zip, "get_current_user", lambda request: {"id": 1})
    missing = client.get("/api/relay-nyata/8/download-project-zip")
    assert missing.status_code == 404
    assert missing.headers["x-request-id"]

    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-request-id"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert any(name.endswith(".ino") for name in names)
        assert any(name.endswith("README_PANDUAN_PLUG_PLAY.txt") for name in names)
