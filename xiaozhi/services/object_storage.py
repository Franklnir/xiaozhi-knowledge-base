"""Shared S3-compatible object storage service with local filesystem fallback.

Used by core platform components:
- `/health/storage` connectivity check
- Clova ON+ OTA binaries and USB release bundles (`clova_release_service.py`)
- Encrypted ESP32 Web Flasher firmware presets (`preset_approval_service.py`)
"""

from pathlib import Path
from typing import Tuple

from xiaozhi.config import (
    S3_ACCESS_KEY,
    S3_BUCKET_PRIVATE,
    S3_ENDPOINT,
    S3_REGION,
    S3_SECRET_KEY,
    S3_USE_SSL,
)

BASE_DIR = Path(__file__).resolve().parents[2]

# Keep existing on-disk directory so already-uploaded encrypted firmware presets remain accessible.
LOCAL_STORAGE_DIR = BASE_DIR / "data" / "marketplace_storage"


class StorageService:
    """S3-compatible Object Storage client with zero-dependency local filesystem fallback."""

    def __init__(self):
        self.has_s3 = bool(S3_ENDPOINT and S3_ACCESS_KEY and S3_SECRET_KEY)
        self._s3_client = None
        (LOCAL_STORAGE_DIR / "private" / "presets").mkdir(parents=True, exist_ok=True)

    def _get_s3(self):
        if not self.has_s3:
            return None
        if self._s3_client is None:
            try:
                import boto3
                from botocore.client import Config

                self._s3_client = boto3.client(
                    "s3",
                    endpoint_url=S3_ENDPOINT,
                    region_name=S3_REGION,
                    aws_access_key_id=S3_ACCESS_KEY,
                    aws_secret_access_key=S3_SECRET_KEY,
                    use_ssl=S3_USE_SSL,
                    config=Config(signature_version="s3", s3={"addressing_style": "path"}),
                )
            except Exception:
                self._s3_client = None
        return self._s3_client

    def upload_encrypted_preset(self, preset_id: str, version_code: str, enc_bytes: bytes) -> Tuple[str, str]:
        """Upload an AES-GCM encrypted preset firmware to S3 bucket or local private fallback."""
        clean_preset_id = str(preset_id).strip().lower()
        storage_key = f"firmware_presets/{clean_preset_id}/{version_code}.bin.enc"
        bucket_name = S3_BUCKET_PRIVATE if self.has_s3 else "local-private"

        s3 = self._get_s3()
        if s3:
            s3.put_object(
                Bucket=bucket_name,
                Key=storage_key,
                Body=enc_bytes,
                ContentType="application/octet-stream",
            )
        else:
            local_target = LOCAL_STORAGE_DIR / "private" / "presets" / clean_preset_id / f"{version_code}.bin.enc"
            local_target.parent.mkdir(parents=True, exist_ok=True)
            local_target.write_bytes(enc_bytes)

        return bucket_name, storage_key

    def delete_encrypted_preset(self, bucket_name: str, storage_key: str) -> None:
        """Delete one encrypted preset release from private storage."""
        key = str(storage_key or "").strip().replace("\\", "/")
        parts = key.split("/")
        if len(parts) != 3 or parts[0] != "firmware_presets" or any(part in ("", ".", "..") for part in parts):
            raise ValueError("Lokasi file preset tidak valid untuk dihapus.")

        s3 = self._get_s3()
        if self.has_s3 and bucket_name != "local-private":
            if not s3:
                raise RuntimeError("Koneksi Object Storage tidak tersedia; versi tidak dihapus.")
            s3.delete_object(Bucket=bucket_name, Key=key)
            return

        local_target = LOCAL_STORAGE_DIR / "private" / "presets" / parts[1] / parts[2]
        if local_target.exists() and local_target.is_file():
            local_target.unlink()

    def get_encrypted_preset_bytes(self, bucket_name: str, storage_key: str) -> bytes:
        """Fetch encrypted preset bytes from S3 or local storage fallback."""
        s3 = self._get_s3()
        if s3 and bucket_name != "local-private":
            resp = s3.get_object(Bucket=bucket_name, Key=storage_key)
            return resp["Body"].read()

        filename = Path(storage_key).name
        parts = storage_key.split("/")
        preset_id = parts[1] if len(parts) >= 3 else ""

        candidates = [
            LOCAL_STORAGE_DIR / "private" / "presets" / preset_id / filename,
            LOCAL_STORAGE_DIR / "private" / "presets" / filename,
            BASE_DIR / storage_key,
            BASE_DIR / "protected_assets" / "firmware" / filename,
        ]
        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return candidate.read_bytes()

        raise FileNotFoundError(f"File preset terenkripsi '{storage_key}' tidak ditemukan di S3 maupun penyimpanan lokal.")


storage_service = StorageService()
