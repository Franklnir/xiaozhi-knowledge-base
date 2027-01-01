"""Web UI, JSON API, and MQTT Token routes for Clova ON+ smart speaker management."""

import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import time
import urllib.error
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from xiaozhi.core.request_id import new_request_id
from xiaozhi.database.clova_tokens import MAX_CLOVA_TOKENS
from xiaozhi.dependencies import get_store, render, require_user
from xiaozhi.mcp.clova_tools import (
    _gateway_claim_clova,
    _gateway_disconnect_clova,
    _gateway_get_clova_logs,
    _gateway_get_clova_status,
    _gateway_get_clova_unclaimed,
    _gateway_send_clova_command,
    _gateway_send_clova_payload,
    _gateway_sync_clova_alarms,
)
from xiaozhi.database.clova_alarms import (
    CLOVA_ALARM_DAYS,
    CLOVA_ALARM_MAX_DURATION_SEC,
    CLOVA_ALARM_MAX_SLOTS,
    ClovaAlarmConflictError,
)
from xiaozhi.services.clova_alarm_service import (
    CLOVA_ALARM_PRESETS,
    get_clova_alarm_mp3,
    get_clova_alarm_preset,
)
from xiaozhi.services.clova_radio_service import (
    get_clova_radio_station,
    list_clova_radio_stations,
)
from xiaozhi.services.mcp_service import mcp_slots_payload

logger = logging.getLogger("xiaozhi.routers.clova")
router = APIRouter(tags=["clova"])


def _req_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", "")
    return str(rid) if rid else new_request_id()


def _default_cloud_url() -> str:
    return (os.getenv("SERVER_BASE_URL") or "https://xiaozhiscig.biz.id").strip().rstrip("/")


def _verify_internal_key(request: Request) -> bool:
    expected = (os.getenv("GATEWAY_INTERNAL_KEY") or os.getenv("APP_SECRET_KEY") or "").strip()
    if not expected:
        return False
    got = (request.headers.get("X-Internal-Key") or request.headers.get("X-Gateway-Internal-Key") or "").strip()
    return bool(got) and hmac.compare_digest(got, expected)


def _clean_mac_hex(mac: str) -> str:
    return re.sub(r"[^a-f0-9]", "", (mac or "").strip().lower())


def _macs_match(clova_mac: str, mcp_mac: str) -> bool:
    c = _clean_mac_hex(clova_mac)
    m = _clean_mac_hex(mcp_mac)
    if not c or not m:
        return False
    if c == m:
        return True
    # Support short board MAC representations (e.g. 6+ hex chars suffix/prefix)
    if len(m) >= 6 and (c.endswith(m) or c.startswith(m)):
        return True
    if len(c) >= 6 and (m.endswith(c) or m.startswith(c)):
        return True
    return False


def _compute_mcp_mac_sync(owner_id: int, clova_devices: list[dict], store=None) -> dict:
    """Compare online Clova MACs strictly against CURRENTLY CONNECTED MCP slots (ignores old history)."""
    st = store or get_store()
    active_slots = []
    try:
        payload = mcp_slots_payload(owner_id, st)
        for sl in (payload.get("slots") or []):
            if bool(sl.get("connected")):
                active_slots.append({
                    "slot": int(sl.get("slot") or 1),
                    "label": str(sl.get("label") or f"Slot {sl.get('slot', 1)}"),
                    "board_mac": str(sl.get("board_mac") or "").strip().upper(),
                })
    except Exception as exc:
        logger.warning("mcp_slots_payload failed for owner=%s: %s", owner_id, exc)

    active_macs = [s["board_mac"] for s in active_slots if s["board_mac"]]
    per_device = {}
    overall_status = "no_clova"
    overall_warning = ""

    for dev in (clova_devices or []):
        mac = str(dev.get("mac") or "").strip().upper()
        if not mac:
            continue
        if not active_slots:
            dev_status = "no_active_mcp"
            dev_msg = "Belum ada MCP XiaoZhi yang aktif terhubung."
        elif not active_macs:
            dev_status = "mcp_mac_unbound"
            dev_msg = "MCP aktif terhubung, tapi MAC perangkat belum diikat."
        elif any(_macs_match(mac, am) for am in active_macs):
            dev_status = "synced"
            dev_msg = "MAC cocok dan sinkron dengan MCP yang sedang terhubung."
        else:
            dev_status = "mismatch"
            dev_msg = "MAC ini berbeda dengan MCP yang sedang terhubung. Coba ganti Endpoint MCP dengan milik Clova ini."
        per_device[mac] = {
            "status": dev_status,
            "message": dev_msg,
            "clova_mac": mac,
            "active_mcp_macs": active_macs,
        }

    if per_device:
        statuses = [v["status"] for v in per_device.values()]
        if "mismatch" in statuses:
            overall_status = "mismatch"
            overall_warning = "MAC ini berbeda dengan MCP yang sedang terhubung. Coba ganti Endpoint MCP dengan milik Clova ini."
        elif "synced" in statuses:
            overall_status = "synced"
        elif "mcp_mac_unbound" in statuses:
            overall_status = "mcp_mac_unbound"
        else:
            overall_status = "no_active_mcp"

    return {
        "status": overall_status,
        "warning": overall_warning,
        "active_mcp_connected": bool(active_slots),
        "active_mcp_slots": active_slots,
        "active_mcp_macs": active_macs,
        "by_mac": per_device,
    }


def _safe_snapshot(owner_id: int, request_id: str, is_admin: bool = False) -> dict:
    devices = []
    unclaimed = []
    playlist_states = {}
    gateway_error = ""
    try:
        res = _gateway_get_clova_status(owner_id, request_id=request_id)
        devices = res.get("devices") or []
        playlist_states = res.get("playlist_states") or {}
    except Exception as exc:
        logger.warning("[%s] clova status fetch failed for owner=%s: %s", request_id, owner_id, exc)
        gateway_error = f"Gateway belum dapat dihubungi (Request ID: {request_id})."
    # Privacy / BOLA hardening: only admins can view global unclaimed devices
    if is_admin:
        try:
            u_res = _gateway_get_clova_unclaimed(request_id=request_id)
            unclaimed = u_res.get("devices") or []
        except Exception as exc:
            logger.warning("[%s] clova unclaimed fetch failed: %s", request_id, exc)
    mcp_sync = _compute_mcp_mac_sync(owner_id, devices)
    return {
        "devices": devices,
        "unclaimed": unclaimed,
        "playlist_states": playlist_states,
        "gateway_error": gateway_error,
        "mcp_mac_sync": mcp_sync,
    }


