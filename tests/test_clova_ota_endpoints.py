import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaozhi.routers import clova as clova_router


def _build_app():
    app = FastAPI()
    app.include_router(clova_router.router)
    return app


def test_clova_ota_latest_and_download(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOVA_OTA_DIR", str(tmp_path))
    monkeypatch.setenv("SERVER_BASE_URL", "https://xiaozhiscig.biz.id")
    monkeypatch.setattr(clova_router, "require_user", lambda _req: {"id": 1, "username": "tester"})

    client = TestClient(_build_app())

    # 1. Empty directory -> available: False
    r0 = client.get("/api/clova/ota/latest")
    assert r0.status_code == 200
    assert r0.json()["available"] is False

    # 2. Seed valid ELF binary + manifest
    fake_elf = b"\x7fELF" + b"\x02\x01\x01\x00" + (b"CLOVA" * 100)
    sha = hashlib.sha256(fake_elf).hexdigest()
    (tmp_path / "clova-agent").write_bytes(fake_elf)
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "version": "1.6.1",
            "component": "clova-agent",
            "sha256": sha,
            "notes": "Auto-listening saat lagu selesai + Direct YouTube mode",
        }),
        encoding="utf-8",
    )

    r1 = client.get("/api/clova/ota/latest")
    assert r1.status_code == 200
    body = r1.json()
    assert body["available"] is True
    assert body["version"] == "1.6.1"
    assert body["component"] == "clova-agent"
    assert body["sha256"] == sha
    assert body["url"] == "https://xiaozhiscig.biz.id/api/clova/ota/download/clova-agent"

    # 3. Download returns exact ELF bytes & SHA-256 header
    r2 = client.get("/api/clova/ota/download/clova-agent")
    assert r2.status_code == 200
    assert r2.content == fake_elf
    assert r2.headers.get("X-Clova-OTA-SHA256") == sha

    # 4. Disallowed component is rejected with 404
    r3 = client.get("/api/clova/ota/download/etc-passwd")
    assert r3.status_code == 404

    # 5. Tampered binary (SHA mismatch) -> available: False
    (tmp_path / "clova-agent").write_bytes(b"\x7fELF" + b"TAMPERED")
    r4 = client.get("/api/clova/ota/latest")
    assert r4.status_code == 200
    assert r4.json()["available"] is False

    # 6. Non-ELF payload -> rejected on download
    (tmp_path / "clova-agent").write_bytes(b"<html>not an elf</html>")
    r5 = client.get("/api/clova/ota/download/clova-agent")
    assert r5.status_code == 404
