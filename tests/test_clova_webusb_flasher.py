import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaozhi.routers import admin_firmware_ui as admin_fw_router_mod
from xiaozhi.routers import chat as chat_router_mod
from xiaozhi.services import clova_flasher_service, preset_approval_service, preset_storage


def _make_aarch64_elf(payload: bytes = b"clova-rust-v1.2.3") -> bytes:
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # 64-bit
    header[5] = 1  # little-endian
    struct.pack_into("<H", header, 18, 0xB7)  # EM_AARCH64
    return bytes(header) + payload


def _make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def clova_test_env(tmp_path: Path, monkeypatch):
    access_file = tmp_path / "preset_flasher_access.json"
    audit_file = tmp_path / "flasher_audit.jsonl"
    secret = "clova-ci-test-secret-key"

    raw_elf = _make_aarch64_elf(b"clova-xiaozhi-rs-test-binary" * 100)
    raw_esp32 = b"\xe9" + b"esp32-paid-firmware-binary" * 100
    nonce = b"\x01" * 12
    aes = AESGCM(hashlib.sha256(secret.encode()).digest())
    enc_clova = nonce + aes.encrypt(nonce, raw_elf, None)
    enc_esp32 = nonce + aes.encrypt(nonce, raw_esp32, None)
    sha_clova = hashlib.sha256(raw_elf).hexdigest()
    sha_esp32 = hashlib.sha256(raw_esp32).hexdigest()

    seed = {
        "_schema_version": 2,
        "requests": [],
        "granted_users": {
            "esp32_buyer": {
                "username": "esp32_buyer",
                "presets": {
                    "esp32s3_cam": {
                        "preset_id": "esp32s3_cam",
                        "granted_by": "admin",
                        "granted_at": "2026-12-19T00:00:00+00:00",
                    }
                },
            }
        },
        "claim_codes": [],
        "presets": {
            "esp32s3_cam": {
                "id": "esp32s3_cam",
                "title": "ESP32-S3 N16R8 / CAM (Full Factory Merged 0x0)",
                "name": "ESP32-S3 N16R8 / CAM (Full Factory Merged 0x0)",
                "chip": "ESP32-S3",
                "flash_mode": "esp32_webserial",
                "offset": "0x0",
                "filename": "esp32_s3_n16r8_cam_full_factory.bin",
                "size_bytes": len(raw_esp32),
                "active_version": "v001",
                "versions": [
                    {
                        "version": "v001",
                        "filename": "esp32_s3_n16r8_cam_full_factory.bin",
                        "storage_bucket": "local-private",
                        "storage_key": "firmware_presets/esp32s3_cam/v001.bin.enc",
                        "size_bytes": len(raw_esp32),
                        "sha256": sha_esp32,
                        "changelog": "Rilis ESP32-S3",
                        "uploaded_at": "2026-12-19T00:00:00+00:00",
                        "uploaded_by": "admin",
                    }
                ],
            },
            "clova_on_plus": {
                "id": "clova_on_plus",
                "title": "LINE / Naver Clova ON+ (Xiaozhi Rust Firmware)",
                "name": "LINE / Naver Clova ON+ (Xiaozhi Rust Firmware)",
                "chip": "Amlogic A113D (Linux ARM64)",
                "flash_mode": "clova_webusb",
                "is_free": True,
                "offset": "WebUSB / Web OTA",
                "filename": "clova-xiaozhi-rs-v123.bin",
                "size_bytes": len(raw_elf),
                "active_version": "v001",
                "versions": [
                    {
                        "version": "v001",
                        "filename": "clova-xiaozhi-rs-v123.bin",
                        "storage_bucket": "local-private",
                        "storage_key": "firmware_presets/clova_on_plus/v001.bin.enc",
                        "size_bytes": len(raw_elf),
                        "sha256": sha_clova,
                        "changelog": "Rilis Clova Rust v1.2.3",
                        "uploaded_at": "2026-12-19T00:00:00+00:00",
                        "uploaded_by": "admin",
                    }
                ],
            },
        },
    }
    access_file.write_text(json.dumps(seed, indent=2), encoding="utf-8")

    monkeypatch.setattr(preset_storage, "_get_data_file", lambda: access_file)
    monkeypatch.setattr(clova_flasher_service, "_get_audit_log_path", lambda: audit_file)
    monkeypatch.setattr(preset_approval_service, "ensure_default_presets_in_bucket", lambda: None)
    monkeypatch.setattr(preset_approval_service, "_get_candidate_secrets", lambda: [secret])
    monkeypatch.setattr(clova_flasher_service, "_get_ticket_secret", lambda: hashlib.sha256(secret.encode()).digest())
    monkeypatch.setattr(
        preset_approval_service.storage_service,
        "get_encrypted_preset_bytes",
        lambda bucket, key: enc_clova if "clova_on_plus" in key else enc_esp32,
    )
    clova_flasher_service._ACTIVE_TICKETS.clear()

    app = FastAPI()
    app.include_router(chat_router_mod.router)
    app.include_router(admin_fw_router_mod.router)

    return {
        "client": TestClient(app),
        "raw_elf": raw_elf,
        "raw_esp32": raw_esp32,
        "sha_clova": sha_clova,
        "sha_esp32": sha_esp32,
        "audit_file": audit_file,
    }