def _extract_gateway_error(exc: urllib.error.HTTPError, fallback: str) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("error"):
            return str(parsed["error"])
    except Exception:
        pass
    return fallback


@router.get("/clova", response_class=HTMLResponse)
async def clova_page(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    is_admin = str(user.get("role") or "").strip().lower() == "admin"
    snap = _safe_snapshot(user["id"], req_id, is_admin=is_admin)
    tokens = []
    try:
        tokens = get_store().list_clova_mqtt_tokens(user["id"])
    except Exception as exc:
        logger.warning("[%s] list_clova_mqtt_tokens failed for owner=%s: %s", req_id, user["id"], exc)
    alarm_schedules = []
    default_alarm_mac = (snap["devices"][0].get("mac") or "") if snap.get("devices") else ""
    try:
        alarm_schedules = get_store().list_clova_alarm_schedules(user["id"], mac=default_alarm_mac)
    except Exception as exc:
        logger.warning("[%s] list_clova_alarm_schedules failed for owner=%s: %s", req_id, user["id"], exc)
    return render(
        request,
        "clova.html",
        {
            "page": "clova",
            "active_page": "clova",
            "title": "Clova ON+",
            "request_id": req_id,
            "cloud_server_url": _default_cloud_url(),
            "clova_devices": snap["devices"],
            "clova_unclaimed": snap["unclaimed"],
            "clova_playlist_states": snap["playlist_states"],
            "clova_mcp_sync": snap["mcp_mac_sync"],
            "clova_mqtt_tokens": tokens,
            "clova_max_tokens": MAX_CLOVA_TOKENS,
            "clova_alarm_presets": list(CLOVA_ALARM_PRESETS),
            "clova_alarm_schedules": alarm_schedules,
            "clova_radio_stations": list_clova_radio_stations(),
            "gateway_error": snap["gateway_error"],
        },
    )


@router.get("/api/clova/status")
async def api_clova_status(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    is_admin = str(user.get("role") or "").strip().lower() == "admin"
    snap = _safe_snapshot(user["id"], req_id, is_admin=is_admin)
    return JSONResponse({"success": True, "request_id": req_id, **snap})


@router.get("/api/clova/logs")
async def api_clova_logs(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    mac = (request.query_params.get("mac") or "").strip()
    try:
        res = _gateway_get_clova_logs(user["id"], mac=mac, request_id=req_id)
        return JSONResponse({
            "success": True,
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "logs": res.get("logs") or [],
            "device_logs": res.get("device_logs") or [],
            "control_logs": res.get("control_logs") or [],
        })
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse({"success": True, "request_id": req_id, "mac": mac, "logs": [], "device_logs": [], "control_logs": []})
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gagal mengambil log Clova ON+."},
            status_code=502,
        )
    except Exception as exc:
        logger.warning("[%s] clova logs error: %s", req_id, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."},
            status_code=502,
        )


@router.post("/api/clova/claim")
async def api_clova_claim(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    is_admin = str(user.get("role") or "").strip().lower() == "admin"
    if not is_admin:
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "message": "Klaim global hanya untuk admin. Gunakan Link MQTT 1 baris milik akun Anda untuk menyambungkan Clova ON+.",
            },
            status_code=403,
        )
    mac = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            mac = str(body.get("mac") or "").strip()
    except Exception:
        pass
    try:
        res = _gateway_claim_clova(user["id"], confirmed=True, mac=mac, request_id=req_id)
        res["request_id"] = req_id
        return JSONResponse(res)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Tidak ada speaker Clova ON+ baru yang menunggu diklaim."},
                status_code=404,
            )
        if exc.code == 409:
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Lebih dari 1 speaker baru terdeteksi atau perangkat sudah dimiliki akun lain."},
                status_code=409,
            )
        logger.warning("[%s] clova claim HTTP %s: %s", req_id, exc.code, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gagal mengklaim speaker Clova ON+."},
            status_code=502,
        )
    except Exception as exc:
        logger.warning("[%s] clova claim error: %s", req_id, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."},
            status_code=502,
        )


