"""Preset catalog, encrypted key handling, and atomic access-data storage."""

import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any, Dict



logger = logging.getLogger("xiaozhi.preset_approval")

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent

# Preset bawaan awal pabrik (Fallback / Seed)
DEFAULT_PRESETS: Dict[str, Dict[str, Any]] = {
    "esp32s3_cam": {
        "id": "esp32s3_cam",
        "title": "ESP32-S3 N16R8 / CAM (Full Factory Merged 0x0)",
        "name": "ESP32-S3 N16R8 / CAM (Full Factory Merged 0x0)",
        "filename": "esp32_s3_n16r8_cam_full_factory.bin",
        "enc_rel_path": "protected_assets/firmware/esp32_s3_n16r8_cam_full_factory.bin.enc",
        "offset": "0x0",
        "size_bytes": 9651352,
        "chip": "ESP32-S3",
        "flash_mode": "esp32_webserial",
        "description": "Full Factory Merged Binary untuk board baru kosong ESP32-S3 N16R8 dengan modul kamera & layar ST7789. Lengkap bootloader, partition table, OTA, app, suara & aset UI.",
        "active_version": "v001",
        "versions": [
            {
                "version": "v001",
                "filename": "esp32_s3_n16r8_cam_full_factory.bin",
                "storage_bucket": "local-private",
                "storage_key": "protected_assets/firmware/esp32_s3_n16r8_cam_full_factory.bin.enc",
                "size_bytes": 9651352,
                "sha256": "3bac682cf9a943ea0d2fbf0312d48614f928da1536769117b359e0022530799f",
                "changelog": "Rilis awal Full Factory Merged",
                "uploaded_at": "2026-09-20T00:00:00+00:00",
                "uploaded_by": "system",
            }
        ],
    },
    "clova_on_plus": {
        "id": "clova_on_plus",
        "title": "LINE / Naver Clova ON+ (Xiaozhi Rust Firmware)",
        "name": "LINE / Naver Clova ON+ (Xiaozhi Rust Firmware)",
        "filename": "clova-xiaozhi-rs-v1.2.3-aarch64.bin",
        "enc_rel_path": "protected_assets/firmware/clova_xiaozhi_rs_v123.bin",
        "offset": "WebUSB / Web OTA",
        "size_bytes": 2363864,
        "chip": "Amlogic A113D (Linux ARM64)",
        "flash_mode": "clova_webusb",
        "is_free": True,
        "description": "GRATIS untuk semua pengguna — Firmware Rust ringan untuk speaker pintar LINE/Naver Clova ON+ (Amlogic A113D). Mendukung WebUSB BootROM (1B8E:C003), Web Console (:8080), Web OTA, Equalizer 5-Band, dan Dual Wi-Fi Failover.",
        "active_version": "v001",
        "versions": [
            {
                "version": "v001",
                "filename": "clova-xiaozhi-rs-v1.2.3-aarch64.bin",
                "storage_bucket": "local-free",
                "storage_key": "protected_assets/firmware/clova_xiaozhi_rs_v123.bin",
                "unencrypted": True,
                "size_bytes": 2363864,
                "sha256": "1dfce008ed29eec0353f90b1f346503219a45ab1205613e9dbd332ebb8602671",
                "changelog": "Rilis v1.2.3: Rust firmware ringan AArch64 untuk Clova ON+ (Web Console :8080, Web OTA, 5-Band DSP Equalizer, Dual Wi-Fi Failover, Static IP).",
                "uploaded_at": "2026-12-18T00:00:00+00:00",
                "uploaded_by": "system",
            }
        ],
    },
}

# Mapping global kompatibilitas
PRESETS = DEFAULT_PRESETS


def _get_data_file() -> Path:
    p1 = PROJECT_ROOT / "data" / "preset_flasher_access.json"
    if p1.parent.exists():
        return p1
    p2 = Path("data/preset_flasher_access.json")
    p2.parent.mkdir(parents=True, exist_ok=True)
    return p2