def test_clova_upload_validation_blocks_unsafe_and_wrong_arch():
    valid_elf = _make_aarch64_elf()
    res = clova_flasher_service.validate_clova_upload(valid_elf, "clova-xiaozhi-rs")
    assert res["artifact_kind"] == "aarch64_elf"

    # x86_64 ELF must be rejected
    bad_elf = bytearray(_make_aarch64_elf())
    struct.pack_into("<H", bad_elf, 18, 0x3E)
    with pytest.raises(ValueError, match="AArch64"):
        clova_flasher_service.validate_clova_upload(bytes(bad_elf), "x86.bin")

    # Clean ZIP accepted
    good_zip = _make_zip({"README.txt": b"hello", "firmware/clova.bin": valid_elf})
    res_zip = clova_flasher_service.validate_clova_upload(good_zip, "installer.zip")
    assert res_zip["artifact_kind"] == "zip_package"

    # Zip-Slip path traversal rejected
    evil_zip = _make_zip({"../../evil.txt": b"pwned"})
    with pytest.raises(ValueError, match="path traversal"):
        clova_flasher_service.validate_clova_upload(evil_zip, "evil.zip")

    # Arbitrary text file rejected
    with pytest.raises(ValueError):
        clova_flasher_service.validate_clova_upload(b"just plain text not firmware!!", "notes.txt")


def test_clova_preset_sanitization_and_strict_free_isolation(clova_test_env):
    clova = preset_approval_service.get_preset("clova_on_plus")
    safe_clova = preset_approval_service.sanitize_preset_for_client(clova)
    assert safe_clova["flash_mode"] == "clova_webusb"
    assert safe_clova["is_free"] is True
    assert "storage_bucket" not in json.dumps(safe_clova)
    assert "storage_key" not in json.dumps(safe_clova)

    esp = preset_approval_service.get_preset("esp32s3_cam")
    safe_esp = preset_approval_service.sanitize_preset_for_client(esp)
    assert safe_esp["flash_mode"] == "esp32_webserial"
    assert safe_esp["is_free"] is False

    # Anonymous user gets ONLY clova_on_plus, never ESP32 presets
    anon_presets = preset_approval_service.get_user_authorized_presets(None, ["esp32s3_cam", "clova_on_plus"])
    assert anon_presets == ["clova_on_plus"]
    assert preset_approval_service.is_user_authorized(None, "clova_on_plus") is True
    assert preset_approval_service.is_user_authorized(None, "esp32s3_cam") is False
    assert preset_approval_service.is_user_authorized(None, "esp32c3_mini") is False


def test_clova_is_free_for_anyone_while_esp32_stays_locked(clova_test_env, monkeypatch):
    client = clova_test_env["client"]
    stranger = {"id": 502, "username": "stranger", "role": "user"}

    # Anonymous user can check status, stream, and download Clova ON+ via single-use ticket
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: None)

    r_st = client.get("/api/v1/flasher/preset/clova_on_plus/status")
    assert r_st.status_code == 200
    st = r_st.json()
    assert st["authorized"] is True
    assert st["is_free"] is True
    assert st["status"] == "FREE"
    assert st["active_version"] == "v001"

    r_stream = client.get("/api/v1/flasher/preset/clova_on_plus/stream?version=v001")
    assert r_stream.status_code == 200
    assert r_stream.content == clova_test_env["raw_elf"]
    assert r_stream.headers.get("X-Request-ID")

    r_tkt = client.post("/api/v1/flasher/preset/clova_on_plus/download-ticket", json={"version": "v001"})
    assert r_tkt.status_code == 200
    tkt = r_tkt.json()
    assert tkt["success"] is True

    r_dl = client.get(tkt["download_url"])
    assert r_dl.status_code == 200
    assert r_dl.content == clova_test_env["raw_elf"]

    # Replay still blocked even for free ticket
    r_replay = client.get(tkt["download_url"])
    assert r_replay.status_code == 403
    assert r_replay.json()["error_code"] == "TICKET_INVALID_OR_EXPIRED"

    # Meanwhile, ESP32-S3 MUST stay strictly blocked for anonymous and unlicensed users
    r_esp_stream_anon = client.get("/api/v1/flasher/preset/esp32s3_cam/stream")
    assert r_esp_stream_anon.status_code == 403
    r_esp_tkt_anon = client.post("/api/v1/flasher/preset/esp32s3_cam/download-ticket", json={"version": "v001"})
    assert r_esp_tkt_anon.status_code == 401

    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: stranger)
    r_esp_stream_stranger = client.get("/api/v1/flasher/preset/esp32s3_cam/stream")
    assert r_esp_stream_stranger.status_code == 403
    r_esp_tkt_stranger = client.post("/api/v1/flasher/preset/esp32s3_cam/download-ticket", json={"version": "v001"})
    assert r_esp_tkt_stranger.status_code == 403