@router.post("/api/clova/command")
async def api_clova_command(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("body must be JSON object")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    action = str(body.get("action") or "").strip().lower()
    if action not in {"reset_wifi", "set_volume", "set_eq", "set_led", "set_mute", "set_bluetooth", "listen", "abort", "play_test", "test_mic", "audio_pause", "audio_resume", "audio_stop", "set_audio_mode", "restart_xiaozhi", "reboot", "req_log", "ota"}:
        return JSONResponse({"success": False, "request_id": req_id, "message": f"Perintah '{action}' tidak diizinkan."}, status_code=400)

    payload = {
        "mac": str(body.get("mac") or "").strip(),
        "action": action,
        "confirmed": bool(body.get("confirmed", False)),
    }
    if action == "set_volume":
        try:
            payload["volume"] = int(body.get("volume"))
        except (TypeError, ValueError):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Volume harus berupa angka 0-100."}, status_code=400)
    elif action == "set_eq":
        eq = body.get("eq")
        if not isinstance(eq, list) or len(eq) != 5:
            return JSONResponse({"success": False, "request_id": req_id, "message": "EQ harus berisi 5 band (-12 sampai 12)."}, status_code=400)
        try:
            vals = [int(v) for v in eq]
        except (TypeError, ValueError):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Nilai band EQ harus angka bulat."}, status_code=400)
        if any(v < -15 or v > 15 for v in vals):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Rentang band EQ harus antara -15 dB s/d +15 dB."}, status_code=400)
        payload["eq"] = vals
        if "eq_enabled" in body:
            payload["eq_enabled"] = bool(body.get("eq_enabled"))
        eq_preset = str(body.get("eq_preset") or "").strip()[:32]
        if eq_preset:
            payload["eq_preset"] = eq_preset
    elif action == "set_led":
        led = str(body.get("led") or "").strip().lower()
        if led not in {"green", "blue", "purple", "magenta", "yellow", "red", "cyan", "white", "off"}:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Warna LED tidak didukung."}, status_code=400)
        payload["led"] = led
    elif action == "set_mute":
        if "muted" not in body:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Status mute wajib dikirim."}, status_code=400)
        payload["muted"] = bool(body.get("muted"))
    elif action == "set_bluetooth":
        if "enabled" not in body:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Status bluetooth wajib dikirim."}, status_code=400)
        payload["enabled"] = bool(body.get("enabled"))
    elif action == "set_audio_mode":
        mode = str(body.get("mode") or "").strip().lower()
        if mode not in {"server", "clova"}:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Mode pemutaran harus 'server' atau 'clova'."}, status_code=400)
        payload["mode"] = mode
    elif action == "req_log":
        try:
            payload["lines"] = int(body.get("lines") or 50)
        except (TypeError, ValueError):
            payload["lines"] = 50
    elif action == "ota":
        comp = str(body.get("component") or "").strip()
        if comp not in _CLOVA_OTA_ALLOWED_COMPONENTS:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Komponen OTA tidak didukung."}, status_code=400)
        ota_url = str(body.get("url") or "").strip()
        allowed_ota_prefix = f"{_default_cloud_url()}/api/clova/ota/download/"
        if not ota_url.startswith(allowed_ota_prefix):
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "URL OTA hanya diizinkan dari server resmi."},
                status_code=400,
            )
        sha = str(body.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Checksum SHA-256 OTA tidak valid."}, status_code=400)
        payload["component"] = comp
        payload["url"] = ota_url
        payload["sha256"] = sha

    try:
        res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
        verified = bool(res.get("verified"))
        ack_detail = str(res.get("ack_detail") or "")
        rtt_ms = res.get("rtt_ms")
        msg = f"Terverifikasi Clova: {ack_detail}" if (verified and ack_detail) else f"Perintah '{action}' berhasil diverifikasi Clova."
        if rtt_ms is not None:
            msg += f" ({rtt_ms} ms)"
        return JSONResponse({
            "success": bool(res.get("success")),
            "verified": verified,
            "ack_status": res.get("ack_status", ""),
            "ack_detail": ack_detail,
            "rtt_ms": rtt_ms,
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "action": action,
            "transport": res.get("transport", ""),
            "message": msg,
        })
    except urllib.error.HTTPError as exc:
        detail = _extract_gateway_error(exc, f"Gagal menjalankan perintah '{action}'.")
        status_code = exc.code if exc.code in (400, 404, 409, 504) else 502
        return JSONResponse({
            "success": False,
            "verified": False,
            "ack_status": "timeout" if exc.code == 504 else "error",
            "request_id": req_id,
            "message": detail,
        }, status_code=status_code)
    except Exception as exc:
        logger.warning("[%s] clova command(%s) error: %s", req_id, action, exc)
        return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)


@router.post("/api/clova/reset-wifi")
async def api_clova_reset_wifi(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    mac = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            mac = str(body.get("mac") or "").strip()
    except Exception:
        pass
    try:
        res = _gateway_send_clova_command(user["id"], "reset_wifi", confirmed=True, mac=mac, request_id=req_id)
        return JSONResponse({
            "success": bool(res.get("success")),
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "transport": res.get("transport", ""),
            "message": "Perintah reset Wi-Fi terkirim. Speaker akan masuk ke hotspot Clova-Xiaozhi-Setup (lampu ungu).",
        })
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Speaker Clova ON+ sedang tidak terhubung."},
                status_code=404,
            )
        logger.warning("[%s] clova reset-wifi HTTP %s: %s", req_id, exc.code, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gagal mengirim perintah reset Wi-Fi."},
            status_code=502,
        )
    except Exception as exc:
        logger.warning("[%s] clova reset-wifi error: %s", req_id, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."},
            status_code=502,
        )


