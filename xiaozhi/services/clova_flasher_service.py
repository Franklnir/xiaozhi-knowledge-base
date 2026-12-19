"""Security, request-ID tracing, audit logging, and one-time ticket helpers for Clova ON+ & Web Flasher."""

import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import struct
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Request

from xiaozhi.config import APP_SECRET_KEY, FIRMWARE_PRESET_SECRET
from xiaozhi.core.request_id import new_request_id

logger = logging.getLogger("xiaozhi.clova_flasher")

FLASH_MODE_ESP32_WEBSERIAL = "esp32_webserial"
FLASH_MODE_CLOVA_WEBUSB = "clova_webusb"
VALID_FLASH_MODES = {FLASH_MODE_ESP32_WEBSERIAL, FLASH_MODE_CLOVA_WEBUSB}

# Strict allowlist: ONLY Clova ON+ is free/public. All ESP32 & other presets remain licensed.
FREE_PRESET_IDS = frozenset({"clova_on_plus"})


def is_free_preset(preset_or_id: Any) -> bool:
    """Return True strictly for explicitly free public presets (clova_on_plus only)."""
    if isinstance(preset_or_id, dict):
        pid = str(preset_or_id.get("id") or "").strip().lower()
        if pid not in FREE_PRESET_IDS:
            return False
        return preset_or_id.get("is_free", True) is not False
    pid = str(preset_or_id or "").strip().lower()
    return pid in FREE_PRESET_IDS

MAX_CLOVA_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MiB (matches Nginx client_max_body_size)
DEFAULT_TICKET_TTL_SECONDS = 90

_SAFE_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9_-]{2,64}$")
_SAFE_VER_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,32}$")

_TICKET_LOCK = Lock()
_ACTIVE_TICKETS: Dict[str, Dict[str, Any]] = {}
_AUDIT_LOCK = Lock()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _get_audit_log_path() -> Path:
    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "flasher_audit.jsonl"


def infer_flash_mode(
    preset_id: str = "",
    chip: str = "",
    flash_mode: Optional[str] = None,
) -> str:
    """Resolve canonical flash_mode for a firmware preset."""
    raw = str(flash_mode or "").strip().lower()
    if raw in VALID_FLASH_MODES:
        return raw
    combined = f"{preset_id} {chip}".lower()
    if any(token in combined for token in ("clova", "amlogic", "a113", "meson", "webusb")):
        return FLASH_MODE_CLOVA_WEBUSB
    return FLASH_MODE_ESP32_WEBSERIAL


def is_clova_preset(preset: Optional[Dict[str, Any]]) -> bool:
    """Return True if the preset targets Clova ON+ / Amlogic WebUSB."""
    if not preset:
        return False
    mode = infer_flash_mode(
        preset_id=str(preset.get("id") or ""),
        chip=str(preset.get("chip") or ""),
        flash_mode=preset.get("flash_mode"),
    )
    return mode == FLASH_MODE_CLOVA_WEBUSB


def resolve_request_id(request: Optional[Request] = None, prefix: str = "req_flv") -> str:
    """Return a validated request ID from middleware state/headers or generate a fresh one."""
    if request is not None:
        state_id = getattr(getattr(request, "state", None), "request_id", None)
        if isinstance(state_id, str) and _SAFE_REQ_ID_RE.fullmatch(state_id.strip()):
            return state_id.strip()
        hdr_id = request.headers.get("X-Request-ID") or request.headers.get("X-Request-Id") or ""
        if _SAFE_REQ_ID_RE.fullmatch(hdr_id.strip()):
            return hdr_id.strip()
    clean_prefix = re.sub(r"[^a-zA-Z0-9_-]", "", prefix)[:12] or "req_flv"
    return f"{clean_prefix}_{secrets.token_hex(8)}"


def _get_ticket_secret() -> bytes:
    raw = os.getenv("FIRMWARE_PRESET_SECRET") or FIRMWARE_PRESET_SECRET or ""
    first = raw.split(",")[0].strip() if raw else ""
    secret = first or str(APP_SECRET_KEY or "").strip()
    if not secret:
        raise RuntimeError("FIRMWARE_PRESET_SECRET atau APP_SECRET_KEY wajib diset untuk tiket unduhan.")
    return hashlib.sha256(f"clova-ticket-v1:{secret}".encode("utf-8")).digest()