def test_single_use_hmac_ticket_security_and_request_id_audit(clova_test_env, monkeypatch):
    client = clova_test_env["client"]
    buyer = {"id": 501, "username": "esp32_buyer", "role": "user"}
    stranger = {"id": 502, "username": "stranger", "role": "user"}
    admin = {"id": 1, "username": "admin", "role": "admin"}

    # 1. Anonymous user rejected on licensed ESP32 preset with 401 + X-Request-ID
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: None)
    r_anon = client.post("/api/v1/flasher/preset/esp32s3_cam/download-ticket", json={"version": "v001"})
    assert r_anon.status_code == 401
    assert r_anon.headers.get("X-Request-ID")
    assert r_anon.json()["request_id"] == r_anon.headers["X-Request-ID"]

    # 2. Unauthorized logged-in user rejected with 403 + X-Request-ID
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: stranger)
    r_forbid = client.post("/api/v1/flasher/preset/esp32s3_cam/download-ticket", json={"version": "v001"})
    assert r_forbid.status_code == 403
    forbid_req_id = r_forbid.headers.get("X-Request-ID")
    assert forbid_req_id
    assert r_forbid.json()["error_code"] == "LICENSE_REQUIRED"

    # 3. Authorized buyer gets a one-time signed ticket
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: buyer)
    r_tkt = client.post("/api/v1/flasher/preset/esp32s3_cam/download-ticket", json={"version": "v001"})
    assert r_tkt.status_code == 200
    tkt_data = r_tkt.json()
    assert tkt_data["success"] is True
    assert tkt_data["request_id"] == r_tkt.headers["X-Request-ID"]
    dl_url = tkt_data["download_url"]

    # 4. Different user cannot redeem buyer's ticket (and must NOT invalidate it)
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: stranger)
    r_stolen = client.get(dl_url)
    assert r_stolen.status_code == 403
    assert r_stolen.json()["error_code"] == "TICKET_OWNER_MISMATCH"
    assert r_stolen.headers.get("X-Request-ID")

    # 5. Tampered signature rejected
    monkeypatch.setattr(chat_router_mod, "get_current_user", lambda req: buyer)
    r_bad_sig = client.get(f"/api/v1/flasher/download/{tkt_data['ticket_id']}?sig=deadbeef")
    assert r_bad_sig.status_code == 403
    assert r_bad_sig.json()["error_code"] == "TICKET_SIGNATURE_INVALID"

    # 6. First legitimate download succeeds with decrypted bytes & security headers
    r_ok = client.get(dl_url)
    assert r_ok.status_code == 200
    assert r_ok.content == clova_test_env["raw_esp32"]
    assert r_ok.headers["X-Firmware-SHA256-Full"] == clova_test_env["sha_esp32"]
    assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in r_ok.headers["Cache-Control"]
    assert r_ok.headers.get("X-Request-ID")

    # 7. Replay with same ticket fails (single-use enforced)
    r_replay = client.get(dl_url)
    assert r_replay.status_code == 403
    assert r_replay.json()["error_code"] == "TICKET_INVALID_OR_EXPIRED"

    # 8. Admin can trace any error by Request ID
    monkeypatch.setattr(admin_fw_router_mod, "require_admin", lambda req: admin)
    r_audit = client.get(f"/admin/firmware/request-log/{forbid_req_id}")
    assert r_audit.status_code == 200
    audit_json = r_audit.json()
    assert audit_json["count"] >= 1
    assert audit_json["entries"][0]["error_code"] == "LICENSE_REQUIRED"
    assert audit_json["entries"][0]["username"] == "stranger"


def test_stale_v000_clova_auto_upgrades_and_serves_real_bundled_binary(tmp_path: Path, monkeypatch):
    access_file = tmp_path / "preset_flasher_access.json"
    stale = {
        "_schema_version": 2,
        "requests": [],
        "granted_users": {},
        "claim_codes": [],
        "presets": {
            "clova_on_plus": {
                "id": "clova_on_plus",
                "title": "LINE / Naver Clova ON+",
                "chip": "Amlogic A113D (Linux ARM64)",
                "flash_mode": "clova_webusb",
                "active_version": "v000",
                "versions": [],
            }
        },
    }
    access_file.write_text(json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(preset_storage, "_get_data_file", lambda: access_file)

    raw_bytes, meta = preset_approval_service.get_preset_version_binary("clova_on_plus")
    assert meta["version"] == "v001"
    assert len(raw_bytes) == 2363864
    assert raw_bytes[:4] == b"\x7fELF"
    assert hashlib.sha256(raw_bytes).hexdigest() == "1dfce008ed29eec0353f90b1f346503219a45ab1205613e9dbd332ebb8602671"
