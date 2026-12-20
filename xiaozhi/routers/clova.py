"""Web UI, JSON API, and MQTT Token routes for Clova ON+ smart speaker management."""

import hmac
import json
import logging
import os
import urllib.error

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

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
)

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


def _safe_snapshot(owner_id: int, request_id: str) -> dict:
    devices = []
    unclaimed = []
    gateway_error = ""
    try:
        res = _gateway_get_clova_status(owner_id, request_id=request_id)
        devices = res.get("devices") or []
    except Exception as exc:
        logger.warning("[%s] clova status fetch failed for owner=%s: %s", request_id, owner_id, exc)
        gateway_error = f"Gateway belum dapat dihubungi (Request ID: {request_id})."
    try:
        u_res = _gateway_get_clova_unclaimed(request_id=request_id)
        unclaimed = u_res.get("devices") or []
    except Exception as exc:
        logger.warning("[%s] clova unclaimed fetch failed: %s", request_id, exc)
    return {
        "devices": devices,
        "unclaimed": unclaimed,
        "gateway_error": gateway_error,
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
    snap = _safe_snapshot(user["id"], req_id)
    tokens = []
    try:
        tokens = get_store().list_clova_mqtt_tokens(user["id"])
    except Exception as exc:
        logger.warning("[%s] list_clova_mqtt_tokens failed for owner=%s: %s", req_id, user["id"], exc)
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
            "clova_mqtt_tokens": tokens,
            "clova_max_tokens": MAX_CLOVA_TOKENS,
            "gateway_error": snap["gateway_error"],
        },
    )


@router.get("/api/clova/status")
async def api_clova_status(request: Request):
    user = require_user(request)
    req_id = _req_id(request)
    snap = _safe_snapshot(user["id"], req_id)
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
            payload["eq"] = [int(v) for v in eq]
        except (TypeError, ValueError):
            return JSONResponse({"success": False, "request_id": req_id, "message": "Nilai band EQ harus angka bulat."}, status_code=400)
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
        payload["component"] = str(body.get("component") or "").strip()
        payload["url"] = str(body.get("url") or "").strip()
        payload["sha256"] = str(body.get("sha256") or "").strip()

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
    return JSONResponse({
        "success": True,
        "request_id": req_id,
        "tokens": tokens,
        "active_count": active_count,
        "max_tokens": MAX_CLOVA_TOKENS,
    })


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
            "message": "Link MQTT 1 baris berhasil dibuat. Salin sekarang — token ini hanya ditampilkan sekali.",
        },
        headers={"Cache-Control": "no-store"},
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
