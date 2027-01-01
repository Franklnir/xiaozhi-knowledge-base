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
    from xiaozhi.services import clova_release_service as crs

    monkeypatch.setenv("CLOVA_OTA_DIR", str(tmp_path))
    monkeypatch.setenv("SERVER_BASE_URL", "https://xiaozhiscig.biz.id")
    monkeypatch.setattr(crs.storage_service, "_get_s3", lambda: None)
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
    assert r5.headers.get("X-Request-ID")


def test_clova_release_service_isolation_and_validation(tmp_path, monkeypatch):
    import pytest
    from pathlib import Path
    from xiaozhi.services import clova_release_service as crs

    ota_dir = tmp_path / "ota"
    rel_dir = tmp_path / "rel"
    monkeypatch.setenv("CLOVA_OTA_DIR", str(ota_dir))
    monkeypatch.setenv("CLOVA_RELEASE_DIR", str(rel_dir))
    # Force local fallback in unit test (no live S3 calls)
    monkeypatch.setattr(crs.storage_service, "_get_s3", lambda: None)

    # 1. OTA upload rejects non-ELF (e.g. ESP32 .bin)
    with pytest.raises(ValueError, match="ELF"):
        crs.save_clova_ota_release(
            component="clova-agent",
            version="1.6.1",
            notes="invalid bin",
            file_bytes=b"\xe9\x00\x00\x00" + b"ESP32_BIN" * 20,
            admin_user={"username": "admin"},
            request_id="req_test_ota_1",
        )

    # 2. OTA upload accepts valid ARM64 ELF and syncs to /api/clova/ota/latest
    elf_bytes = b"\x7fELF" + b"\x02\x01\x01\x00" + (b"CLOVA_OTA" * 64)
    ota_manifest = crs.save_clova_ota_release(
        component="clova-agent",
        version="1.6.1",
        notes="Update v1.6.1",
        file_bytes=elf_bytes,
        admin_user={"username": "admin"},
        request_id="req_test_ota_2",
    )
    assert ota_manifest["preset_scope"] == "clova_on_plus"
    assert ota_manifest["version"] == "1.6.1"
    latest = clova_router._load_clova_ota_latest(request_id="req_test_ota_3")
    assert latest["available"] is True
    assert latest["version"] == "1.6.1"
    assert latest["sha256"] == ota_manifest["sha256"]

    # 3. Release ZIP rejects non-ZIP
    with pytest.raises(ValueError, match="ZIP"):
        crs.save_clova_release_bundle(
            version="1.6.1",
            notes="not zip",
            filename="bad.bin",
            file_bytes=b"NOTAZIP" * 30,
            admin_user={"username": "admin"},
            request_id="req_test_rel_1",
        )

    # 4. Release ZIP accepts valid PK\x03\x04 ZIP and scopes strictly to clova_on_plus
    fake_zip = b"PK\x03\x04" + (b"\x00" * 200)
    rel_manifest = crs.save_clova_release_bundle(
        version="1.6.1",
        notes="Paket installer Windows + Zadig + panduan",
        filename="Clova-Xiaozhi-Simple-Release-v1.6.1.zip",
        file_bytes=fake_zip,
        admin_user={"username": "admin"},
        request_id="req_test_rel_2",
    )
    assert rel_manifest["preset_scope"] == "clova_on_plus"
    info = crs.get_clova_release_bundle_info()
    assert info["available"] is True
    assert info["preset_scope"] == "clova_on_plus"
    assert info["installer_windows"] == "KLIK-INI-Installer-Clova-Windows.exe"

    kind, target, _ = crs.get_clova_release_download_target()
    assert kind == "local"
    assert isinstance(target, Path)
    assert target.read_bytes() == fake_zip


def test_clova_templates_have_step3_download_ota_online_and_mode_lock():
    from pathlib import Path

    wf = Path("templates/web_flasher.html").read_text(encoding="utf-8")
    assert "step3ClovaDownloadView" in wf
    assert "KLIK-INI-Installer-Clova-Windows.exe" in wf
    assert "/api/v1/flasher/clova/release-bundle/download" in wf

    clova_tpl = Path("templates/clova.html").read_text(encoding="utf-8")
    assert "Harap stop lagu terlebih dahulu sebelum mengubah mode pemutaran." in clova_tpl
    assert "Perangkat Anda sedang offline." in clova_tpl
    assert "pastikan Clova tetap dalam kondisi online selama proses update berlangsung" in clova_tpl
    assert "bluetooth:'#06b6d4'" in clova_tpl
    # Dedicated #clovaOfflineOverlay (separate from #clovaGateOverlay) for Pure Bluetooth / Offline guidance
    assert 'id="clovaOfflineOverlay"' in clova_tpl
    assert 'id="clovaGateOverlay"' in clova_tpl
    assert "is-offline-overlay" in clova_tpl
    assert "function syncClovaOfflineOverlay()" in clova_tpl
    assert "tahan tombol O (tengah)" in clova_tpl
    assert "lampu LED berubah hijau" in clova_tpl
    assert "5 menit" in clova_tpl
    assert "Tutup Sementara" in clova_tpl
    assert "if (!hasTok || !everConn || shell.classList.contains('is-locked'))" in clova_tpl
    # Active 4s OTA status polling fallback prevents false OTA timeouts when SSE drops
    assert "async function pollClovaOtaStatusNow()" in clova_tpl
    assert "stopOtaFlowTimers()" in clova_tpl
    assert "}, 4000);" in clova_tpl
    assert "prevConnectedAt" in clova_tpl
    assert "function compareSemver(" in clova_tpl

    from xiaozhi.mcp.clova_tools import _gateway_command_timeout
    assert _gateway_command_timeout({"action": "set_bluetooth", "enabled": True}) == 25
    assert _gateway_command_timeout({"action": "set_volume", "volume": 50}) == 10

