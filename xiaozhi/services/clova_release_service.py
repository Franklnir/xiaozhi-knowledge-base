"""
Isolated Clova ON+ Release & OTA Storage Service.

Strictly scoped to `clova_on_plus` ONLY:
- `clova_release/`: Pre-packaged USB flasher ZIP bundle for Web Flasher Step 3.
  Stored in S3_BUCKET_PRIVATE (served via short-lived Pre-signed URL) with
  local filesystem fallback under `data/clova_release/`.
- `clova_ota/`: ARM64 ELF binaries (`clova-agent` / `clova-xiaozhi-rs`) and
  `manifest.json` for 1-click OTA on `/clova`. Stored permanently in
  S3_BUCKET_PRIVATE and mirrored to local cache `data/clova_ota/`.

NEVER accesses or exposes `firmware_presets/` (ESP32 encrypted firmwares).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from xiaozhi.config import S3_BUCKET_PRIVATE
from xiaozhi.services.object_storage import storage_service

logger = logging.getLogger("xiaozhi.clova.release")

CLOVA_PRESET_SCOPE = "clova_on_plus"
CLOVA_OTA_ALLOWED_COMPONENTS = {
    "clova-agent": "clova-agent",
    "clova-xiaozhi-rs": "clova-xiaozhi-rs",
}

S3_CLOVA_OTA_PREFIX = "clova_ota"
S3_CLOVA_RELEASE_PREFIX = "clova_release"
S3_CLOVA_RELEASE_ZIP_KEY = f"{S3_CLOVA_RELEASE_PREFIX}/Clova-Xiaozhi-Simple-Release.zip"
S3_CLOVA_RELEASE_MANIFEST_KEY = f"{S3_CLOVA_RELEASE_PREFIX}/manifest.json"

MAX_CLOVA_OTA_BYTES = 24 * 1024 * 1024       # 24 MB max for ARM64 ELF
MAX_CLOVA_RELEASE_ZIP_BYTES = 300 * 1024 * 1024  # 300 MB max for USB Release ZIP


def get_clova_ota_dir() -> Path:
    raw = (os.getenv("CLOVA_OTA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path("data") / "clova_ota"


def get_clova_release_dir() -> Path:
    raw = (os.getenv("CLOVA_RELEASE_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path("data") / "clova_release"


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_version(raw: str) -> str:
    ver = (raw or "").strip().lstrip("vV")
    if not ver:
        raise ValueError("Versi wajib diisi (contoh: 1.7.8).")
    if not re.fullmatch(r"[0-9A-Za-z._-]{1,32}", ver):
        raise ValueError("Format versi tidak valid (gunakan huruf/angka/titik, mis. 1.7.8).")
    return ver


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(str(tmp), str(target))


def _atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(target, raw)


# ---------------------------------------------------------------------------
# 1. CLOVA OTA (ARM64 ELF -> S3_BUCKET_PRIVATE/clova_ota/ + local cache)
# ---------------------------------------------------------------------------

def save_clova_ota_release(
    *,
    component: str,
    version: str,
    notes: str,
    file_bytes: bytes,
    admin_user: Dict[str, Any],
    request_id: str,
) -> Dict[str, Any]:
    comp = (component or "").strip()
    if comp not in CLOVA_OTA_ALLOWED_COMPONENTS:
        raise ValueError("Komponen OTA Clova tidak didukung (pilih clova-agent atau clova-xiaozhi-rs).")
    ver = _clean_version(version)
    if not file_bytes or len(file_bytes) <= 4:
        raise ValueError("File binary OTA kosong.")
    if len(file_bytes) > MAX_CLOVA_OTA_BYTES:
        raise ValueError("Ukuran file OTA melebihi batas maksimal 24 MB.")
    if file_bytes[:4] != b"\x7fELF":
        raise ValueError(
            "File bukan binary Linux ARM64 ELF yang valid (header harus \\x7fELF). "
            "Jangan unggah file .bin ESP32 ke jalur OTA Clova."
        )

    sha256_hex = hashlib.sha256(file_bytes).hexdigest()
    size_bytes = len(file_bytes)
    storage_backend = "local"

    manifest: Dict[str, Any] = {
        "preset_scope": CLOVA_PRESET_SCOPE,
        "version": ver,
        "component": comp,
        "sha256": sha256_hex,
        "size_bytes": size_bytes,
        "notes": (notes or "").strip()[:1000],
        "updated_at": _utc_now_iso(),
        "uploaded_by": str((admin_user or {}).get("username") or "admin"),
        "request_id": request_id,
    }

    # 1. Persist to S3_BUCKET_PRIVATE if configured
    s3 = storage_service._get_s3()
    if s3 and S3_BUCKET_PRIVATE:
        s3.put_object(
            Bucket=S3_BUCKET_PRIVATE,
            Key=f"{S3_CLOVA_OTA_PREFIX}/{comp}",
            Body=file_bytes,
            ContentType="application/octet-stream",
        )
        storage_backend = f"s3:{S3_BUCKET_PRIVATE}"
        manifest["storage_backend"] = storage_backend
        s3.put_object(
            Bucket=S3_BUCKET_PRIVATE,
            Key=f"{S3_CLOVA_OTA_PREFIX}/manifest.json",
            Body=json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
            ContentType="application/json",
        )
    else:
        manifest["storage_backend"] = "local"

    # 2. Mirror atomically to local VPS cache for fast device downloads & Allowlist URL
    ota_dir = get_clova_ota_dir()
    _atomic_write_bytes(ota_dir / CLOVA_OTA_ALLOWED_COMPONENTS[comp], file_bytes)
    _atomic_write_json(ota_dir / "manifest.json", manifest)

    logger.info(
        "[%s] Saved Clova OTA release v%s (%s, %d bytes, sha256=%s, backend=%s)",
        request_id,
        ver,
        comp,
        size_bytes,
        sha256_hex[:12],
        storage_backend,
    )
    return manifest


def sync_clova_ota_from_s3_if_missing(request_id: str = "") -> bool:
    """Restore local Clova OTA cache from S3_BUCKET_PRIVATE if missing (e.g. after VPS rebuild)."""
    ota_dir = get_clova_ota_dir()
    manifest_path = ota_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            comp = str(m.get("component") or "clova-agent").strip()
            if comp in CLOVA_OTA_ALLOWED_COMPONENTS and (ota_dir / comp).is_file():
                return True
        except Exception:
            pass

    s3 = storage_service._get_s3()
    if not s3 or not S3_BUCKET_PRIVATE:
        return False

    try:
        m_obj = s3.get_object(Bucket=S3_BUCKET_PRIVATE, Key=f"{S3_CLOVA_OTA_PREFIX}/manifest.json")
        m_raw = m_obj["Body"].read()
        manifest = json.loads(m_raw.decode("utf-8"))
        comp = str(manifest.get("component") or "clova-agent").strip()
        if comp not in CLOVA_OTA_ALLOWED_COMPONENTS:
            return False
        b_obj = s3.get_object(Bucket=S3_BUCKET_PRIVATE, Key=f"{S3_CLOVA_OTA_PREFIX}/{comp}")
        b_raw = b_obj["Body"].read()
        if len(b_raw) <= 4 or b_raw[:4] != b"\x7fELF":
            return False
        expected_sha = str(manifest.get("sha256") or "").strip().lower()
        actual_sha = hashlib.sha256(b_raw).hexdigest()
        if expected_sha and expected_sha != actual_sha:
            logger.error("[%s] S3 Clova OTA SHA-256 mismatch during sync", request_id)
            return False
        _atomic_write_bytes(ota_dir / CLOVA_OTA_ALLOWED_COMPONENTS[comp], b_raw)
        _atomic_write_bytes(manifest_path, m_raw)
        logger.info("[%s] Synced Clova OTA v%s (%s) from S3 to local cache", request_id, manifest.get("version"), comp)
        return True
    except Exception as exc:
        logger.debug("[%s] No Clova OTA sync from S3: %s", request_id, exc)
        return False


# ---------------------------------------------------------------------------
# 2. CLOVA RELEASE ZIP BUNDLE (Web Flasher Step 3 -> S3_BUCKET_PRIVATE/clova_release/)
# ---------------------------------------------------------------------------

def save_clova_release_bundle(
    *,
    version: str,
    notes: str,
    filename: str,
    file_bytes: bytes,
    admin_user: Dict[str, Any],
    request_id: str,
) -> Dict[str, Any]:
    ver = _clean_version(version)
    if not file_bytes or len(file_bytes) < 100:
        raise ValueError("File paket ZIP Clova kosong atau rusak.")
    if len(file_bytes) > MAX_CLOVA_RELEASE_ZIP_BYTES:
        raise ValueError("Ukuran paket ZIP Clova melebihi batas maksimal 300 MB.")
    if file_bytes[:4] != b"PK\x03\x04":
        raise ValueError("File paket Clova harus berformat arsip .ZIP yang valid.")

    sha256_hex = hashlib.sha256(file_bytes).hexdigest()
    size_bytes = len(file_bytes)
    download_name = f"Clova-Xiaozhi-Simple-Release-v{ver}.zip"
    storage_backend = "local"

    manifest: Dict[str, Any] = {
        "preset_scope": CLOVA_PRESET_SCOPE,
        "version": ver,
        "filename": download_name,
        "original_filename": os.path.basename(filename or download_name),
        "sha256": sha256_hex,
        "size_bytes": size_bytes,
        "notes": (notes or "").strip()[:1000],
        "updated_at": _utc_now_iso(),
        "uploaded_by": str((admin_user or {}).get("username") or "admin"),
        "request_id": request_id,
    }

    s3 = storage_service._get_s3()
    if s3 and S3_BUCKET_PRIVATE:
        if size_bytes >= 16 * 1024 * 1024 and hasattr(s3, "upload_fileobj"):
            import io
            from boto3.s3.transfer import TransferConfig

            s3.upload_fileobj(
                io.BytesIO(file_bytes),
                S3_BUCKET_PRIVATE,
                S3_CLOVA_RELEASE_ZIP_KEY,
                ExtraArgs={"ContentType": "application/zip"},
                Config=TransferConfig(
                    multipart_threshold=16 * 1024 * 1024,
                    multipart_chunksize=16 * 1024 * 1024,
                    max_concurrency=4,
                ),
            )
        else:
            s3.put_object(
                Bucket=S3_BUCKET_PRIVATE,
                Key=S3_CLOVA_RELEASE_ZIP_KEY,
                Body=file_bytes,
                ContentType="application/zip",
            )
        storage_backend = f"s3:{S3_BUCKET_PRIVATE}"
        manifest["storage_backend"] = storage_backend
        manifest["s3_bucket"] = S3_BUCKET_PRIVATE
        manifest["s3_key"] = S3_CLOVA_RELEASE_ZIP_KEY
        s3.put_object(
            Bucket=S3_BUCKET_PRIVATE,
            Key=S3_CLOVA_RELEASE_MANIFEST_KEY,
            Body=json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8"),
            ContentType="application/json",
        )
        # Also save tiny manifest locally so /info is instant
        _atomic_write_json(get_clova_release_dir() / "manifest.json", manifest)
    else:
        manifest["storage_backend"] = "local"
        rel_dir = get_clova_release_dir()
        _atomic_write_bytes(rel_dir / "Clova-Xiaozhi-Simple-Release.zip", file_bytes)
        _atomic_write_json(rel_dir / "manifest.json", manifest)

    logger.info(
        "[%s] Saved Clova Release ZIP v%s (%d bytes, sha256=%s, backend=%s)",
        request_id,
        ver,
        size_bytes,
        sha256_hex[:12],
        storage_backend,
    )
    return manifest


def _load_clova_release_manifest() -> Optional[Dict[str, Any]]:
    rel_dir = get_clova_release_dir()
    local_manifest = rel_dir / "manifest.json"
    if local_manifest.is_file():
        try:
            data = json.loads(local_manifest.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("preset_scope") == CLOVA_PRESET_SCOPE:
                return data
        except Exception:
            pass

    s3 = storage_service._get_s3()
    if s3 and S3_BUCKET_PRIVATE:
        try:
            obj = s3.get_object(Bucket=S3_BUCKET_PRIVATE, Key=S3_CLOVA_RELEASE_MANIFEST_KEY)
            raw = obj["Body"].read()
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and data.get("preset_scope") == CLOVA_PRESET_SCOPE:
                _atomic_write_bytes(local_manifest, raw)
                return data
        except Exception:
            return None
    return None


def get_clova_release_bundle_info() -> Dict[str, Any]:
    manifest = _load_clova_release_manifest()
    if not manifest:
        return {
            "available": False,
            "preset_scope": CLOVA_PRESET_SCOPE,
            "reason": "Paket unduhan Clova ON+ belum diunggah oleh Admin.",
        }

    backend = str(manifest.get("storage_backend") or "local")
    if backend == "local":
        zip_path = get_clova_release_dir() / "Clova-Xiaozhi-Simple-Release.zip"
        if not zip_path.is_file():
            return {
                "available": False,
                "preset_scope": CLOVA_PRESET_SCOPE,
                "reason": "File paket ZIP Clova lokal belum tersedia.",
            }

    size_bytes = int(manifest.get("size_bytes") or 0)
    return {
        "available": True,
        "preset_scope": CLOVA_PRESET_SCOPE,
        "version": str(manifest.get("version") or "1.7.8"),
        "filename": str(manifest.get("filename") or "Clova-Xiaozhi-Simple-Release.zip"),
        "size_bytes": size_bytes,
        "size_mb": f"{size_bytes / (1024 * 1024):.1f}",
        "sha256": str(manifest.get("sha256") or ""),
        "notes": str(manifest.get("notes") or ""),
        "updated_at": str(manifest.get("updated_at") or ""),
        "storage_backend": "s3" if backend.startswith("s3:") else "local",
        "installer_windows": "KLIK-INI-Installer-Clova-Windows.exe",
    }


def get_clova_release_download_target(expires_in: int = 300) -> Tuple[str, Any, Dict[str, Any]]:
    """
    Returns ("presigned", url, manifest) when stored in S3_BUCKET_PRIVATE,
    or ("local", Path, manifest) when stored locally.
    Raises FileNotFoundError if bundle is unavailable.
    """
    manifest = _load_clova_release_manifest()
    if not manifest:
        raise FileNotFoundError("Paket unduhan Clova ON+ belum tersedia.")

    download_name = str(manifest.get("filename") or "Clova-Xiaozhi-Simple-Release.zip")
    backend = str(manifest.get("storage_backend") or "local")

    if backend.startswith("s3:"):
        s3 = storage_service._get_s3()
        if not s3 or not S3_BUCKET_PRIVATE:
            raise FileNotFoundError("Koneksi S3 Private Storage tidak aktif.")
        url = s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": S3_BUCKET_PRIVATE,
                "Key": S3_CLOVA_RELEASE_ZIP_KEY,
                "ResponseContentDisposition": f'attachment; filename="{download_name}"',
                "ResponseContentType": "application/zip",
            },
            ExpiresIn=max(60, min(600, int(expires_in))),
        )
        return "presigned", url, manifest

    zip_path = get_clova_release_dir() / "Clova-Xiaozhi-Simple-Release.zip"
    if not zip_path.is_file():
        raise FileNotFoundError("File paket ZIP Clova tidak ditemukan di server.")
    return "local", zip_path, manifest
