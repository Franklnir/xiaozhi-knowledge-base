import asyncio
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional, Set
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from xiaozhi.dependencies import (
    get_current_user,
    get_store,
    make_csrf_token,
    render,
    require_admin,
    validate_csrf,
    redirect_with_message,
)
from xiaozhi.services.mcp_service import (
    mcp_bridge_tasks,
    mcp_connection_states,
    mcp_state_lock,
    set_mcp_connection_state,
    signal_mcp_reload,
)

from xiaozhi.services.admin_overview_service import (
    get_admin_overview_metrics,
    invalidate_admin_overview_cache,
    paginate_admin_users,
)
from xiaozhi.services.db_maintenance import prune_old_mqtt_events
from xiaozhi.services.playback_tracker import playback_tracker

logger = logging.getLogger("xiaozhi.admin")
router = APIRouter()

_prune_lock = threading.Lock()
_last_prune_ts = 0.0
_PRUNE_COOLDOWN_SEC = 30.0


def _is_same_origin_ws(websocket: WebSocket) -> bool:
    """Reject cross-site WebSocket handshakes (CSWSH) when an Origin header is supplied."""
    origin = (websocket.headers.get("origin") or "").strip()
    if not origin:
        return True
    host = (
        websocket.headers.get("x-forwarded-host")
        or websocket.headers.get("host")
        or ""
    ).split(",")[0].strip().lower()
    if not host:
        return False
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host

# Active admin websocket connections for real-time dashboard sync
_admin_ws_clients: Set[WebSocket] = set()
_admin_snapshot_lock = threading.Lock()
_admin_snapshot_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
_ADMIN_SNAPSHOT_TTL_SEC = 5.0
_admin_broadcast_lock = asyncio.Lock()
_last_admin_broadcast_ts = 0.0
_ADMIN_BROADCAST_MIN_INTERVAL_SEC = 1.5


def invalidate_admin_snapshot_cache() -> None:
    with _admin_snapshot_lock:
        _admin_snapshot_cache["ts"] = 0.0
        _admin_snapshot_cache["data"] = None


def get_admin_dashboard_snapshot(*, force: bool = False) -> Dict[str, Any]:
    """Generate complete real-time snapshot of users, streams, and system metrics (with short TTL cache)."""
    now = time.monotonic()
    if not force:
        with _admin_snapshot_lock:
            cached = _admin_snapshot_cache.get("data")
            if cached is not None and (now - float(_admin_snapshot_cache.get("ts") or 0.0)) < _ADMIN_SNAPSHOT_TTL_SEC:
                return cached
    store = get_store()
    managed_users = store.list_admin_manageable_users()

    # Active YouTube Music streams
    active_streams = playback_tracker.get_active_sessions()
    active_user_map = {int(s["user_id"]): s for s in active_streams if s.get("user_id")}
    active_mac_map = {
        str(s["device_mac"]).replace(":", "").replace("-", "").strip().lower(): s
        for s in active_streams if s.get("device_mac") and not str(s.get("device_mac", "")).lower().startswith("esp32 board")
    }

    # Fetch today's activity (stream youtube & mcp tools called)
    today_activities = {}
    try:
        today_activities = store.get_today_users_activity()
    except Exception as e:
        logger.warning("Failed to fetch today activity: %s", e)

    # Attach YouTube active stream info and today's activity to each user
    for u in managed_users:
        uid = int(u["id"])
        stream = active_user_map.get(uid)
        if not stream and u.get("device_mac"):
            clean_mac = str(u["device_mac"]).replace(":", "").replace("-", "").strip().lower()
            stream = active_mac_map.get(clean_mac)
        u["youtube_stream"] = stream
        if stream:
            u["is_playing"] = True
            u["current_track"] = stream.get("title", "")

        user_act = dict(today_activities.get(uid, {
            "tools_count": 0,
            "youtube_count": 0,
            "tools_list": [],
            "last_tool": "",
            "last_song": "",
            "last_activity_time": "",
            "last_message_preview": "",
        }))
        if stream or u.get("is_playing"):
            user_act["youtube_count"] = max(1, user_act.get("youtube_count", 0))
            if stream and stream.get("title") and not user_act.get("last_song"):
                user_act["last_song"] = stream.get("title")

        has_stream_today = bool(user_act.get("youtube_count", 0) > 0 or u.get("is_playing") or stream)
        has_tools_today = bool(user_act.get("tools_count", 0) > 0)
        has_activity_today = has_stream_today or has_tools_today

        user_act["has_activity"] = has_activity_today
        user_act["has_stream"] = has_stream_today
        user_act["has_tools"] = has_tools_today
        u["activity_today"] = user_act

    totals = {
        "users": len(managed_users),
        "materials": sum(u.get("usage", {}).get("materials", 0) for u in managed_users),
        "live_apis": sum(u.get("usage", {}).get("live_apis", 0) for u in managed_users),
        "relay_rooms": sum(u.get("usage", {}).get("relay_rooms", 0) for u in managed_users),
        "youtube_active": len(active_streams),
        "mac_saved": sum(1 for u in managed_users if u.get("device_mac")),
        "users_active_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_activity")),
        "users_tools_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_tools")),
        "users_stream_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_stream")),
    }

    snapshot = {
        "users": managed_users,
        "active_streams": active_streams,
        "total_active_streams": len(active_streams),
        "totals": totals,
    }
    with _admin_snapshot_lock:
        _admin_snapshot_cache["ts"] = time.monotonic()
        _admin_snapshot_cache["data"] = snapshot
    return snapshot