def _migrate_granted_users_data(data: Dict[str, Any]) -> bool:
    """
    Memastikan struktur granted_users mendukung multi-preset per user,
    serta memulihkan lisensi yang pernah diklaim sebelumnya (agar tidak hilang akibat bug single-preset lama).
    Dijalankan 1 kali saat migrasi schema_version < 2.
    """
    if data.get("_schema_version", 0) >= 2:
        return False

    changed = True
    data["_schema_version"] = 2

    granted = data.setdefault("granted_users", {})
    if not isinstance(granted, dict):
        granted = {}
        data["granted_users"] = granted

    # 1. Pastikan setiap user entry memiliki dictionary 'presets'
    for uname, uentry in list(granted.items()):
        if not isinstance(uentry, dict):
            continue
        presets_map = uentry.setdefault("presets", {})
        if "preset_id" in uentry and uentry["preset_id"] not in presets_map:
            pid = str(uentry["preset_id"]).strip()
            if pid:
                presets_map[pid] = {
                    "granted_by": uentry.get("granted_by", "system"),
                    "granted_at": uentry.get("granted_at", ""),
                    "request_id": uentry.get("request_id", "legacy_init"),
                }

    # 2. Replay all used claim_codes to restore any lost claims for users who claimed multiple presets
    for c in data.get("claim_codes", []):
        if c.get("is_used") and c.get("claimed_by"):
            uname = str(c["claimed_by"]).strip().lower()
            pid = str(c.get("preset_id", "esp32s3_cam")).strip()
            if not uname or not pid:
                continue
            uentry = granted.setdefault(uname, {})
            presets_map = uentry.setdefault("presets", {})
            if pid not in presets_map:
                presets_map[pid] = {
                    "granted_by": f"code:{c.get('code')}",
                    "granted_at": c.get("claimed_at", ""),
                    "request_id": f"restore_{c.get('id', 'code')}",
                }
                uentry["preset_id"] = pid
                uentry["last_updated"] = c.get("claimed_at", "")

    # 3. Replay all approved requests
    for r in data.get("requests", []):
        if r.get("status") == "APPROVED" and r.get("username"):
            uname = str(r["username"]).strip().lower()
            pid = str(r.get("preset_id", "esp32s3_cam")).strip()
            if not uname or not pid:
                continue
            uentry = granted.setdefault(uname, {})
            presets_map = uentry.setdefault("presets", {})
            if pid not in presets_map:
                presets_map[pid] = {
                    "granted_by": r.get("reviewed_by", "admin"),
                    "granted_at": r.get("reviewed_at", ""),
                    "request_id": f"restore_req_{r.get('id', 'req')}",
                }
                uentry["preset_id"] = pid
                uentry["last_updated"] = r.get("reviewed_at", "")

    return changed


def _load_data() -> Dict[str, Any]:
    data_file = _get_data_file()
    if not data_file.exists():
        return {
            "requests": [],
            "granted_users": {},
            "presets": dict(DEFAULT_PRESETS),
            "claim_codes": [],
        }
    try:
        with open(data_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            if "requests" not in data:
                data["requests"] = []
            if "granted_users" not in data:
                data["granted_users"] = {}
            if "presets" not in data:
                data["presets"] = dict(DEFAULT_PRESETS)
            else:
                # Merge default presets if not present
                presets_upgraded = False
                for k, v in DEFAULT_PRESETS.items():
                    if k not in data["presets"]:
                        data["presets"][k] = dict(v)
                        presets_upgraded = True
                # Auto-upgrade stale clova_on_plus seed (v000 / empty versions) and enforce free flag
                clova_rec = data["presets"].get("clova_on_plus")
                clova_default = DEFAULT_PRESETS.get("clova_on_plus")
                if isinstance(clova_rec, dict) and isinstance(clova_default, dict):
                    if clova_rec.get("is_free") is not True:
                        clova_rec["is_free"] = True
                        presets_upgraded = True
                    if clova_rec.get("flash_mode") != "clova_webusb":
                        clova_rec["flash_mode"] = "clova_webusb"
                        presets_upgraded = True
                    if (
                        not clova_rec.get("versions")
                        or str(clova_rec.get("active_version") or "").strip() in ("", "v000")
                    ):
                        clova_rec["versions"] = list(clova_default["versions"])
                        clova_rec["active_version"] = clova_default["active_version"]
                        clova_rec["filename"] = clova_default["filename"]
                        clova_rec["enc_rel_path"] = clova_default["enc_rel_path"]
                        clova_rec["size_bytes"] = clova_default["size_bytes"]
                        clova_rec["description"] = clova_default["description"]
                        presets_upgraded = True
                if presets_upgraded:
                    _save_data(data)
            if "claim_codes" not in data:
                data["claim_codes"] = []
            
            # Migrasi data otomatis untuk mendukung multi-preset
            if _migrate_granted_users_data(data):
                _save_data(data)

            return data
    except Exception as e:
        logger.error(f"Gagal memuat preset_flasher_access.json: {e}")
        return {
            "requests": [],
            "granted_users": {},
            "presets": dict(DEFAULT_PRESETS),
            "claim_codes": [],
        }


def _save_data(data: Dict[str, Any]) -> None:
    data_file = _get_data_file()
    data_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = data_file.with_suffix(f".tmp.{secrets.token_hex(4)}")
    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        try:
            os.replace(temp_file, data_file)
        except (PermissionError, OSError):
            import time
            time.sleep(0.05)
            try:
                os.replace(temp_file, data_file)
            except Exception:
                with open(data_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
                if temp_file.exists():
                    try:
                        temp_file.unlink()
                    except Exception:
                        pass
    except Exception as e:
        logger.error(f"Gagal menyimpan preset_flasher_access.json: {e}")
        if temp_file.exists():
            try:
                temp_file.unlink()
            except Exception:
                pass