@router.get("/api/clova/mqtt-tokens")
async def api_list_clova_mqtt_tokens(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    tokens = get_store().list_clova_mqtt_tokens(user["id"])
    active_count = sum(1 for t in tokens if t.get("is_active"))
    return JSONResponse(
        {
            "success": True,
            "request_id": req_id,
            "tokens": tokens,
            "active_count": active_count,
            "max_tokens": MAX_CLOVA_TOKENS,
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/api/clova/mqtt-tokens/{token_id}/reveal")
async def api_reveal_clova_mqtt_token(token_id: int, request: Request):
    """Owner-only secure reveal of an active Clova MQTT link (decrypted from Fernet at rest)."""
    user = require_user(request)
    req_id = _req_id(request)
    revealed = get_store().reveal_clova_mqtt_token(
        user["id"],
        token_id,
        cloud_base_url=_default_cloud_url(),
    )
    if not revealed:
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "message": "Link token tidak ditemukan, sudah dicabut, atau belum mendukung salin ulang. Buat link baru jika diperlukan.",
            },
            status_code=404,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    return JSONResponse(
        {
            "success": True,
            "request_id": req_id,
            "token": revealed,
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/api/clova/mqtt-tokens")
async def api_create_clova_mqtt_token(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    store = get_store()
    active_count = store.count_active_clova_mqtt_tokens(user["id"])
    if active_count >= MAX_CLOVA_TOKENS:
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "active_count": active_count,
                "max_tokens": MAX_CLOVA_TOKENS,
                "message": f"Batas maksimal {MAX_CLOVA_TOKENS} perangkat Clova aktif sudah tercapai. Cabut atau hapus salah satu perangkat dulu.",
            },
            status_code=409,
        )
    label = "Clova ON+"
    mac = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            label = str(body.get("label") or "Clova ON+").strip()
            mac = str(body.get("mac") or "").strip()
    except Exception:
        pass
    created = store.create_clova_mqtt_token(
        user["id"],
        label=label,
        mac=mac,
        cloud_base_url=_default_cloud_url(),
    )
    logger.info("[%s] Created Clova MQTT token id=%s prefix=%s owner=%s (%d/%d)", req_id, created["id"], created["token_prefix"], user["id"], active_count + 1, MAX_CLOVA_TOKENS)
    return JSONResponse(
        {
            "success": True,
            "request_id": req_id,
            "token": created,
            "active_count": active_count + 1,
            "max_tokens": MAX_CLOVA_TOKENS,
            "message": "Link MQTT 1 baris berhasil dibuat. Salin dan tempelkan ke portal Clova ON+ untuk menyambungkan.",
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.patch("/api/clova/mqtt-tokens/{token_id}")
async def api_rename_clova_mqtt_token(token_id: int, request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    label = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            label = str(body.get("label") or "").strip()
    except Exception:
        pass
    if not label:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Nama perangkat tidak boleh kosong."},
            status_code=400,
        )
    ok = get_store().rename_clova_mqtt_token(user["id"], token_id, label)
    if not ok:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Token tidak ditemukan."},
            status_code=404,
        )
    return JSONResponse({"success": True, "request_id": req_id, "message": f"Nama Clova diubah menjadi '{label}'."})


@router.delete("/api/clova/mqtt-tokens/{token_id}")
async def api_revoke_or_delete_clova_mqtt_token(token_id: int, request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    permanent = str(request.query_params.get("permanent") or "").strip().lower() in ("1", "true", "yes")
    store = get_store()

    if permanent:
        removed = store.delete_clova_mqtt_token(user["id"], token_id)
        if not removed:
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Token tidak ditemukan."},
                status_code=404,
            )
        try:
            _gateway_disconnect_clova(
                user["id"],
                mac=removed.get("mac", ""),
                token_hash=removed.get("token_hash", ""),
                request_id=req_id,
            )
        except Exception as exc:
            logger.warning("[%s] gateway disconnect after delete failed: %s", req_id, exc)
        logger.info("[%s] Permanently deleted Clova MQTT token id=%s owner=%s", req_id, token_id, user["id"])
        return JSONResponse({"success": True, "request_id": req_id, "message": "Token Clova berhasil dihapus permanen."})

    existing = store.get_clova_mqtt_token(user["id"], token_id)
    ok = store.revoke_clova_mqtt_token(user["id"], token_id)
    if not ok:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Token tidak ditemukan atau sudah dicabut."},
            status_code=404,
        )
    if existing:
        try:
            _gateway_disconnect_clova(
                user["id"],
                mac=existing.get("mac", ""),
                token_hash=existing.get("token_hash", ""),
                request_id=req_id,
            )
        except Exception as exc:
            logger.warning("[%s] gateway disconnect after revoke failed: %s", req_id, exc)
    logger.info("[%s] Revoked Clova MQTT token id=%s owner=%s", req_id, token_id, user["id"])
    return JSONResponse({"success": True, "request_id": req_id, "message": "Token MQTT berhasil dicabut dan koneksi aktif diputus."})


@router.post("/api/internal/clova/mqtt-auth")
async def api_internal_clova_mqtt_auth(request: Request):
    """Internal endpoint for Mosquitto / WSS proxy to verify SHA-256 Clova MQTT token & ACL scope."""
    req_id = _req_id(request)
    if not _verify_internal_key(request):
        return JSONResponse({"ok": False, "request_id": req_id, "error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid json")
    except Exception:
        return JSONResponse({"ok": False, "request_id": req_id, "error": "invalid json"}, status_code=400)

    plain_token = str(body.get("token") or body.get("password") or "").strip()
    topic = str(body.get("topic") or "").strip()
    record = get_store().verify_clova_mqtt_token(plain_token)
    if not record:
        return JSONResponse({"ok": False, "request_id": req_id, "error": "invalid or revoked token"}, status_code=403)

    # Strict ACL check if a topic is provided
    allowed_prefix = record["topic_prefix"].rstrip("/") + "/"
    if topic and not topic.startswith(allowed_prefix):
        return JSONResponse({"ok": False, "request_id": req_id, "error": "topic forbidden"}, status_code=403)

    return JSONResponse({
        "ok": True,
        "request_id": req_id,
        "owner_id": record["owner_id"],
        "topic_prefix": record["topic_prefix"],
        "mac": record["mac"],
    })


_CLOVA_OTA_ALLOWED_COMPONENTS = {
    "clova-agent": "clova-agent",
    "clova-xiaozhi-rs": "clova-xiaozhi-rs",
}


def _clova_ota_dir() -> Path:
    raw = (os.getenv("CLOVA_OTA_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path("data") / "clova_ota"


def _sha256_and_verify_elf(file_path: Path) -> tuple[str, int] | None:
    if not file_path.is_file():
        return None
    size = file_path.stat().st_size
    if size <= 4 or size > 16 * 1024 * 1024:
        return None
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        head = f.read(4)
        if head != b"\x7fELF":
            return None
        h.update(head)
        while True:
            chunk = f.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest(), size


def _load_clova_ota_latest(request_id: str = "") -> dict:
    try:
        from xiaozhi.services.clova_release_service import sync_clova_ota_from_s3_if_missing
        sync_clova_ota_from_s3_if_missing(request_id=request_id)
    except Exception as exc:
        logger.debug("[%s] S3 Clova OTA sync skipped: %s", request_id, exc)

    ota_dir = _clova_ota_dir()
    manifest_path = ota_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"available": False, "reason": "Belum ada rilis OTA Clova di server."}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return {"available": False, "reason": "Manifest OTA tidak valid."}
    except Exception as exc:
        logger.warning("[%s] Failed reading clova OTA manifest: %s", request_id, exc)
        return {"available": False, "reason": "Gagal membaca manifest OTA."}

    component = str(manifest.get("component") or "clova-agent").strip()
    if component not in _CLOVA_OTA_ALLOWED_COMPONENTS:
        return {"available": False, "reason": "Komponen OTA tidak didukung."}

    bin_path = ota_dir / _CLOVA_OTA_ALLOWED_COMPONENTS[component]
    verified = _sha256_and_verify_elf(bin_path)
    if not verified:
        return {"available": False, "reason": f"Binary OTA '{component}' belum tersedia atau bukan ELF valid."}

    actual_sha, size_bytes = verified
    manifest_sha = str(manifest.get("sha256") or "").strip().lower()
    if manifest_sha and manifest_sha != actual_sha:
        logger.error("[%s] Clova OTA SHA-256 mismatch for %s: manifest=%s actual=%s", request_id, component, manifest_sha, actual_sha)
        return {"available": False, "reason": "Checksum binary OTA di server tidak cocok."}

    version = str(manifest.get("version") or "").strip() or "unknown"
    base_url = _default_cloud_url()
    return {
        "available": True,
        "version": version,
        "component": component,
        "url": f"{base_url}/api/clova/ota/download/{component}",
        "sha256": actual_sha,
        "size_bytes": size_bytes,
        "size_mb": f"{size_bytes / (1024 * 1024):.2f}",
        "notes": str(manifest.get("notes") or "").strip(),
        "updated_at": str(manifest.get("updated_at") or "").strip(),
        "storage_backend": str(manifest.get("storage_backend") or "local"),
    }


@router.get("/api/clova/ota/latest")
async def api_clova_ota_latest(request: Request):
    """Return latest verified Clova ON+ OTA release metadata for 1-click update on /clova."""
    require_user(request)
    req_id = _req_id(request)
    info = _load_clova_ota_latest(request_id=req_id)
    info["request_id"] = req_id
    return JSONResponse(info, headers={"X-Request-ID": req_id})


@router.get("/api/clova/ota/download/{component}")
async def api_clova_ota_download(component: str, request: Request):
    """Serve verified Clova ON+ ARM64 ELF binary over HTTPS for device PerformSafeOTA."""
    req_id = _req_id(request)
    comp = str(component or "").strip()
    if comp not in _CLOVA_OTA_ALLOWED_COMPONENTS:
        return JSONResponse({"error": "component not allowed", "request_id": req_id}, status_code=404, headers={"X-Request-ID": req_id})
    try:
        from xiaozhi.services.clova_release_service import sync_clova_ota_from_s3_if_missing
        sync_clova_ota_from_s3_if_missing(request_id=req_id)
    except Exception:
        pass
    bin_path = _clova_ota_dir() / _CLOVA_OTA_ALLOWED_COMPONENTS[comp]
    verified = _sha256_and_verify_elf(bin_path)
    if not verified:
        return JSONResponse({"error": "binary not found", "request_id": req_id}, status_code=404, headers={"X-Request-ID": req_id})
    actual_sha, _ = verified
    return FileResponse(
        path=str(bin_path),
        media_type="application/octet-stream",
        filename=comp,
        headers={
            "X-Clova-OTA-SHA256": actual_sha,
            "X-Request-ID": req_id,
            "Cache-Control": "no-store",
        },
    )


CLOVA_PLAYLIST_MAX_REPEAT = 10


def _clamp_clova_repeat(val) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(CLOVA_PLAYLIST_MAX_REPEAT, n))


def _load_clova_direct_playlist_tracks(owner_id: int, store=None) -> list[dict]:
    """Read-only fetch of the owner's active YouTube playlist tracks for Clova Direct playback.
    Never touches ESP32 audio_queue or radio streams."""
    st = store or get_store()
    raw_tracks = st.get_user_playlist(int(owner_id)) if hasattr(st, "get_user_playlist") else []
    tracks = []
    for idx, t in enumerate(raw_tracks or []):
        if not t.get("is_active", True):
            continue
        vid = str(t.get("video_id") or "").strip()
        if not vid or vid.lower().startswith("radio:"):
            continue
        tracks.append({
            "track_id": int(t.get("id") or 0),
            "track_number": int(t.get("track_number") or (idx + 1)),
            "video_id": vid,
            "title": str(t.get("title") or vid).strip()[:160],
            "duration": str(t.get("duration") or "").strip()[:32],
        })
    return tracks


@router.get("/api/clova/playlist")
async def api_clova_playlist_list(request: Request):
    """Return owner's active YouTube playlist tracks for Clova Direct mode UI."""
    user = require_user(request)
    req_id = _req_id(request)
    tracks = _load_clova_direct_playlist_tracks(user["id"])
    return JSONResponse({
        "success": True,
        "request_id": req_id,
        "tracks": tracks,
        "max_repeat": CLOVA_PLAYLIST_MAX_REPEAT,
    })


@router.post("/api/clova/playlist/play")
async def api_clova_playlist_play(request: Request):
    """Start Direct YouTube playlist playback strictly on the owner's Clova ON+ (never ESP32)."""
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    tracks = _load_clova_direct_playlist_tracks(user["id"])
    if not tracks:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Playlist YouTube Anda masih kosong. Tambahkan lagu di menu Playlist terlebih dahulu."},
            status_code=404,
        )

    mac = str(body.get("mac") or "").strip()
    shuffle = bool(body.get("shuffle", False))
    repeat_count = _clamp_clova_repeat(body.get("repeat_count", 1))
    try:
        start_track_id = int(body.get("track_id") or 0)
    except (TypeError, ValueError):
        start_track_id = 0

    if start_track_id > 0 and not any(t["track_id"] == start_track_id for t in tracks):
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Lagu tidak ditemukan di playlist akun Anda."},
            status_code=404,
        )

    payload = {
        "mac": mac,
        "action": "playlist_play",
        "tracks": [
            {"track_id": t["track_id"], "video_id": t["video_id"], "title": t["title"], "duration": t["duration"]}
            for t in tracks
        ],
        "start_track_id": start_track_id,
        "shuffle": shuffle,
        "repeat_count": repeat_count,
        "wait_ack": False,
    }
    try:
        res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
        pl_state = res.get("playlist_state") or {}
        active_title = pl_state.get("active_title") or tracks[0]["title"]
        return JSONResponse({
            "success": bool(res.get("success")),
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "playlist_state": pl_state,
            "message": f"Memutar langsung di Clova (Direct): {active_title} (Ulang {repeat_count}x{', Acak ON' if shuffle else ''}).",
        })
    except urllib.error.HTTPError as exc:
        detail = _extract_gateway_error(exc, "Gagal memutar playlist langsung di Clova ON+.")
        status_code = exc.code if exc.code in (400, 404, 409) else 502
        return JSONResponse({"success": False, "request_id": req_id, "message": detail}, status_code=status_code)
    except Exception as exc:
        logger.warning("[%s] clova playlist play error: %s", req_id, exc)
        return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)


@router.post("/api/clova/playlist/control")
async def api_clova_playlist_control(request: Request):
    """Control active Clova Direct playlist (next, prev, mode shuffle/repeat 1..10). Never touches ESP32."""
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    act = str(body.get("action") or "").strip().lower()
    action_map = {"next": "playlist_next", "prev": "playlist_prev", "mode": "playlist_mode"}
    if act not in action_map:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Aksi kontrol playlist tidak valid."}, status_code=400)

    payload = {
        "mac": str(body.get("mac") or "").strip(),
        "action": action_map[act],
        "wait_ack": False,
    }
    if act == "mode":
        if "shuffle" in body:
            payload["shuffle"] = bool(body.get("shuffle"))
        if "repeat_count" in body:
            payload["repeat_count"] = _clamp_clova_repeat(body.get("repeat_count"))

    try:
        res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
        pl_state = res.get("playlist_state") or {}
        return JSONResponse({
            "success": bool(res.get("success")),
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "playlist_state": pl_state,
            "message": "Kontrol playlist Clova diperbarui.",
        })
    except urllib.error.HTTPError as exc:
        detail = _extract_gateway_error(exc, "Gagal mengontrol playlist Clova ON+.")
        status_code = exc.code if exc.code in (400, 404, 409) else 502
        return JSONResponse({"success": False, "request_id": req_id, "message": detail}, status_code=status_code)
    except Exception as exc:
        logger.warning("[%s] clova playlist control error: %s", req_id, exc)
        return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)