def build_compact_admin_payload(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Return a compact WS/polling payload containing only KPI totals, active streams, and active/connected users."""
    compact_users = []
    for u in snapshot.get("users") or []:
        act = u.get("activity_today") or {}
        mcp = u.get("mcp_status") or {}
        is_relevant = bool(
            u.get("is_playing")
            or u.get("youtube_stream")
            or mcp.get("connected")
            or act.get("has_activity")
        )
        if not is_relevant:
            continue
        compact_users.append({
            "id": u.get("id"),
            "username": u.get("username") or "",
            "email": u.get("email") or "",
            "device_mac": u.get("device_mac") or "",
            "device_name": u.get("device_name") or "",
            "is_playing": bool(u.get("is_playing") or u.get("youtube_stream")),
            "current_track": u.get("current_track") or "",
            "mcp_status": {"connected": bool(mcp.get("connected"))},
            "activity_today": {
                "has_activity": bool(act.get("has_activity")),
                "has_stream": bool(act.get("has_stream")),
                "has_tools": bool(act.get("has_tools")),
                "tools_count": int(act.get("tools_count") or 0),
                "youtube_count": int(act.get("youtube_count") or 0),
                "last_song": act.get("last_song") or "",
            },
        })
    return {
        "compact": True,
        "totals": snapshot.get("totals") or {},
        "active_streams": snapshot.get("active_streams") or [],
        "total_active_streams": int(snapshot.get("total_active_streams") or 0),
        "users": compact_users,
    }


async def broadcast_admin_users_update():
    """Broadcast compact, debounced real-time delta update to connected admin websockets."""
    global _last_admin_broadcast_ts
    invalidate_admin_snapshot_cache()
    if not _admin_ws_clients:
        return
    async with _admin_broadcast_lock:
        now = time.monotonic()
        elapsed = now - _last_admin_broadcast_ts
        if elapsed < _ADMIN_BROADCAST_MIN_INTERVAL_SEC:
            await asyncio.sleep(_ADMIN_BROADCAST_MIN_INTERVAL_SEC - elapsed)
        if not _admin_ws_clients:
            return
        snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot, force=True)
        payload = build_compact_admin_payload(snapshot)
        _last_admin_broadcast_ts = time.monotonic()
    stale = set()
    for ws in list(_admin_ws_clients):
        try:
            await ws.send_json({"type": "update", "data": payload})
        except Exception:
            stale.add(ws)
    for ws in stale:
        _admin_ws_clients.discard(ws)


@router.get("/admin/overview", response_class=HTMLResponse)
async def admin_overview_page(request: Request):
    """Lightweight mini-Grafana overview page (0 extra containers, cached metrics)."""
    admin = require_admin(request)
    return render(
        request,
        "admin/overview.html",
        {
            "user": admin,
            "csrf_token": make_csrf_token(admin),
            "active_page": "admin_overview",
            "page": "admin_overview",
        },
    )


@router.get("/admin/api/overview-metrics")
async def admin_api_overview_metrics(request: Request, force: bool = False):
    """Return 60s cached lightweight system/DB/activity metrics for /admin/overview."""
    require_admin(request)
    store = get_store()
    snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot, force=force)
    metrics = await asyncio.to_thread(
        get_admin_overview_metrics,
        store,
        totals=snapshot["totals"],
        force=force,
    )
    return {"success": True, "data": metrics}


@router.get("/admin/console", response_class=HTMLResponse)
async def admin_console_page(request: Request):
    """Dedicated Live Server & MCP Console (SSE) separated from /admin user list."""
    admin = require_admin(request)
    return render(
        request,
        "admin/console.html",
        {
            "user": admin,
            "csrf_token": make_csrf_token(admin),
            "active_page": "admin_console",
            "page": "admin_console",
        },
    )


@router.get("/admin/api/users-page")
async def admin_api_users_page(
    request: Request,
    page: int = 1,
    per_page: int = 25,
    q: str = "",
    filter: str = "all",
):
    """Server-side paginated, filtered, and sorted user list for Admin panel."""
    require_admin(request)
    snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot)
    paged = paginate_admin_users(
        snapshot["users"],
        page=page,
        per_page=per_page,
        q=q,
        filter_mode=filter,
    )
    return {"success": True, **paged}


@router.post("/admin/api/maintenance/prune-mqtt")
async def admin_api_maintenance_prune_mqtt(
    request: Request,
    csrf_token: str = Form(...),
):
    """Manually trigger bounded batch cleanup of mqtt_gateway_events older than 7 days."""
    global _last_prune_ts
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)

    now = time.monotonic()
    with _prune_lock:
        remaining = _PRUNE_COOLDOWN_SEC - (now - _last_prune_ts)
        if _last_prune_ts > 0 and remaining > 0:
            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "message": f"Tunggu {int(remaining) + 1} detik sebelum menjalankan prune lagi.",
                },
            )
        _last_prune_ts = now

    store = get_store()
    deleted = await asyncio.to_thread(
        prune_old_mqtt_events,
        store,
        retention_days=7,
        batch_size=5000,
        max_batches=10,
    )
    invalidate_admin_overview_cache()
    return {
        "success": True,
        "deleted": int(deleted),
        "message": f"Berhasil membersihkan {int(deleted):,} baris mqtt_gateway_events (> 7 hari).",
    }


def _filter_sort_slice_users(
    users: list[dict[str, Any]],
    *,
    page: int = 1,
    per_page: int = 25,
    q: str = "",
    filter_mode: str = "all",
) -> Dict[str, Any]:
    """Filter, sort, and slice full admin user dicts so /admin stays lightweight without losing totals."""
    safe_per_page = max(10, min(int(per_page or 25), 50))
    needle = (q or "").strip().lower()
    mode = (filter_mode or "all").strip().lower()

    matched: list[dict[str, Any]] = []
    for u in users:
        act = u.get("activity_today") or {}
        mcp = u.get("mcp_status") or {}
        is_playing = bool(u.get("is_playing") or u.get("youtube_stream"))
        is_mcp = bool(mcp.get("connected"))
        has_mac = bool(u.get("device_mac")) or any(bool(s.get("board_mac")) for s in (u.get("slots") or []))
        has_act = bool(act.get("has_activity") or is_playing)
        has_stream = bool(act.get("has_stream") or is_playing)
        has_tools = bool(act.get("has_tools"))

        if mode == "active_today" and not has_act:
            continue
        if mode == "stream_youtube" and not has_stream:
            continue
        if mode == "tools_today" and not has_tools:
            continue
        if mode == "mac_saved" and not has_mac:
            continue
        if mode == "mcp_connected" and not is_mcp:
            continue
        if mode == "mcp_disconnected" and is_mcp:
            continue

        if needle:
            slot_text = " ".join(
                f"{s.get('device_label', '')} {s.get('board_mac', '')}"
                for s in (u.get("slots") or [])
            )
            hay = f"{u.get('username', '')} {u.get('email', '')} {u.get('id', '')} {u.get('device_mac', '')} {slot_text}".lower()
            if needle not in hay:
                continue
        matched.append(u)

    if mode == "oldest":
        matched.sort(key=lambda u: int(u.get("id") or 0))
    elif mode == "newest":
        matched.sort(key=lambda u: int(u.get("id") or 0), reverse=True)
    elif mode in ("active_today", "tools_today"):
        matched.sort(
            key=lambda u: (
                0 if (u.get("is_playing") or u.get("youtube_stream")) else 1,
                -int((u.get("activity_today") or {}).get("tools_count") or 0),
                -int(u.get("id") or 0),
            )
        )
    elif mode == "mac_saved":
        matched.sort(
            key=lambda u: (
                0 if (u.get("device_mac") or any(bool(s.get("board_mac")) for s in (u.get("slots") or []))) else 1,
                0 if (u.get("is_playing") or u.get("youtube_stream")) else 1,
                -int(u.get("id") or 0),
            )
        )
    else:
        matched.sort(
            key=lambda u: (
                0 if (u.get("is_playing") or u.get("youtube_stream")) else 1,
                0 if (u.get("activity_today") or {}).get("has_activity") else 1,
                0 if (u.get("mcp_status") or {}).get("connected") else 1,
                -int(u.get("id") or 0),
            )
        )

    total = len(matched)
    total_pages = max(1, (total + safe_per_page - 1) // safe_per_page)
    safe_page = max(1, min(int(page or 1), total_pages))
    start = (safe_page - 1) * safe_per_page
    end = start + safe_per_page
    return {
        "items": matched[start:end],
        "total": total,
        "page": safe_page,
        "per_page": safe_per_page,
        "total_pages": total_pages,
        "start_idx": start + 1 if total > 0 else 0,
        "end_idx": min(end, total),
    }


def _compact_activity_monitor_data(
    monitor_data: Dict[str, Any],
    *,
    display_limit: int = 50,
    summary_limit: int = 20,
) -> Dict[str, Any]:
    """Keep all aggregate counts/rankings exact while capping rendered log rows so HTML stays fast."""
    safe_limit = max(10, min(int(display_limit or 50), 200))
    safe_sum_limit = max(5, min(int(summary_limit or 20), 50))

    raw_timeline = list(monitor_data.get("timeline") or [])
    raw_summaries = list(monitor_data.get("user_summaries") or [])
    totals = dict(monitor_data.get("totals") or {})
    totals["total_activities"] = totals.get("total_activities", len(raw_timeline))
    totals["displayed_activities"] = min(len(raw_timeline), safe_limit)
    totals["timeline_truncated"] = len(raw_timeline) > safe_limit
    totals["user_summaries_total"] = len(raw_summaries)
    totals["displayed_user_summaries"] = min(len(raw_summaries), safe_sum_limit)

    trimmed_timeline = []
    for item in raw_timeline[:safe_limit]:
        row = dict(item)
        if row.get("user_message") and len(str(row["user_message"])) > 280:
            row["user_message"] = str(row["user_message"])[:280] + "…"
        if row.get("xiaozhi_answer") and len(str(row["xiaozhi_answer"])) > 280:
            row["xiaozhi_answer"] = str(row["xiaozhi_answer"])[:280] + "…"
        trimmed_timeline.append(row)

    return {
        **monitor_data,
        "totals": totals,
        "timeline": trimmed_timeline,
        "user_summaries": raw_summaries[:safe_sum_limit],
        "display_limit": safe_limit,
    }


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(
    request: Request,
    page: int = 1,
    per_page: int = 25,
    q: str = "",
    filter: str = "all",
):
    admin = require_admin(request)
    snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot)
    all_users = snapshot["users"]
    mac_count = sum(
        1 for u in all_users
        if u.get("device_mac") or any(bool(s.get("board_mac")) for s in (u.get("slots") or []))
    )
    paged = _filter_sort_slice_users(
        all_users,
        page=page,
        per_page=per_page,
        q=q,
        filter_mode=filter,
    )

    return render(
        request,
        "admin.html",
        {
            "user": admin,
            "managed_users": paged["items"],
            "all_users_count": len(all_users),
            "mac_count": mac_count,
            "user_page": paged["page"],
            "user_per_page": paged["per_page"],
            "user_total_matched": paged["total"],
            "user_total_pages": paged["total_pages"],
            "user_start_idx": paged["start_idx"],
            "user_end_idx": paged["end_idx"],
            "selected_q": q.strip(),
            "selected_filter": (filter or "all").strip().lower(),
            "totals": snapshot["totals"],
            "active_streams": (snapshot["active_streams"] or [])[:20],
            "total_active_streams": snapshot["total_active_streams"],
            "csrf_token": make_csrf_token(admin),
            "message": request.query_params.get("message", ""),
            "active_page": "admin",
        },
    )


@router.post("/admin/users/{target_user_id}/limits")
async def admin_set_limits(
    request: Request,
    target_user_id: int,
    max_materials: str = Form(""),
    max_words_per_material: str = Form(""),
    max_live_apis: str = Form(""),
    max_relay_rooms: str = Form(""),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)
    try:
        store.set_user_limits(
            target_user_id,
            max_materials=max_materials,
            max_words_per_material=max_words_per_material,
            max_live_apis=max_live_apis,
            max_relay_rooms=max_relay_rooms,
        )
        invalidate_admin_snapshot_cache()
        return redirect_with_message("/admin", "Batas user berhasil diperbarui.")
    except ValueError as exc:
        return redirect_with_message("/admin", f"Gagal: {exc}")


@router.post("/admin/users/{target_user_id}/feature")
async def admin_toggle_feature(
    request: Request,
    target_user_id: int,
    feature: str = Form(...),
    enabled: str = Form("true"),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)
    store = get_store()
    is_enabled = enabled.lower() in {"true", "1", "on"}
    try:
        store.set_user_feature(target_user_id, feature, is_enabled)
        # If admin disables youtube_music, immediately abort active playback for this user
        if feature == "youtube_music" and not is_enabled:
            stopped = playback_tracker.stop_user_playback(target_user_id)
            if stopped:
                logger.info(f"Active YouTube playback stopped for user {target_user_id} due to feature disable.")
        # Broadcast updated user list to all connected admin WebSocket clients
        await broadcast_admin_users_update()
        return {"success": True, "feature": feature, "enabled": is_enabled}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/admin/users/{target_user_id}/unlock-trial")
async def admin_unlock_trial(
    request: Request,
    target_user_id: int,
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)
    req_id = f"req_unlock_{secrets.token_hex(6)}"
    store = get_store()

    features = store.get_feature_settings(target_user_id) if hasattr(store, "get_feature_settings") else {}
    if not features.get("is_trial"):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "request_id": req_id,
                "message": "Pengguna bukan user trial atau sudah aktif permanen."
            }
        )

    store.unlock_trial_user(target_user_id, admin_id=admin.get("id"))
    logger.info(f"[{req_id}] Admin '{admin.get('username')}' membuka trial untuk user ID {target_user_id} menjadi aktif reguler permanen.")

    try:
        await broadcast_admin_users_update()
    except Exception:
        pass

    return {
        "success": True,
        "request_id": req_id,
        "user_id": target_user_id,
        "message": f"Trial YouTube untuk user ID {target_user_id} berhasil dibuka. Fitur YouTube kini aktif permanen!"
    }


def _snapshot_digest(snapshot: Dict[str, Any]) -> str:
    raw = json.dumps(snapshot, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha1(raw, usedforsecurity=False).hexdigest()


@router.get("/admin/api/users-data")
async def admin_api_users_data(request: Request, compact: bool = False):
    """REST endpoint for admin user data snapshot (supports compact=1 for lightweight polling)."""
    require_admin(request)
    snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot)
    data = build_compact_admin_payload(snapshot) if compact else snapshot
    return {"success": True, **data}


@router.websocket("/ws/admin/users")
async def admin_users_websocket(websocket: WebSocket):
    """Real-time WebSocket connection for compact Admin User List & YouTube Music sync."""
    if not _is_same_origin_ws(websocket):
        await websocket.close(code=1008)
        return
    user = get_current_user(websocket)
    if not user or user.get("role") != "admin":
        await websocket.close(code=1008)
        return

    await websocket.accept()
    _admin_ws_clients.add(websocket)
    try:
        snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot)
        payload = build_compact_admin_payload(snapshot)
        last_digest = _snapshot_digest(payload)
        await websocket.send_json({"type": "init", "data": payload})

        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=12.0)
                if msg == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg == "refresh":
                    snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot, force=True)
                    payload = build_compact_admin_payload(snapshot)
                    last_digest = _snapshot_digest(payload)
                    await websocket.send_json({"type": "update", "data": payload})
            except asyncio.TimeoutError:
                snapshot = await asyncio.to_thread(get_admin_dashboard_snapshot)
                payload = build_compact_admin_payload(snapshot)
                cur_digest = _snapshot_digest(payload)
                if cur_digest != last_digest:
                    last_digest = cur_digest
                    await websocket.send_json({"type": "tick", "data": payload})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _admin_ws_clients.discard(websocket)


def _filter_paginate_mcp_connections(
    connections: list[dict[str, Any]],
    *,
    page: int = 1,
    per_page: int = 15,
    q: str = "",
    status: str = "all",
) -> Dict[str, Any]:
    """Filter and paginate MCP monitor rows so /admin/mcp-monitor stays fast (default 15/page)."""
    safe_per_page = max(10, min(int(per_page or 15), 50))
    needle = (q or "").strip().lower()
    st = (status or "all").strip().lower()

    matched: list[dict[str, Any]] = []
    for c in connections:
        is_conn = bool(c.get("connected"))
        is_run = bool(c.get("bridge_running"))
        is_blk = bool(c.get("mcp_blocked"))
        msg = str(c.get("message") or "")
        is_err = (not is_conn) and ("error" in msg.lower())

        if st == "connected" and not is_conn:
            continue
        if st == "connecting" and (is_conn or not is_run):
            continue
        if st == "offline" and (is_conn or is_run):
            continue
        if st == "blocked" and not is_blk:
            continue
        if st == "error" and not is_err:
            continue

        if needle:
            hay = f"{c.get('username', '')} {c.get('user_id', '')} {c.get('request_id', '')} {msg}".lower()
            if needle not in hay:
                continue
        matched.append(c)

    total = len(matched)
    total_pages = max(1, (total + safe_per_page - 1) // safe_per_page)
    safe_page = max(1, min(int(page or 1), total_pages))
    start = (safe_page - 1) * safe_per_page
    end = start + safe_per_page
    return {
        "items": matched[start:end],
        "total": total,
        "page": safe_page,
        "per_page": safe_per_page,
        "total_pages": total_pages,
        "start_idx": start + 1 if total > 0 else 0,
        "end_idx": min(end, total),
    }


@router.get("/admin/mcp-monitor", response_class=HTMLResponse)
async def admin_mcp_monitor(
    request: Request,
    page: int = 1,
    per_page: int = 15,
    q: str = "",
    status: str = "all",
):
    admin = require_admin(request)
    store = get_store()
    csrf_token = make_csrf_token(admin)

    with mcp_state_lock:
        all_states = {uid: dict(state) for uid, state in mcp_connection_states.items()}

    managed_users = store.list_admin_manageable_users()
    user_lookup = {int(u["id"]): u for u in managed_users}

    # Get MCP settings for all users
    mcp_settings = store.get_all_mcp_settings_for_admin()
    blocked_lookup = {int(s["user_id"]): bool(s["mcp_blocked"]) for s in mcp_settings}

    connections = []
    for uid, state in all_states.items():
        user_info = user_lookup.get(uid, {})
        task = mcp_bridge_tasks.get(uid)
        connections.append({
            "user_id": uid,
            "username": user_info.get("username", f"user-{uid}"),
            "connected": state.get("connected", False),
            "message": state.get("message", ""),
            "request_id": state.get("request_id", ""),
            "updated_at": state.get("updated_at", ""),
            "bridge_running": task is not None and not task.done() if task else False,
            "mcp_blocked": blocked_lookup.get(uid, False),
        })

    stored_tokens = store.list_xiaozhi_tokens()
    stored_user_ids = {int(t["user_id"]) for t in stored_tokens}
    active_user_ids = {c["user_id"] for c in connections}
    for uid in stored_user_ids - active_user_ids:
        user_info = user_lookup.get(uid, {})
        connections.append({
            "user_id": uid,
            "username": user_info.get("username", f"user-{uid}"),
            "connected": False,
            "message": "Tidak aktif",
            "request_id": "",
            "updated_at": "",
            "bridge_running": False,
            "mcp_blocked": blocked_lookup.get(uid, False),
        })

    connections.sort(key=lambda c: (not c["connected"], str(c["username"] or "").lower()))
    total_all = len(connections)
    total_active = sum(1 for c in connections if c["connected"])
    total_stored = len(stored_tokens)
    total_errors = sum(1 for c in connections if not c["connected"] and "error" in str(c.get("message", "")).lower())
    total_blocked = sum(1 for c in connections if c["mcp_blocked"])
    total_offline = sum(1 for c in connections if not c["connected"] and not c["bridge_running"])

    paged = _filter_paginate_mcp_connections(
        connections,
        page=page,
        per_page=per_page,
        q=q,
        status=status,
    )

    return render(
        request,
        "admin_mcp.html",
        {
            "user": admin,
            "csrf_token": csrf_token,
            "connections": paged["items"],
            "total_all": total_all,
            "total_active": total_active,
            "total_stored": total_stored,
            "total_errors": total_errors,
            "total_blocked": total_blocked,
            "total_offline": total_offline,
            "total_matched": paged["total"],
            "current_page": paged["page"],
            "per_page": paged["per_page"],
            "total_pages": paged["total_pages"],
            "start_idx": paged["start_idx"],
            "end_idx": paged["end_idx"],
            "search_q": (q or "").strip(),
            "status_filter": (status or "all").strip().lower(),
            "message": request.query_params.get("message", ""),
            "active_page": "admin_mcp",
        },
    )


# ── Activity & Music Monitor (Detail Harian) ───────────────────────────────

@router.get("/admin/activity-monitor", response_class=HTMLResponse)
async def admin_activity_monitor_page(
    request: Request,
    date: str = "",
    user_id: Optional[str] = None,
    type: str = "all",
    q: str = "",
    status: str = "all",
    range: str = "1d",
    tool: str = "",
    limit: int = 50,
):
    """Halaman monitor harian & mingguan: ringkasan angka akurat + log terbatas agar cepat & tidak freeze."""
    admin = require_admin(request)
    store = get_store()
    safe_limit = max(10, min(int(limit or 50), 200))

    clean_uid: Optional[int] = None
    if user_id:
        uid_str = str(user_id).strip()
        if uid_str.isdigit():
            clean_uid = int(uid_str)

    wib = timezone(timedelta(hours=7))
    now_wib = datetime.now(wib)
    clean_date = date.strip() if date and re.match(r"^\d{4}-\d{2}-\d{2}$", date.strip()) else now_wib.strftime("%Y-%m-%d")

    raw_monitor = await asyncio.to_thread(
        store.get_daily_activity_monitor,
        target_date=clean_date,
        owner_id=clean_uid,
        activity_type=type,
        search_query=q,
        status_filter=status,
        range_filter=range,
        tool_filter=tool,
    )
    monitor_data = _compact_activity_monitor_data(raw_monitor, display_limit=safe_limit, summary_limit=20)

    return render(
        request,
        "admin/activity_monitor.html",
        {
            "user": admin,
            "csrf_token": make_csrf_token(admin),
            "target_date": clean_date,
            "today_date": now_wib.strftime("%Y-%m-%d"),
            "selected_user_id": clean_uid,
            "selected_type": type,
            "search_query": q,
            "selected_status": status,
            "selected_range": range,
            "selected_tool": tool,
            "selected_limit": safe_limit,
            "monitor": monitor_data,
            "active_page": "admin_activity_monitor",
            "page": "admin_activity_monitor",
            "message": request.query_params.get("message", ""),
        },
    )


@router.get("/admin/api/activity-monitor")
async def admin_api_activity_monitor(
    request: Request,
    date: str = "",
    user_id: Optional[str] = None,
    type: str = "all",
    q: str = "",
    status: str = "all",
    range: str = "1d",
    tool: str = "",
    limit: int = 50,
):
    """Endpoint API JSON untuk filter interaktif & live polling monitor aktivitas (ringan)."""
    require_admin(request)
    store = get_store()
    safe_limit = max(10, min(int(limit or 50), 200))

    clean_uid: Optional[int] = None
    if user_id:
        uid_str = str(user_id).strip()
        if uid_str.isdigit():
            clean_uid = int(uid_str)

    wib = timezone(timedelta(hours=7))
    now_wib = datetime.now(wib)
    clean_date = date.strip() if date and re.match(r"^\d{4}-\d{2}-\d{2}$", date.strip()) else now_wib.strftime("%Y-%m-%d")

    raw_monitor = await asyncio.to_thread(
        store.get_daily_activity_monitor,
        target_date=clean_date,
        owner_id=clean_uid,
        activity_type=type,
        search_query=q,
        status_filter=status,
        range_filter=range,
        tool_filter=tool,
    )
    monitor_data = _compact_activity_monitor_data(raw_monitor, display_limit=safe_limit, summary_limit=20)

    return {
        "success": True,
        "data": monitor_data,
        "filters": {
            "date": clean_date,
            "user_id": clean_uid,
            "type": type,
            "q": q,
            "status": status,
            "range": range,
            "tool": tool,
            "limit": safe_limit,
        }
    }


# ── YouTube Active Playback Monitor ─────────────────────────────────────

@router.get("/admin/api/youtube/active-streams")
async def admin_api_youtube_active_streams(request: Request):
    require_admin(request)
    streams = playback_tracker.get_active_sessions()
    return {
        "success": True,
        "total_active": len(streams),
        "streams": streams,
    }


@router.post("/admin/api/youtube/stop/{session_id}")
async def admin_api_youtube_stop(request: Request, session_id: str, csrf_token: str = Form(...)):
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)
    stopped = playback_tracker.stop_session(session_id)
    return {
        "success": stopped,
        "message": "Pemutaran berhasil dihentikan." if stopped else "Sesi pemutaran tidak ditemukan atau sudah selesai.",
    }


# ── MCP Tool Toggles ─────────────────────────────────────────────────────

@router.post("/admin/api/mcp/tools/{target_user_id}/toggle")
async def admin_api_mcp_tool_toggle(
    request: Request,
    target_user_id: int,
    tool_name: str = Form(...),
    enabled: str = Form("true"),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    is_enabled = enabled.lower() in {"true", "1", "on"}
    store.set_mcp_tool_toggle(target_user_id, tool_name, is_enabled)
    if tool_name in {"play_youtube_song", "play_playlist_song"} and not is_enabled:
        playback_tracker.stop_user_playback(target_user_id)
    await broadcast_admin_users_update()
    signal_mcp_reload()
    return {"success": True, "tool": tool_name, "enabled": is_enabled}


# ── User Analytics ─────────────────────────────────────────────────────────

@router.get("/admin/analytics", response_class=HTMLResponse)
async def admin_analytics(request: Request):
    admin = require_admin(request)
    store = get_store()

    managed_users = store.list_admin_manageable_users()
    total_users = len(managed_users)
    total_materials = sum(u["usage"]["materials"] for u in managed_users)
    total_apis = sum(u["usage"]["live_apis"] for u in managed_users)
    total_relays = sum(u["usage"]["relay_rooms"] for u in managed_users)

    # Per-user stats
    user_stats = []
    for u in managed_users:
        user_stats.append({
            "id": u["id"],
            "username": u["username"],
            "materials": u["usage"]["materials"],
            "apis": u["usage"]["live_apis"],
            "relays": u["usage"]["relay_rooms"],
            "mcp_status": u.get("mcp_status", {}).get("connected", False),
        })

    return render(
        request,
        "admin_analytics.html",
        {
            "user": admin,
            "total_users": total_users,
            "total_materials": total_materials,
            "total_apis": total_apis,
            "total_relays": total_relays,
            "user_stats": user_stats,
            "active_page": "admin_analytics",
        },
    )


@router.get("/admin/api/analytics")
async def admin_api_analytics(request: Request):
    admin = require_admin(request)
    store = get_store()

    managed_users = store.list_admin_manageable_users()
    return {
        "success": True,
        "analytics": {
            "total_users": len(managed_users),
            "total_materials": sum(u["usage"]["materials"] for u in managed_users),
            "total_apis": sum(u["usage"]["live_apis"] for u in managed_users),
            "total_relays": sum(u["usage"]["relay_rooms"] for u in managed_users),
            "users": [
                {
                    "id": u["id"],
                    "username": u["username"],
                    "usage": u["usage"],
                    "mcp_connected": u.get("mcp_status", {}).get("connected", False),
                }
                for u in managed_users
            ],
        },
    }


# ── Broadcast ──────────────────────────────────────────────────────────────

@router.post("/admin/broadcast")
async def admin_broadcast(
    request: Request,
    message: str = Form(...),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    if not message.strip():
        return redirect_with_message("/admin", "Pesan tidak boleh kosong.")

    # Store broadcast message
    managed_users = store.list_admin_manageable_users()
    sent_count = 0
    for u in managed_users:
        try:
            store.add_chat_history(
                u["id"],
                source="broadcast",
                tool_name="admin_broadcast",
                user_message="",
                xiaozhi_answer=f"[Broadcast dari Admin] {message}",
            )
            sent_count += 1
        except Exception:
            pass

    return redirect_with_message("/admin", f"Pesan broadcast terkirim ke {sent_count} user.")


@router.get("/admin/api/broadcast")
async def admin_api_broadcast_status(request: Request):
    admin = require_admin(request)
    store = get_store()

    # Get recent broadcasts
    managed_users = store.list_admin_manageable_users()
    return {
        "success": True,
        "total_users": len(managed_users),
        "message": "Gunakan POST /admin/broadcast untuk mengirim pesan.",
    }


# ── PDF Upload ─────────────────────────────────────────────────────────────

@router.post("/admin/upload-pdf")
async def admin_upload_pdf(
    request: Request,
    title: str = Form(...),
    category: str = Form(...),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    try:
        form = await request.form()
        pdf_file = form.get("pdf_file")
        if not pdf_file:
            return redirect_with_message("/dashboard", "File PDF tidak ditemukan.")

        pdf_bytes = await pdf_file.read()

        from xiaozhi.services.pdf_service import create_material_from_pdf
        result = create_material_from_pdf(pdf_bytes, title, category, admin["id"])

        if not result["success"]:
            return redirect_with_message("/dashboard", f"Gagal: {result['error']}")

        store.add_material(
            admin["id"],
            result["title"],
            result["category"],
            result["content"],
            f"PDF: {result['pages']} halaman",
        )
        signal_mcp_reload()
        return redirect_with_message("/dashboard", f"PDF berhasil diupload ({result['pages']} halaman).")
    except Exception as e:
        return redirect_with_message("/dashboard", f"Gagal upload PDF: {str(e)[:100]}")


# ── URL Scraper ────────────────────────────────────────────────────────────

@router.post("/admin/scrape-url")
async def admin_scrape_url(
    request: Request,
    url: str = Form(...),
    title: str = Form(""),
    category: str = Form(""),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    try:
        from xiaozhi.services.scraper_service import create_material_from_url
        result = create_material_from_url(url, title, category)

        if not result["success"]:
            return redirect_with_message("/dashboard", f"Gagal: {result['error']}")

        store.add_material(
            admin["id"],
            result["title"],
            result.get("category", "Materi Perkuliahan"),
            result["content"],
            f"URL: {url}",
        )
        signal_mcp_reload()
        return redirect_with_message("/dashboard", f"URL berhasil di-scrape: {result['title'][:50]}")
    except Exception as e:
        return redirect_with_message("/dashboard", f"Gagal scrape URL: {str(e)[:100]}")


@router.get("/api/v1/admin/users")
async def api_v1_admin_users(request: Request):
    """API endpoint for mobile app: get manageable users with real-time status."""
    admin = require_admin(request)
    store = get_store()
    users = store.list_admin_manageable_users(admin["username"])
    return {
        "success": True,
        "users": users,
        "total": len(users),
        "message": "Daftar pengguna berhasil dimuat."
    }


@router.get("/admin/api/logs/authorize", include_in_schema=False, status_code=204)
def admin_api_logs_authorize(request: Request):
    require_admin(request)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/admin/api/logs/stream")
async def admin_api_logs_stream(request: Request):
    """Real-time SSE event stream for live admin console and MCP logging."""
    require_admin(request)
    from xiaozhi.services.sse_service import stream_admin_logs
    return StreamingResponse(
        stream_admin_logs(request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "private, no-store, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )




# ── Announcement Management (Notifikasi Overlay) ──────────────────────────

@router.get("/admin/announcement", response_class=HTMLResponse)
async def admin_announcement_page(request: Request):
    """Admin page to view, edit, update, or delete system announcement overlay."""
    admin = require_admin(request)
    from xiaozhi.services.announcement_service import get_announcement
    announcement_data = get_announcement()
    return render(
        request,
        "admin/announcement.html",
        {
            "user": admin,
            "announcement": announcement_data,
            "csrf_token": make_csrf_token(admin),
            "message": request.query_params.get("message", ""),
            "active_page": "admin_announcement",
            "page": "admin_announcement",
        },
    )


@router.post("/admin/announcement/save")
async def admin_announcement_save(
    request: Request,
    title: str = Form(""),
    content: str = Form(""),
    category: str = Form("info"),
    is_active: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    """Save or update system announcement."""
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)

    from xiaozhi.services.announcement_service import save_announcement

    active_bool = bool(is_active and str(is_active).lower() in ("true", "1", "on", "yes"))
    if not title.strip() and not content.strip() and active_bool:
        return redirect_with_message("/admin/announcement", "Judul atau isi pengumuman tidak boleh kosong jika diaktifkan.")

    save_announcement(
        title=title,
        content=content,
        category=category,
        is_active=active_bool,
        updated_by=admin.get("username", "admin"),
    )
    return redirect_with_message("/admin/announcement", "Pengumuman berhasil diperbarui dan disimpan.")


@router.post("/admin/announcement/delete")
async def admin_announcement_delete(
    request: Request,
    csrf_token: str = Form(...),
):
    """Clear announcement content and set active to False."""
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)

    from xiaozhi.services.announcement_service import delete_announcement
    delete_announcement(updated_by=admin.get("username", "admin"))
    return redirect_with_message("/admin/announcement", "Pengumuman berhasil dihapus dan dinonaktifkan.")


@router.get("/api/v1/announcement/active")
async def api_get_active_announcement():
    """Public/Client API to check active announcement."""
    from xiaozhi.services.announcement_service import get_active_announcement
    ann = get_active_announcement()
    if ann:
        # Expose only the fields the client renders; never leak the internal admin
        # username, record id, or audit timestamps to anonymous callers.
        return {
            "success": True,
            "active": True,
            "data": {
                "title": ann.get("title", ""),
                "content": ann.get("content", ""),
                "category": ann.get("category", "info"),
                "updated_at": ann.get("updated_at"),
            },
        }
    return {"success": True, "active": False, "data": None}


# ── Akses Plus Management (Multi-Slot & Playlist Quotas) ───────────────────

@router.get("/admin/access-plus", response_class=HTMLResponse)
async def admin_access_plus_page(
    request: Request,
    page: int = 1,
    per_page: int = 25,
    q: str = "",
    filter: str = "all",
):
    """Admin dashboard page to monitor and restrict user MCP multi-slots and playlist quotas (server-paged)."""
    admin = require_admin(request)
    store = get_store()
    overview = await asyncio.to_thread(store.list_access_plus_overview) if hasattr(store, "list_access_plus_overview") else []

    total_users = len(overview)
    multislot_users_count = sum(1 for u in overview if u.get("has_multislot"))
    playlist_users_count = sum(1 for u in overview if u.get("playlist", {}).get("has_playlist"))
    restricted_users_count = sum(1 for u in overview if u.get("is_restricted"))

    needle = (q or "").strip().lower()
    mode = (filter or "all").strip().lower()
    filtered = []
    for u in overview:
        if mode == "multislot" and not u.get("has_multislot"):
            continue
        if mode == "playlist" and not u.get("playlist", {}).get("has_playlist"):
            continue
        if mode == "restricted" and not u.get("is_restricted"):
            continue
        if mode == "free" and u.get("is_restricted"):
            continue
        if needle:
            hay = f"{u.get('username', '')} {u.get('email', '')} {u.get('user_id', '')}".lower()
            if needle not in hay:
                continue
        filtered.append(u)

    safe_per_page = max(10, min(int(per_page or 25), 50))
    total_matched = len(filtered)
    total_pages = max(1, (total_matched + safe_per_page - 1) // safe_per_page)
    safe_page = max(1, min(int(page or 1), total_pages))
    start = (safe_page - 1) * safe_per_page
    end = start + safe_per_page

    csrf_token = make_csrf_token(admin)
    return render(
        request,
        "admin/access_plus.html",
        {
            "user": admin,
            "page": "admin_access_plus",
            "active_page": "access_plus",
            "overview": filtered[start:end],
            "total_users": total_users,
            "total_matched": total_matched,
            "current_page": safe_page,
            "per_page": safe_per_page,
            "total_pages": total_pages,
            "start_idx": start + 1 if total_matched > 0 else 0,
            "end_idx": min(end, total_matched),
            "search_q": (q or "").strip(),
            "filter_mode": mode,
            "multislot_users_count": multislot_users_count,
            "playlist_users_count": playlist_users_count,
            "restricted_users_count": restricted_users_count,
            "csrf_token": csrf_token,
        },
    )


@router.get("/admin/api/access-plus/users")
async def admin_api_access_plus_users(request: Request):
    """API endpoint to get real-time Access Plus status of all users."""
    require_admin(request)
    store = get_store()
    overview = await asyncio.to_thread(store.list_access_plus_overview) if hasattr(store, "list_access_plus_overview") else []
    return {"success": True, "users": overview}


@router.post("/admin/api/access-plus/set-slots/{target_user_id}")
async def admin_api_access_plus_set_slots(
    request: Request,
    target_user_id: int,
    allowed: str = Form("true"),
    csrf_token: str = Form(...),
):
    """Restrict or allow multi-slot MCP access for a user."""
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    is_allowed = allowed.lower() in ("true", "1", "yes", "on")
    cfg = await asyncio.to_thread(store.set_user_access_plus, target_user_id, mcp_multislot_allowed=is_allowed)

    # When restricting to 1 slot: disconnect any running tasks for slot 2 and slot 3
    if not is_allowed:
        for s in (2, 3):
            task = mcp_bridge_tasks.pop(f"{target_user_id}:{s}", None)
            if task and not task.done():
                task.cancel()
            set_mcp_connection_state(target_user_id, "", connected=False, message="Dinonaktifkan oleh Admin (Akses Plus)", slot=s)

    signal_mcp_reload()

    msg = f"Akses Multi-Slot untuk user {target_user_id} telah " + (
        "dibuka (diizinkan hingga 3 slot)." if is_allowed else "dibatasi (hanya diizinkan 1 slot). Slot 2 & 3 dinonaktifkan."
    )
    return {"success": True, "message": msg, "config": cfg}


@router.post("/admin/api/access-plus/set-playlist-quota/{target_user_id}")
async def admin_api_access_plus_set_playlist_quota(
    request: Request,
    target_user_id: int,
    enabled: str = Form("false"),
    max_tracks: int = Form(15),
    csrf_token: str = Form(...),
):
    """Enable or disable playlist quota restriction for a user."""
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    is_enabled = enabled.lower() in ("true", "1", "yes", "on")
    quota_limit = max(1, int(max_tracks or 15))

    cfg = await asyncio.to_thread(store.set_user_access_plus, target_user_id, playlist_quota_enabled=is_enabled, max_playlist_tracks=quota_limit)

    msg = f"Kuota playlist user {target_user_id} telah " + (
        f"dibatasi maksimal {quota_limit} lagu aktif (kelebihan lagu dinonaktifkan)."
        if is_enabled
        else "dibebaskan tanpa batas kuota (semua lagu diaktifkan)."
    )
    return {"success": True, "message": msg, "config": cfg}


@router.post("/admin/api/access-plus/toggle-slot/{target_user_id}/{slot_number}")
async def admin_api_access_plus_toggle_slot(
    request: Request,
    target_user_id: int,
    slot_number: int,
    is_active: str = Form("true"),
    csrf_token: str = Form(...),
):
    """Toggle individual slot active/disabled state."""
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    active_bool = is_active.lower() in ("true", "1", "yes", "on")
    if slot_number not in (1, 2, 3):
        raise HTTPException(status_code=400, detail="Nomor slot harus bernilai 1 sampai 3.")
    if active_bool and slot_number > 1:
        plus_cfg = await asyncio.to_thread(store.get_user_access_plus, target_user_id)
        if not plus_cfg["mcp_multislot_allowed"]:
            raise HTTPException(status_code=403, detail="Buka akses multi-slot sebelum mengaktifkan slot tambahan.")
    if not await asyncio.to_thread(store.set_user_slot_active, target_user_id, slot_number, active_bool):
        raise HTTPException(status_code=404, detail="Slot MCP belum tersimpan.")

    if not active_bool:
        task = mcp_bridge_tasks.pop(f"{target_user_id}:{slot_number}", None)
        if task and not task.done():
            task.cancel()
        set_mcp_connection_state(target_user_id, "", connected=False, message="Dinonaktifkan oleh Admin (Akses Plus)", slot=slot_number)
    signal_mcp_reload()

    return {
        "success": True,
        "message": f"Slot {slot_number} user {target_user_id} berhasil " + ("diaktifkan." if active_bool else "dinonaktifkan."),
    }


@router.get("/admin/api/access-plus/user-playlist/{target_user_id}")
async def admin_api_access_plus_user_playlist(request: Request, target_user_id: int):
    """Get all playlist tracks and Access Plus quota configuration for a user."""
    require_admin(request)
    store = get_store()
    tracks = await asyncio.to_thread(store.get_user_playlist, target_user_id) if hasattr(store, "get_user_playlist") else []
    plus_cfg = await asyncio.to_thread(store.get_user_access_plus, target_user_id) if hasattr(store, "get_user_access_plus") else {}
    return {"success": True, "tracks": tracks, "config": plus_cfg}


@router.post("/admin/api/access-plus/toggle-track/{target_user_id}/{track_id}")
async def admin_api_access_plus_toggle_track(
    request: Request,
    target_user_id: int,
    track_id: int,
    is_active: str = Form("true"),
    csrf_token: str = Form(...),
):
    """Toggle individual playlist track active/disabled state without deleting it."""
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    active_bool = is_active.lower() in ("true", "1", "yes", "on")
    updated = await asyncio.to_thread(store.set_user_playlist_track_active, target_user_id, track_id, active_bool)
    return {
        "success": updated,
        "message": f"Status lagu berhasil " + ("diaktifkan." if active_bool else "dinonaktifkan (Paket Plus)."),
    }


# ============================================================================
# CHAT MEMORY MANAGEMENT & COMPACTION APIS (Non-Generic, Lightweight on VPS)
# ============================================================================


from xiaozhi.routers.admin_chat_memory import (
    admin_api_chat_memory_stats as admin_api_chat_memory_stats,
    admin_api_chat_memory_compact as admin_api_chat_memory_compact,
    admin_api_chat_memory_clear_slot as admin_api_chat_memory_clear_slot,
    admin_api_chat_memory_payload as admin_api_chat_memory_payload,
    router as chat_memory_router,
)

router.include_router(chat_memory_router)

from xiaozhi.routers.admin_mcp import (
    admin_api_mcp_connections as admin_api_mcp_connections,
    admin_api_mcp_disconnect as admin_api_mcp_disconnect,
    admin_api_mcp_reconnect as admin_api_mcp_reconnect,
    admin_api_mcp_health as admin_api_mcp_health,
    admin_api_mcp_block as admin_api_mcp_block,
    admin_api_mcp_unblock as admin_api_mcp_unblock,
    admin_api_mcp_settings as admin_api_mcp_settings,
    admin_api_mcp_tools as admin_api_mcp_tools,
    router as mcp_admin_router,
)

router.include_router(mcp_admin_router)
