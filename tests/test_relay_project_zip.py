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


def test_relay_sketch_includes_xiaozhi_device_auth_from_env(monkeypatch):
    from pathlib import Path

    class Store:
        def get_relay_room(self, owner_id, room_id):
            return {
                "nama_tempat": "Teras",
                "api_slug": "teras-123456",
                "api_client_id": "device-teras-123456",
                "api_token": "tok_test_abc",
                "jumlah_relay": 2,
            }

    monkeypatch.setattr(relay_project_zip, "get_store", lambda: Store())
    monkeypatch.setattr(relay_project_zip, "get_current_user", lambda request: {"id": 1})
    monkeypatch.setenv("MQTT_DEVICE_USERNAME", "xiaozhi_device")
    monkeypatch.setenv("MQTT_DEVICE_PASSWORD", "test_mqtt_secret_99")

    client = TestClient(app)
    response = client.get("/api/relay-nyata/7/download-project-zip")
    assert response.status_code == 200

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        ino_names = [n for n in archive.namelist() if n.endswith(".ino")]
        assert len(ino_names) == 1
        ino_code = archive.read(ino_names[0]).decode("utf-8")

    assert 'const char* MQTT_USERNAME = "xiaozhi_device";' in ino_code
    assert 'const char* MQTT_PASSWORD = "test_mqtt_secret_99";' in ino_code
    assert "MQTT_USERNAME[0] != '\\0' && MQTT_PASSWORD[0] != '\\0'" in ino_code
    assert "mqttClient.connect(\n            dynamicClientId,\n            MQTT_USERNAME,\n            MQTT_PASSWORD," in ino_code

    tpl = Path("templates/relay_nyata.html").read_text(encoding="utf-8")
    assert "const MQTT_DEVICE_USERNAME =" in tpl
    assert "const MQTT_DEVICE_PASSWORD =" in tpl
    assert 'const char* MQTT_USERNAME = "${mqttUser}";' in tpl
    assert 'const char* MQTT_PASSWORD = "${mqttPass}";' in tpl
    assert "MQTT_USERNAME[0] != '\\\\0' && MQTT_PASSWORD[0] != '\\\\0'" in tpl
