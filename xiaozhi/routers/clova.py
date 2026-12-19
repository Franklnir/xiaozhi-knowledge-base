"""Web UI and JSON API routes for Clova ON+ smart speaker management."""

import logging
import os
import urllib.error

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from xiaozhi.dependencies import render, require_user
from xiaozhi.mcp.clova_tools import (
    _gateway_claim_clova,
    _gateway_get_clova_status,
    _gateway_get_clova_unclaimed,
    _gateway_send_clova_command,
)

logger = logging.getLogger("xiaozhi.routers.clova")
router = APIRouter(tags=["clova"])


def _default_cloud_url() -> str:
    base = (os.getenv("SERVER_BASE_URL") or "https://xiaozhiscig.biz.id").strip().rstrip("/")
    return base


def _safe_snapshot(owner_id: int) -> dict:
    devices = []
    unclaimed = []
    gateway_error = ""
    try:
        res = _gateway_get_clova_status(owner_id)
        devices = res.get("devices") or []
    except Exception as exc:
        logger.warning("clova status fetch failed for owner=%s: %s", owner_id, exc)
        gateway_error = "Gateway belum dapat dihubungi."
    try:
        u_res = _gateway_get_clova_unclaimed()
        unclaimed = u_res.get("devices") or []
    except Exception as exc:
        logger.warning("clova unclaimed fetch failed: %s", exc)
    return {
        "devices": devices,
        "unclaimed": unclaimed,
        "gateway_error": gateway_error,
    }


@router.get("/clova", response_class=HTMLResponse)
async def clova_page(request: Request):
    user = require_user(request)
    snap = _safe_snapshot(user["id"])
    return render(
        request,
        "clova.html",
        {
            "page": "clova",
            "active_page": "clova",
            "title": "Clova ON+",
            "cloud_server_url": _default_cloud_url(),
            "clova_devices": snap["devices"],
            "clova_unclaimed": snap["unclaimed"],
            "gateway_error": snap["gateway_error"],
        },
    )


@router.get("/api/clova/status")
async def api_clova_status(request: Request):
    user = require_user(request)
    snap = _safe_snapshot(user["id"])
    return JSONResponse({"success": True, **snap})


@router.post("/api/clova/claim")
async def api_clova_claim(request: Request):
    user = require_user(request)
    mac = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            mac = str(body.get("mac") or "").strip()
    except Exception:
        pass
    try:
        res = _gateway_claim_clova(user["id"], confirmed=True, mac=mac)
        return JSONResponse(res)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse({"success": False, "message": "Tidak ada speaker Clova ON+ baru yang menunggu diklaim."}, status_code=404)
        if exc.code == 409:
            return JSONResponse({"success": False, "message": "Lebih dari 1 speaker baru terdeteksi atau perangkat sudah dimiliki akun lain."}, status_code=409)
        logger.warning("clova claim HTTP %s: %s", exc.code, exc)
        return JSONResponse({"success": False, "message": "Gagal mengklaim speaker Clova ON+."}, status_code=502)
    except Exception as exc:
        logger.warning("clova claim error: %s", exc)
        return JSONResponse({"success": False, "message": "Gateway tidak dapat dihubungi."}, status_code=502)


@router.post("/api/clova/reset-wifi")
async def api_clova_reset_wifi(request: Request):
    user = require_user(request)
    mac = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            mac = str(body.get("mac") or "").strip()
    except Exception:
        pass
    try:
        res = _gateway_send_clova_command(user["id"], "reset_wifi", confirmed=True, mac=mac)
        return JSONResponse({
            "success": bool(res.get("success")),
            "mac": res.get("mac", ""),
            "message": "Perintah reset Wi-Fi terkirim. Speaker akan masuk ke hotspot Clova-Xiaozhi-Setup (lampu ungu).",
        })
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse({"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung."}, status_code=404)
        logger.warning("clova reset-wifi HTTP %s: %s", exc.code, exc)
        return JSONResponse({"success": False, "message": "Gagal mengirim perintah reset Wi-Fi."}, status_code=502)
    except Exception as exc:
        logger.warning("clova reset-wifi error: %s", exc)
        return JSONResponse({"success": False, "message": "Gateway tidak dapat dihubungi."}, status_code=502)