_CLOVA_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_DIRECT_URL_REFRESH_COOLDOWN: dict[str, float] = {}
_DIRECT_URL_REFRESH_COOLDOWN_SEC = 15.0


def _is_googlevideo_https_url(raw_url: str) -> bool:
    try:
        parsed = urlparse(raw_url or "")
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (host == "googlevideo.com" or host.endswith(".googlevideo.com"))
    except Exception:
        return False


def _authenticate_clova_direct_caller(request: Request) -> int | None:
    """Return owner_id if caller has a valid Clova MQTT token or logged-in session."""
    auth_header = (request.headers.get("authorization") or "").strip()
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = (request.headers.get("x-clova-token") or "").strip()
    if token:
        rec = get_store().verify_clova_mqtt_token(token)
        if rec and rec.get("owner_id"):
            return int(rec["owner_id"])
        return None
    from xiaozhi.dependencies import get_current_user
    user = get_current_user(request)
    if user and user.get("id"):
        return int(user["id"])
    return None


@router.get("/api/clova/direct-url/{video_id}")
async def api_clova_direct_url(video_id: str, request: Request, force_refresh: bool = False):
    """Resolve a signed YouTube googlevideo audio/webm Opus URL for Clova Direct playback.

    Zero audio bytes pass through the VPS: only the short-lived CDN URL is returned
    so Clova ON+ streams directly from YouTube CDN over its own Wi-Fi.
    No cookies or server secrets are ever returned.
    """
    req_id = _req_id(request)
    owner_id = _authenticate_clova_direct_caller(request)
    if not owner_id:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Token perangkat atau sesi login diperlukan."},
            status_code=401,
        )

    vid = (video_id or "").strip()
    if not _CLOVA_VIDEO_ID_RE.match(vid):
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "video_id tidak valid."},
            status_code=400,
        )

    allow_force = False
    if force_refresh:
        now = time.monotonic()
        last = _DIRECT_URL_REFRESH_COOLDOWN.get(vid, 0.0)
        if (now - last) >= _DIRECT_URL_REFRESH_COOLDOWN_SEC:
            _DIRECT_URL_REFRESH_COOLDOWN[vid] = now
            allow_force = True

    try:
        from xiaozhi.services.youtube_streamer import extract_audio_url

        stream_url, title = await extract_audio_url(vid, force_refresh=allow_force)
    except Exception as exc:
        logger.warning("[%s] clova direct-url resolve failed owner=%s vid=%s: %s", req_id, owner_id, vid, exc)
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "Gagal resolve URL audio YouTube."},
            status_code=502,
        )

    if not stream_url or not _is_googlevideo_https_url(stream_url):
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": "URL CDN YouTube langsung tidak tersedia."},
            status_code=502,
        )

    qs = parse_qs(urlparse(stream_url).query)
    mime = str((qs.get("mime") or [""])[0]).split(";")[0].strip().lower()
    if mime and mime != "audio/webm":
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": f"Format {mime} belum didukung decoder Direct WebM/Opus."},
            status_code=422,
        )

    try:
        itag = int((qs.get("itag") or ["0"])[0] or 0)
    except ValueError:
        itag = 0
    try:
        content_length = int((qs.get("clen") or ["0"])[0] or 0)
    except ValueError:
        content_length = 0

    return JSONResponse(
        {
            "success": True,
            "request_id": req_id,
            "video_id": vid,
            "title": str(title or ""),
            "url": stream_url,
            "mime": mime or "audio/webm",
            "itag": itag,
            "sample_rate": 48000,
            "channels": 2,
            "content_length": content_length,
            "user_agent": "Mozilla/5.0",
        },
        headers={"Cache-Control": "private, no-store", "X-Request-ID": req_id},
    )