def _sign_ticket_payload(payload: str) -> str:
    return hmac.new(_get_ticket_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _prune_expired_tickets(now: float) -> None:
    expired = [tid for tid, rec in _ACTIVE_TICKETS.items() if float(rec.get("exp", 0)) <= now]
    for tid in expired:
        _ACTIVE_TICKETS.pop(tid, None)


def issue_download_ticket(
    user: Dict[str, Any],
    preset_id: str,
    version: Optional[str],
    request_id: str,
    ttl_seconds: int = DEFAULT_TICKET_TTL_SECONDS,
) -> Dict[str, Any]:
    """Issue a short-lived, single-use, user-bound HMAC-SHA256 download ticket."""
    clean_pid = str(preset_id or "").strip().lower()
    if not _SAFE_SLUG_RE.fullmatch(clean_pid):
        raise ValueError("ID preset tidak valid.")

    clean_ver = str(version or "").strip()
    if clean_ver and not _SAFE_VER_RE.fullmatch(clean_ver):
        raise ValueError("Parameter versi firmware tidak valid.")

    user_id = str(user.get("id") or "")
    username = str(user.get("username") or "").strip().lower()
    if not user_id and not username:
        raise ValueError("Identitas akun tidak valid.")

    now = time.time()
    ttl = max(15, min(int(ttl_seconds), 300))
    exp = int(now + ttl)
    ticket_id = f"tkt_{secrets.token_urlsafe(18)}"
    payload = f"{ticket_id}|{user_id}|{username}|{clean_pid}|{clean_ver}|{exp}"
    sig = _sign_ticket_payload(payload)

    with _TICKET_LOCK:
        _prune_expired_tickets(now)
        _ACTIVE_TICKETS[ticket_id] = {
            "ticket_id": ticket_id,
            "user_id": user_id,
            "username": username,
            "preset_id": clean_pid,
            "version": clean_ver,
            "exp": exp,
            "sig": sig,
            "issued_request_id": request_id,
            "issued_at": datetime.now(timezone.utc).isoformat(),
        }

    return {
        "ticket_id": ticket_id,
        "sig": sig,
        "expires_in": ttl,
        "expires_at": exp,
        "download_url": f"/api/v1/flasher/download/{ticket_id}?sig={sig}",
        "request_id": request_id,
    }


def consume_download_ticket(
    ticket_id: str,
    sig: str,
    user: Optional[Dict[str, Any]],
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validate and atomically consume a single-use download ticket.
    Returns (ok, error_code_or_empty, ticket_record_or_none).
    """
    clean_tid = str(ticket_id or "").strip()
    clean_sig = str(sig or "").strip()
    if not clean_tid or not clean_sig:
        return False, "TICKET_INVALID_OR_EXPIRED", None

    now = time.time()
    with _TICKET_LOCK:
        _prune_expired_tickets(now)
        rec = _ACTIVE_TICKETS.get(clean_tid)
        if not rec:
            return False, "TICKET_INVALID_OR_EXPIRED", None

        is_free_guest_ticket = (
            rec.get("user_id") == "guest"
            and rec.get("username") == "guest"
            and is_free_preset(rec.get("preset_id"))
        )

        if not is_free_guest_ticket:
            if not user:
                return False, "AUTH_REQUIRED", None

            # Verify ownership before consuming so another user cannot invalidate a valid ticket
            req_uid = str(user.get("id") or "")
            req_uname = str(user.get("username") or "").strip().lower()
            if rec["user_id"] != req_uid or rec["username"] != req_uname:
                return False, "TICKET_OWNER_MISMATCH", None

        payload = (
            f"{rec['ticket_id']}|{rec['user_id']}|{rec['username']}|"
            f"{rec['preset_id']}|{rec['version']}|{rec['exp']}"
        )
        expected_sig = _sign_ticket_payload(payload)
        if not hmac.compare_digest(expected_sig, clean_sig):
            return False, "TICKET_SIGNATURE_INVALID", None

        if float(rec["exp"]) <= now:
            _ACTIVE_TICKETS.pop(clean_tid, None)
            return False, "TICKET_INVALID_OR_EXPIRED", None

        # Atomic single-use pop
        consumed = _ACTIVE_TICKETS.pop(clean_tid, None)
        return True, "", consumed


def validate_clova_upload(file_bytes: bytes, filename: str) -> Dict[str, Any]:
    """
    Validate uploaded Clova ON+ firmware binary or package before encryption.
    Accepts:
      - AArch64 Linux ELF binary (e.g. clova-xiaozhi-rs for Web OTA)
      - Safe ZIP archive (no Zip-Slip path traversal)
      - GZIP archive (.tar.gz / .cpio.gz / .gz)
    Raises ValueError on invalid or unsafe files.
    """
    if not file_bytes:
        raise ValueError("File firmware Clova tidak boleh kosong.")
    if len(file_bytes) > MAX_CLOVA_UPLOAD_BYTES:
        raise ValueError("Ukuran file melebihi batas maksimum 100 MB.")

    safe_name = Path(filename or "clova-firmware.bin").name
    if len(file_bytes) < 20:
        raise ValueError("Ukuran file terlalu kecil untuk firmware Clova yang valid.")

    # 1. AArch64 ELF binary (clova-xiaozhi-rs)
    if file_bytes[:4] == b"\x7fELF":
        ei_class = file_bytes[4]  # 2 = 64-bit
        ei_data = file_bytes[5]   # 1 = little-endian
        if ei_class != 2 or ei_data != 1:
            raise ValueError("Binary ELF harus 64-bit Little-Endian (AArch64) untuk Clova ON+.")
        e_machine = struct.unpack("<H", file_bytes[18:20])[0]
        if e_machine != 0xB7:  # EM_AARCH64 = 183 (0xB7)
            raise ValueError(f"Arsitektur ELF bukan AArch64 (terdeteksi e_machine=0x{e_machine:x}).")
        return {"artifact_kind": "aarch64_elf", "filename": safe_name, "size_bytes": len(file_bytes)}

    # 2. ZIP archive (Installer bundle or packaged WebUSB bundle) with Anti Zip-Slip check
    if file_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes), "r") as zf:
                infos = zf.infolist()
                if not infos:
                    raise ValueError("Arsip ZIP kosong.")
                if len(infos) > 500:
                    raise ValueError("Arsip ZIP berisi terlalu banyak file (>500).")
                total_uncompressed = 0
                for info in infos:
                    member = info.filename.replace("\\", "/")
                    if member.startswith("/") or member.startswith("../") or "/../" in member or member == "..":
                        raise ValueError(f"Arsip ZIP ditolak (deteksi path traversal: '{member}').")
                    if ":" in member.split("/")[0]:
                        raise ValueError(f"Arsip ZIP ditolak (path absolut Windows: '{member}').")
                    total_uncompressed += int(info.file_size or 0)
                    if total_uncompressed > 400 * 1024 * 1024:
                        raise ValueError("Ukuran hasil ekstraksi ZIP melebihi batas keamanan 400 MB.")
        except zipfile.BadZipFile as exc:
            raise ValueError("File ZIP rusak atau tidak valid.") from exc
        return {"artifact_kind": "zip_package", "filename": safe_name, "size_bytes": len(file_bytes)}

    # 3. GZIP stream (.tar.gz / .cpio.gz)
    if file_bytes[:2] == b"\x1f\x8b":
        return {"artifact_kind": "gzip_archive", "filename": safe_name, "size_bytes": len(file_bytes)}

    raise ValueError(
        "Format file Clova ON+ tidak didukung. Unggah binary ELF AArch64 (clova-xiaozhi-rs), paket .zip aman, atau arsip .tar.gz."
    )


def record_flasher_audit(
    request_id: str,
    action: str,
    status_code: int,
    *,
    preset_id: str = "",
    version: str = "",
    user: Optional[Dict[str, Any]] = None,
    ip: str = "",
    error_code: str = "",
    detail: str = "",
    bytes_sent: int = 0,
) -> None:
    """Append a structured audit log entry keyed by request_id for error tracing."""
    entry = {
        "request_id": str(request_id or new_request_id()),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "action": str(action or "unknown"),
        "status_code": int(status_code),
        "error_code": str(error_code or ""),
        "preset_id": str(preset_id or ""),
        "version": str(version or ""),
        "user_id": (user or {}).get("id"),
        "username": str((user or {}).get("username") or "anonymous"),
        "ip": str(ip or ""),
        "bytes_sent": int(bytes_sent or 0),
        "detail": str(detail or "")[:300],
    }
    try:
        log_path = _get_audit_log_path()
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _AUDIT_LOCK:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception as exc:
        logger.warning("[%s] Gagal menulis flasher audit log: %s", entry["request_id"], exc)


def lookup_flasher_audit(request_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    """Find audit entries matching a specific request_id (most recent first)."""
    clean_req = str(request_id or "").strip()
    if not clean_req or not _SAFE_REQ_ID_RE.fullmatch(clean_req):
        return []
    log_path = _get_audit_log_path()
    if not log_path.exists():
        return []
    matches: List[Dict[str, Any]] = []
    try:
        with _AUDIT_LOCK:
            lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        for raw_line in reversed(lines):
            if clean_req not in raw_line:
                continue
            try:
                rec = json.loads(raw_line)
            except Exception:
                continue
            if str(rec.get("request_id", "")) == clean_req:
                matches.append(rec)
                if len(matches) >= limit:
                    break
    except Exception as exc:
        logger.warning("Gagal membaca flasher audit log: %s", exc)
    return matches
