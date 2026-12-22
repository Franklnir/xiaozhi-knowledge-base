"""Isolated Remote Config service for Clova ON+ Direct YouTube InnerTube profiles.

Allows updating YouTube InnerTube client profiles (e.g. VISIONOS, ANDROID, IOS)
from the Admin UI without recompiling or releasing a new Clova OTA firmware binary.
Strictly isolated to Clova Direct playback ? never touches ESP32 audio or firmware_presets.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("xiaozhi.clova_yt_profiles")

CLOVA_CONFIG_DIR = Path(
    os.getenv(
        "CLOVA_CONFIG_DIR",
        str(Path(__file__).resolve().parent.parent.parent / "data" / "clova_config"),
    )
)
CLOVA_YT_PROFILES_FILE = "yt_profiles.json"
S3_CLOVA_YT_PROFILES_KEY = "clova_config/yt_profiles.json"
MAX_PROFILES_BYTES = 16 * 1024
MAX_PROFILES_COUNT = 10

DEFAULT_YT_PROFILES: list[dict[str, Any]] = [
    {
        "name": "VISIONOS",
        "client_id": "101",
        "version": "1.02",
        "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
        "client_obj": {
            "clientName": "VISIONOS",
            "clientVersion": "1.02",
            "deviceMake": "Apple",
            "deviceModel": "RealityDevice17,1",
            "userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
            "osName": "visionOS",
            "osVersion": "26.5.23O471",
            "hl": "en",
        },
    },
    {
        "name": "ANDROID",
        "client_id": "3",
        "version": "20.10.38",
        "user_agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 11) gzip",
        "client_obj": {
            "clientName": "ANDROID",
            "clientVersion": "20.10.38",
            "androidSdkVersion": 30,
            "osName": "Android",
            "osVersion": "11",
            "hl": "en",
            "gl": "US",
        },
    },
    {
        "name": "IOS",
        "client_id": "5",
        "version": "20.10.4",
        "user_agent": "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)",
        "client_obj": {
            "clientName": "IOS",
            "clientVersion": "20.10.4",
            "deviceMake": "Apple",
            "deviceModel": "iPhone16,2",
            "osName": "iPhone",
            "osVersion": "18.3.2.22D82",
            "hl": "en",
            "gl": "US",
        },
    },
]

_cache_lock = threading.Lock()
_mem_cache: dict[str, Any] | None = None


def _compute_etag(profiles: list[dict[str, Any]], updated_at: str) -> str:
    canonical = json.dumps({"updated_at": updated_at, "profiles": profiles}, sort_keys=True, separators=(",", ":"))
    return '"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24] + '"'


def validate_yt_profiles_payload(raw_data: Any) -> list[dict[str, Any]]:
    """Validate and normalize a list of YouTube InnerTube client profiles."""
    if isinstance(raw_data, str):
        if len(raw_data.encode("utf-8")) > MAX_PROFILES_BYTES:
            raise ValueError(f"Ukuran JSON profil terlalu besar (maks {MAX_PROFILES_BYTES // 1024} KB).")
        try:
            raw_data = json.loads(raw_data)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Format JSON tidak valid: {exc.msg} (baris {exc.lineno}).") from exc

    if isinstance(raw_data, dict):
        profiles = raw_data.get("profiles")
    elif isinstance(raw_data, list):
        profiles = raw_data
    else:
        raise ValueError("Payload harus berupa objek JSON dengan key 'profiles' atau array profil.")

    if not isinstance(profiles, list) or len(profiles) == 0:
        raise ValueError("Daftar 'profiles' harus berupa array tidak kosong.")
    if len(profiles) > MAX_PROFILES_COUNT:
        raise ValueError(f"Maksimal {MAX_PROFILES_COUNT} profil InnerTube diperbolehkan.")

    cleaned: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(profiles, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Profil ke-{idx} harus berupa objek JSON.")
        name = str(item.get("name") or "").strip()
        client_id = str(item.get("client_id") or "").strip()
        version = str(item.get("version") or "").strip()
        user_agent = str(item.get("user_agent") or "").strip()
        client_obj = item.get("client_obj")

        if not name or len(name) > 64:
            raise ValueError(f"Profil ke-{idx}: 'name' wajib diisi (1-64 karakter).")
        if name.upper() in seen_names:
            raise ValueError(f"Profil ke-{idx}: nama duplikat '{name}'.")
        seen_names.add(name.upper())

        if not client_id or len(client_id) > 16:
            raise ValueError(f"Profil '{name}': 'client_id' wajib diisi.")
        if not version or len(version) > 48:
            raise ValueError(f"Profil '{name}': 'version' wajib diisi.")
        if not user_agent or len(user_agent) > 512:
            raise ValueError(f"Profil '{name}': 'user_agent' wajib diisi.")
        if not isinstance(client_obj, dict):
            raise ValueError(f"Profil '{name}': 'client_obj' wajib berupa objek JSON.")
        if not str(client_obj.get("clientName") or "").strip() or not str(client_obj.get("clientVersion") or "").strip():
            raise ValueError(f"Profil '{name}': 'client_obj' wajib berisi 'clientName' dan 'clientVersion'.")

        cleaned.append(
            {
                "name": name,
                "client_id": client_id,
                "version": version,
                "user_agent": user_agent,
                "client_obj": client_obj,
            }
        )

    encoded = json.dumps(cleaned, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_PROFILES_BYTES:
        raise ValueError(f"Ukuran total profil melebihi batas {MAX_PROFILES_BYTES // 1024} KB.")
    return cleaned


def _get_s3_client():
    """Return (boto3_client, bucket_private) if S3 credentials are configured, else (None, '')."""
    ak = os.getenv("S3_ACCESS_KEY", "").strip()
    sk = os.getenv("S3_SECRET_KEY", "").strip()
    if not (ak and sk):
        return None, ""
    try:
        import boto3
        from botocore.config import Config

        endpoint = os.getenv("S3_ENDPOINT", "https://s3.nevaobjects.id").strip()
        region = os.getenv("S3_REGION", "us-east-1").strip()
        bucket = os.getenv("S3_BUCKET_PRIVATE", "xiaozhi-private").strip()
        client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=ak,
            aws_secret_access_key=sk,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
        return client, bucket
    except Exception as exc:
        logger.debug("S3 client unavailable for clova_yt_profiles: %s", exc)
        return None, ""


def _local_config_path() -> Path:
    return CLOVA_CONFIG_DIR / CLOVA_YT_PROFILES_FILE


def invalidate_yt_profiles_cache() -> None:
    global _mem_cache
    with _cache_lock:
        _mem_cache = None


def get_clova_yt_profiles() -> dict[str, Any]:
    """Return cached Remote Config dict: {schema, updated_at, etag, storage_backend, profiles}."""
    global _mem_cache
    with _cache_lock:
        if _mem_cache is not None:
            return dict(_mem_cache)

    cfg_path = _local_config_path()
    loaded: dict[str, Any] | None = None

    # 1. Try local file first (fast, zero network)
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            profiles = validate_yt_profiles_payload(raw)
            updated_at = str(raw.get("updated_at") or datetime.now(timezone.utc).isoformat())
            backend = str(raw.get("storage_backend") or "local")
            loaded = {
                "schema": 1,
                "updated_at": updated_at,
                "updated_by": str(raw.get("updated_by") or ""),
                "etag": _compute_etag(profiles, updated_at),
                "storage_backend": backend,
                "profiles": profiles,
            }
        except Exception as exc:
            logger.warning("Local clova yt_profiles.json invalid, checking fallback: %s", exc)

    # 2. If missing locally, try S3 private bucket
    if loaded is None:
        s3, bucket = _get_s3_client()
        if s3 and bucket:
            try:
                obj = s3.get_object(Bucket=bucket, Key=S3_CLOVA_YT_PROFILES_KEY)
                raw = json.loads(obj["Body"].read().decode("utf-8"))
                profiles = validate_yt_profiles_payload(raw)
                updated_at = str(raw.get("updated_at") or datetime.now(timezone.utc).isoformat())
                loaded = {
                    "schema": 1,
                    "updated_at": updated_at,
                    "updated_by": str(raw.get("updated_by") or ""),
                    "etag": _compute_etag(profiles, updated_at),
                    "storage_backend": f"s3:{bucket}",
                    "profiles": profiles,
                }
                try:
                    cfg_path.parent.mkdir(parents=True, exist_ok=True)
                    cfg_path.write_text(json.dumps(loaded, indent=2), encoding="utf-8")
                except Exception:
                    pass
            except Exception:
                pass

    # 3. Built-in safe default
    if loaded is None:
        updated_at = "2026-12-20T09:00:00+00:00"
        loaded = {
            "schema": 1,
            "updated_at": updated_at,
            "updated_by": "auto_ytdlp",
            "etag": _compute_etag(DEFAULT_YT_PROFILES, updated_at),
            "storage_backend": "builtin_default",
            "profiles": [dict(p) for p in DEFAULT_YT_PROFILES],
        }

    with _cache_lock:
        _mem_cache = dict(loaded)
    return dict(loaded)


def save_clova_yt_profiles(
    raw_json_or_list: Any,
    *,
    admin_user: dict[str, Any] | None = None,
    request_id: str = "",
) -> dict[str, Any]:
    """Validate and save Clova Direct YouTube profiles to local cache + S3 (if enabled)."""
    profiles = validate_yt_profiles_payload(raw_json_or_list)
    updated_at = datetime.now(timezone.utc).isoformat()
    etag = _compute_etag(profiles, updated_at)

    backend = "local"
    payload_to_store: dict[str, Any] = {
        "schema": 1,
        "updated_at": updated_at,
        "updated_by": str((admin_user or {}).get("username") or "admin"),
        "request_id": request_id,
        "storage_backend": backend,
        "profiles": profiles,
    }

    # Mirror to S3 private bucket if available
    s3, bucket = _get_s3_client()
    if s3 and bucket:
        try:
            payload_to_store["storage_backend"] = f"s3:{bucket}"
            s3.put_object(
                Bucket=bucket,
                Key=S3_CLOVA_YT_PROFILES_KEY,
                Body=json.dumps(payload_to_store, indent=2).encode("utf-8"),
                ContentType="application/json",
            )
            backend = f"s3:{bucket}"
        except Exception as exc:
            logger.warning("[%s] S3 mirror failed for clova_yt_profiles, using local: %s", request_id, exc)
            payload_to_store["storage_backend"] = "local"
            backend = "local"

    # Atomic local write
    cfg_path = _local_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload_to_store, indent=2), encoding="utf-8")
    os.replace(tmp_path, cfg_path)

    result = {
        "schema": 1,
        "updated_at": updated_at,
        "updated_by": payload_to_store["updated_by"],
        "etag": etag,
        "storage_backend": backend,
        "profiles": profiles,
    }
    global _mem_cache
    with _cache_lock:
        _mem_cache = dict(result)
    return dict(result)


_YTDLP_CLIENT_KEY_MAP: dict[str, str] = {
    "VISIONOS": "visionos",
    "ANDROID": "android",
    "IOS": "ios",
}


def sync_clova_yt_profiles_from_ytdlp(*, force: bool = False) -> dict[str, Any]:
    """Safely refresh InnerTube clientVersion/userAgent from installed yt-dlp on startup.

    Preserves manual Admin UI overrides (`updated_by` not in ('', 'auto_ytdlp', 'system'))
    unless `force=True`, and skips all disk/S3 writes when already up to date.
    """
    try:
        from yt_dlp.extractor.youtube._base import INNERTUBE_CLIENTS
    except Exception as exc:
        logger.debug("yt_dlp INNERTUBE_CLIENTS unavailable: %s", exc)
        return {"changed": False, "reason": "ytdlp_unavailable"}

    current = get_clova_yt_profiles()
    updated_by = str(current.get("updated_by") or "").strip().lower()
    if not force and updated_by not in ("", "auto_ytdlp", "system"):
        return {"changed": False, "reason": f"manual_override:{updated_by}"}

    cur_profiles = [dict(p) for p in (current.get("profiles") or DEFAULT_YT_PROFILES)]
    refreshed: list[dict[str, Any]] = []
    changed_names: list[str] = []

    for prof in cur_profiles:
        pname = str(prof.get("name") or "").strip().upper()
        yt_key = _YTDLP_CLIENT_KEY_MAP.get(pname)
        entry = INNERTUBE_CLIENTS.get(yt_key) if yt_key else None
        ctx_client = (entry or {}).get("INNERTUBE_CONTEXT", {}).get("client") if isinstance(entry, dict) else None
        if isinstance(ctx_client, dict):
            new_ver = str(ctx_client.get("clientVersion") or "").strip()
            new_ua = str(ctx_client.get("userAgent") or "").strip()
            if new_ver and new_ua and (new_ver != prof.get("version") or new_ua != prof.get("user_agent")):
                new_prof = dict(prof)
                new_cobj = dict(prof.get("client_obj") or {})
                new_prof["version"] = new_ver
                new_prof["user_agent"] = new_ua
                new_cobj["clientVersion"] = new_ver
                if "userAgent" in new_cobj or pname == "VISIONOS":
                    new_cobj["userAgent"] = new_ua
                if ctx_client.get("osVersion"):
                    new_cobj["osVersion"] = str(ctx_client["osVersion"])
                if ctx_client.get("androidSdkVersion"):
                    new_cobj["androidSdkVersion"] = int(ctx_client["androidSdkVersion"])
                new_prof["client_obj"] = new_cobj
                refreshed.append(new_prof)
                changed_names.append(f"{pname}:{new_ver}")
                continue
        refreshed.append(prof)

    if not changed_names:
        return {"changed": False, "reason": "up_to_date"}

    saved = save_clova_yt_profiles(
        refreshed,
        admin_user={"username": "auto_ytdlp"},
        request_id="startup-ytdlp-sync",
    )
    logger.info("Auto-synced Clova InnerTube profiles from yt-dlp: %s", ", ".join(changed_names))
    return {"changed": True, "updated": changed_names, "etag": saved.get("etag", "")}