@router.get("/api/clova/yt-profiles")
async def api_clova_yt_profiles(request: Request):
    """Read-only Remote Config of YouTube InnerTube client profiles for Clova ON+ Direct playback.

    Served from in-memory cache with ETag/304 support (zero DB queries).
    """
    req_id = _req_id(request)
    from xiaozhi.services.clova_yt_profiles import get_clova_yt_profiles

    cfg = get_clova_yt_profiles()
    etag = str(cfg.get("etag") or "")
    inm = (request.headers.get("if-none-match") or "").strip()
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=300",
        "X-Request-ID": req_id,
    }
    if etag and inm == etag:
        return Response(status_code=304, headers=headers)

    return JSONResponse(
        {
            "schema": cfg.get("schema", 1),
            "updated_at": cfg.get("updated_at", ""),
            "etag": etag,
            "profiles": cfg.get("profiles", []),
            "request_id": req_id,
        },
        headers=headers,
    )


@router.get("/api/clova/alarm/{preset_id}.mp3")
async def api_clova_alarm_mp3(preset_id: str, request: Request):
    """Serve synthesized preset alarm ringtone MP3 for Clova ON+ speaker playback."""
    req_id = _req_id(request)
    preset = get_clova_alarm_preset(preset_id)
    if not preset:
        return JSONResponse({"error": "alarm preset not found", "request_id": req_id}, status_code=404)
    try:
        mp3_bytes = get_clova_alarm_mp3(preset["id"])
    except Exception as exc:
        logger.warning("[%s] clova alarm MP3 generation failed (%s): %s", req_id, preset["id"], exc)
        return JSONResponse({"error": "failed generating alarm audio", "request_id": req_id}, status_code=500)
    return Response(
        content=mp3_bytes,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Request-ID": req_id,
        },
    )


def _get_owner_clova_audio_mode(owner_id: int, target_mac: str = "", request_id: str = "") -> str:
    """Return active Clova device audio_mode ('clova' or 'server'), or '' if device offline/unknown."""
    from xiaozhi.core.utils import normalize_mac_address

    norm = normalize_mac_address((target_mac or "").strip()) or ""
    try:
        res = _gateway_get_clova_status(owner_id, request_id=request_id)
        devs = res.get("devices") or []
        chosen = None
        if norm:
            chosen = next((d for d in devs if (normalize_mac_address(d.get("mac") or "") or "") == norm), None)
        if chosen is None and devs:
            chosen = devs[0]
        if chosen is not None:
            mode = str(chosen.get("audio_mode") or "clova").strip().lower()
            return "server" if mode == "server" else "clova"
    except Exception:
        pass
    return ""


@router.post("/api/clova/alarm/play")
async def api_clova_alarm_play(request: Request):
    """Trigger one of the 6 preset alarm ringtones OR a Direct YouTube playlist track remotely on Clova ON+."""
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    sound_source = str(body.get("sound_source") or "preset").strip().lower()
    if sound_source not in ("preset", "playlist"):
        return JSONResponse({"success": False, "request_id": req_id, "message": "Sumber suara alarm tidak valid."}, status_code=400)

    preset_id = str(body.get("preset") or body.get("preset_id") or "classic_bell").strip().lower()
    preset = get_clova_alarm_preset(preset_id)
    if not preset:
        if sound_source == "playlist":
            preset = CLOVA_ALARM_PRESETS[0]
        else:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Preset alarm tidak dikenal."}, status_code=400)

    req_mac = str(body.get("mac") or "").strip()
    if sound_source == "playlist":
        audio_mode = _get_owner_clova_audio_mode(user["id"], req_mac, request_id=req_id)
        if audio_mode == "server":
            return JSONResponse(
                {
                    "success": False,
                    "requires_direct_mode": True,
                    "request_id": req_id,
                    "message": "Fitur alarm dari Playlist Musik hanya mendukung mode pemutaran Via Clova (Direct). Silakan aktifkan pemutaran Via Clova (Direct) terlebih dahulu.",
                },
                status_code=409,
            )

        pl_vid = str(body.get("playlist_video_id") or body.get("video_id") or "").strip()
        if not pl_vid:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Pilih lagu dari Playlist YouTube terlebih dahulu."}, status_code=400)
        if pl_vid.lower().startswith("tt_") or pl_vid.lower().startswith("radio:"):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Alarm Playlist Direct hanya mendukung lagu YouTube (bukan TikTok/Radio via Server)."}, status_code=400)

        tracks = _load_clova_direct_playlist_tracks(user["id"])
        matched = next((t for t in tracks if t.get("video_id") == pl_vid), None)
        if not matched:
            return JSONResponse({"success": False, "request_id": req_id, "message": "Lagu tersebut tidak ditemukan di Playlist YouTube akun Anda."}, status_code=404)

        pl_title = str(matched.get("title") or body.get("playlist_title") or pl_vid).strip()[:160]
        try:
            dur_sec = max(5, min(CLOVA_ALARM_MAX_DURATION_SEC, int(body.get("duration_sec") or 20)))
        except (TypeError, ValueError):
            dur_sec = 20

        payload = {
            "mac": req_mac,
            "action": "alarm_play",
            "sound_source": "playlist",
            "preset": preset["id"],
            "video_id": pl_vid,
            "title": pl_title,
            "duration_sec": dur_sec,
            "wait_ack": False,
        }
        try:
            res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
            return JSONResponse({
                "success": bool(res.get("success")),
                "request_id": req_id,
                "mac": res.get("mac", ""),
                "sound_source": "playlist",
                "preset": preset["id"],
                "playlist_video_id": pl_vid,
                "title": pl_title,
                "transport": res.get("transport", ""),
                "message": f"🎵 Tes Alarm Playlist Direct '{pl_title}' diputar langsung di Clova ON+.",
            })
        except urllib.error.HTTPError as exc:
            detail = _extract_gateway_error(exc, "Gagal memutar tes alarm playlist di Clova ON+.")
            status_code = exc.code if exc.code in (400, 404, 409) else 502
            return JSONResponse(
                {
                    "success": False,
                    "requires_direct_mode": status_code == 409,
                    "request_id": req_id,
                    "message": detail,
                },
                status_code=status_code,
            )
        except Exception as exc:
            logger.warning("[%s] clova playlist alarm play error: %s", req_id, exc)
            return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)

    payload = {
        "mac": req_mac,
        "action": "alarm_play",
        "sound_source": "preset",
        "preset": preset["id"],
        "wait_ack": False,
    }
    try:
        res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
        return JSONResponse({
            "success": bool(res.get("success")),
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "sound_source": "preset",
            "preset": preset["id"],
            "title": preset["label"],
            "transport": res.get("transport", ""),
            "message": f"🔔 Alarm '{preset['label']}' dibunyikan di Clova ON+.",
        })
    except urllib.error.HTTPError as exc:
        detail = _extract_gateway_error(exc, "Gagal membunyikan alarm di Clova ON+.")
        status_code = exc.code if exc.code in (400, 404, 409) else 502
        return JSONResponse({"success": False, "request_id": req_id, "message": detail}, status_code=status_code)
    except Exception as exc:
        logger.warning("[%s] clova alarm play error: %s", req_id, exc)
        return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)


def _resolve_owner_clova_mac_for_alarm(owner_id: int, requested_mac: str = "", request_id: str = "") -> str:
    from xiaozhi.core.utils import normalize_mac_address

    norm = normalize_mac_address((requested_mac or "").strip()) or ""
    if norm:
        return norm
    try:
        res = _gateway_get_clova_status(owner_id, request_id=request_id)
        devs = res.get("devices") or []
        if devs:
            return normalize_mac_address(devs[0].get("mac") or "") or ""
    except Exception:
        pass
    return ""


@router.get("/api/clova/alarms")
async def api_clova_alarms_list(request: Request):
    """Return owner+device-scoped 6-slot alarm schedules for Clova ON+."""
    user = require_user(request)
    req_id = _req_id(request)
    mac = _resolve_owner_clova_mac_for_alarm(user["id"], request.query_params.get("mac") or "", request_id=req_id)
    alarms = get_store().list_clova_alarm_schedules(user["id"], mac=mac)
    return JSONResponse({
        "success": True,
        "request_id": req_id,
        "mac": mac,
        "max_slots": CLOVA_ALARM_MAX_SLOTS,
        "max_duration_sec": CLOVA_ALARM_MAX_DURATION_SEC,
        "days": list(CLOVA_ALARM_DAYS),
        "presets": list(CLOVA_ALARM_PRESETS),
        "alarms": alarms,
    })


@router.put("/api/clova/alarms/{slot_no}")
async def api_clova_alarm_save(slot_no: int, request: Request):
    """Create or update one of the 6 Clova ON+ alarm slots scoped by owner+MAC and push WSS sync."""
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    target_mac = _resolve_owner_clova_mac_for_alarm(user["id"], str(body.get("mac") or ""), request_id=req_id)
    sound_source = str(body.get("sound_source") or "preset").strip().lower()
    if sound_source == "playlist":
        audio_mode = _get_owner_clova_audio_mode(user["id"], target_mac, request_id=req_id)
        if audio_mode == "server":
            return JSONResponse(
                {
                    "success": False,
                    "requires_direct_mode": True,
                    "request_id": req_id,
                    "message": "Fitur alarm dari Playlist Musik hanya mendukung mode pemutaran Via Clova (Direct). Silakan aktifkan pemutaran Via Clova (Direct) terlebih dahulu.",
                },
                status_code=409,
            )
        pl_vid = str(body.get("playlist_video_id") or "").strip()
        if not pl_vid:
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Pilih lagu dari Playlist YouTube terlebih dahulu."},
                status_code=400,
            )
        if pl_vid.lower().startswith("tt_") or pl_vid.lower().startswith("radio:"):
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Alarm Playlist Direct hanya mendukung lagu YouTube (bukan TikTok/Radio via Server)."},
                status_code=400,
            )
        tracks = _load_clova_direct_playlist_tracks(user["id"])
        matched = next((t for t in tracks if t.get("video_id") == pl_vid), None)
        if matched:
            body = dict(body)
            body["playlist_title"] = str(matched.get("title") or body.get("playlist_title") or pl_vid).strip()[:160]
        elif not body.get("playlist_title"):
            return JSONResponse(
                {"success": False, "request_id": req_id, "message": "Lagu tidak ditemukan di Playlist YouTube akun Anda."},
                status_code=404,
            )

    try:
        alarms = get_store().save_clova_alarm_slot(user["id"], slot_no, body, mac=target_mac)
    except ClovaAlarmConflictError as exc:
        return JSONResponse(
            {"success": False, "conflict": True, "request_id": req_id, "message": str(exc)},
            status_code=409,
        )
    except ValueError as exc:
        return JSONResponse(
            {"success": False, "request_id": req_id, "message": str(exc)},
            status_code=400,
        )

    synced_devices = 0
    sync_error = ""
    try:
        res = _gateway_sync_clova_alarms(
            user["id"],
            alarms,
            mac=target_mac,
            request_id=req_id,
        )
        synced_devices = int(res.get("synced_devices") or 0)
    except Exception as exc:
        logger.warning("[%s] clova alarm sync failed owner=%s: %s", req_id, user["id"], exc)
        sync_error = str(exc)

    if synced_devices > 0:
        msg = f"Jadwal Slot {slot_no} disimpan & langsung disinkronkan ke {synced_devices} Clova ON+."
    elif sync_error:
        msg = f"Jadwal Slot {slot_no} tersimpan di server (sinkronisasi otomatis saat Clova online)."
    else:
        msg = f"Jadwal Slot {slot_no} tersimpan di server (otomatis dikirim saat Clova online)."

    return JSONResponse({
        "success": True,
        "request_id": req_id,
        "slot_no": slot_no,
        "synced": synced_devices > 0,
        "synced_devices": synced_devices,
        "alarms": alarms,
        "message": msg,
    })


@router.get("/api/clova/radio")
async def api_clova_radio_list(request: Request):
    """Return the 25 curated live MP3 radio stations streamed directly on Clova ON+."""
    require_user(request)
    req_id = _req_id(request)
    stations = list_clova_radio_stations()
    return JSONResponse({
        "success": True,
        "request_id": req_id,
        "count": len(stations),
        "stations": stations,
    })


@router.post("/api/clova/radio/play")
async def api_clova_radio_play(request: Request):
    """Start direct live MP3 radio playback on the owner's Clova ON+ (zero VPS relay)."""
    user = require_user(request)
    req_id = _req_id(request)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("invalid")
    except Exception:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Payload JSON tidak valid."}, status_code=400)

    station_id = str(body.get("station_id") or "").strip().lower()
    station = get_clova_radio_station(station_id)
    if not station:
        return JSONResponse({"success": False, "request_id": req_id, "message": "Stasiun radio tidak ditemukan dalam katalog Clova."}, status_code=404)

    payload = {
        "mac": str(body.get("mac") or "").strip(),
        "action": "radio_play",
        "station_id": station["id"],
        "stream_url": station["stream_url"],
        "title": f"Radio: {station['name']}",
        "wait_ack": False,
    }
    try:
        res = _gateway_send_clova_payload(user["id"], payload, request_id=req_id)
        return JSONResponse({
            "success": bool(res.get("success")),
            "request_id": req_id,
            "mac": res.get("mac", ""),
            "station_id": station["id"],
            "title": payload["title"],
            "station_name": station["name"],
            "transport": res.get("transport", ""),
            "message": f"📻 Memutar langsung di Clova: {station['name']} ({station['genre']}).",
        })
    except urllib.error.HTTPError as exc:
        detail = _extract_gateway_error(exc, "Gagal memutar radio langsung di Clova ON+.")
        status_code = exc.code if exc.code in (400, 404, 409) else 502
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "bluetooth_active": status_code == 409,
                "message": detail,
            },
            status_code=status_code,
        )
    except Exception as exc:
        logger.warning("[%s] clova radio play error: %s", req_id, exc)
        return JSONResponse({"success": False, "request_id": req_id, "message": "Gateway tidak dapat dihubungi."}, status_code=502)
