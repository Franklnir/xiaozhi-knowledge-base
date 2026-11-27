import asyncio
import logging
import re
import secrets
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, HTTPException, Request, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from xiaozhi.config import ALL_MCP_TOOLS_CATALOG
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
    cancel_mcp_bridges,
    clear_mcp_state,
    is_mcp_connected,
    mcp_bridge_tasks,
    mcp_connection_states,
    mcp_state_lock,
    mcp_status_payload,
    set_mcp_connection_state,
    signal_mcp_reload,
)

from xiaozhi.services.playback_tracker import playback_tracker

logger = logging.getLogger("xiaozhi.admin")
router = APIRouter()

# Active admin websocket connections for real-time dashboard sync
_admin_ws_clients: Set[WebSocket] = set()


def get_admin_dashboard_snapshot() -> Dict[str, Any]:
    """Generate complete real-time snapshot of users, streams, and system metrics."""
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
        "users_active_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_activity")),
        "users_tools_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_tools")),
        "users_stream_today": sum(1 for u in managed_users if u.get("activity_today", {}).get("has_stream")),
    }

    return {
        "users": managed_users,
        "active_streams": active_streams,
        "total_active_streams": len(active_streams),
        "totals": totals,
    }


async def broadcast_admin_users_update():
    """Broadcast real-time user list and playback update to all connected admin websockets."""
    if not _admin_ws_clients:
        return
    snapshot = get_admin_dashboard_snapshot()
    stale = set()
    for ws in list(_admin_ws_clients):
        try:
            await ws.send_json({"type": "update", "data": snapshot})
        except Exception:
            stale.add(ws)
    for ws in stale:
        _admin_ws_clients.discard(ws)


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    admin = require_admin(request)
    snapshot = get_admin_dashboard_snapshot()

    return render(
        request,
        "admin.html",
        {
            "user": admin,
            "managed_users": snapshot["users"],
            "totals": snapshot["totals"],
            "active_streams": snapshot["active_streams"],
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


@router.get("/admin/api/users-data")
async def admin_api_users_data(request: Request):
    """REST endpoint for admin user data snapshot (used for initial load and fallback)."""
    require_admin(request)
    snapshot = get_admin_dashboard_snapshot()
    return {"success": True, **snapshot}


@router.websocket("/ws/admin/users")
async def admin_users_websocket(websocket: WebSocket):
    """Real-time WebSocket connection for live Admin User List & YouTube Music sync."""
    user = get_current_user(websocket)
    if not user or user.get("role") != "admin":
        await websocket.close(code=1008)
        return

    await websocket.accept()
    _admin_ws_clients.add(websocket)
    try:
        # Send initial snapshot immediately upon connection
        snapshot = get_admin_dashboard_snapshot()
        await websocket.send_json({"type": "init", "data": snapshot})

        while True:
            try:
                # Wait for any client ping or message; tick every 2.5s to keep active stream timers fresh
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=2.5)
                if msg == "ping":
                    await websocket.send_json({"type": "pong"})
                elif msg == "refresh":
                    snapshot = get_admin_dashboard_snapshot()
                    await websocket.send_json({"type": "update", "data": snapshot})
            except asyncio.TimeoutError:
                snapshot = get_admin_dashboard_snapshot()
                await websocket.send_json({"type": "tick", "data": snapshot})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _admin_ws_clients.discard(websocket)


@router.get("/admin/mcp-monitor", response_class=HTMLResponse)
async def admin_mcp_monitor(request: Request):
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

    connections.sort(key=lambda c: (not c["connected"], c["username"]))
    total_active = sum(1 for c in connections if c["connected"])
    total_stored = len(stored_tokens)
    total_errors = sum(1 for c in connections if not c["connected"] and "Error" in c.get("message", ""))

    return render(
        request,
        "admin_mcp.html",
        {
            "user": admin,
            "csrf_token": csrf_token,
            "connections": connections,
            "total_active": total_active,
            "total_stored": total_stored,
            "total_errors": total_errors,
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
):
    """Halaman monitor harian & mingguan: panggilan tools lengkap status sukses/gagal, ranking tools 1 minggu, dan aktivitas musik YouTube per user."""
    admin = require_admin(request)
    store = get_store()

    clean_uid: Optional[int] = None
    if user_id:
        uid_str = str(user_id).strip()
        if uid_str.isdigit():
            clean_uid = int(uid_str)

    wib = timezone(timedelta(hours=7))
    now_wib = datetime.now(wib)
    clean_date = date.strip() if date and re.match(r"^\d{4}-\d{2}-\d{2}$", date.strip()) else now_wib.strftime("%Y-%m-%d")

    monitor_data = store.get_daily_activity_monitor(
        target_date=clean_date,
        owner_id=clean_uid,
        activity_type=type,
        search_query=q,
        status_filter=status,
        range_filter=range,
        tool_filter=tool,
    )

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
):
    """Endpoint API JSON untuk filter interaktif & live polling monitor aktivitas."""
    require_admin(request)
    store = get_store()

    clean_uid: Optional[int] = None
    if user_id:
        uid_str = str(user_id).strip()
        if uid_str.isdigit():
            clean_uid = int(uid_str)

    wib = timezone(timedelta(hours=7))
    now_wib = datetime.now(wib)
    clean_date = date.strip() if date and re.match(r"^\d{4}-\d{2}-\d{2}$", date.strip()) else now_wib.strftime("%Y-%m-%d")

    monitor_data = store.get_daily_activity_monitor(
        target_date=clean_date,
        owner_id=clean_uid,
        activity_type=type,
        search_query=q,
        status_filter=status,
        range_filter=range,
        tool_filter=tool,
    )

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
        }
    }


@router.get("/admin/api/mcp/connections")
async def admin_api_mcp_connections(request: Request):
    admin = require_admin(request)
    store = get_store()

    with mcp_state_lock:
        all_states = {int(uid): dict(state) for uid, state in mcp_connection_states.items()}

    managed_users = store.list_admin_manageable_users()
    user_lookup = {int(u["id"]): u for u in managed_users}

    result = []
    for uid, state in all_states.items():
        user_info = user_lookup.get(uid, {})
        task = mcp_bridge_tasks.get(uid)
        result.append({
            "user_id": uid,
            "username": user_info.get("username", f"user-{uid}"),
            "connected": state.get("connected", False),
            "message": state.get("message", ""),
            "request_id": state.get("request_id", ""),
            "updated_at": state.get("updated_at", ""),
            "bridge_running": task is not None and not task.done() if task else False,
        })

    return {"success": True, "connections": result, "total_active": sum(1 for c in result if c["connected"])}


@router.post("/admin/api/mcp/disconnect/{target_user_id}")
async def admin_api_mcp_disconnect(request: Request, target_user_id: int, csrf_token: str = Form(...)):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    deleted = store.delete_xiaozhi_token(target_user_id)
    cancel_mcp_bridges(target_user_id)
    clear_mcp_state(target_user_id)
    signal_mcp_reload()

    return {"success": True, "message": f"User {target_user_id} MCP disconnected.", "deleted": deleted}


@router.post("/admin/api/mcp/reconnect/{target_user_id}")
async def admin_api_mcp_reconnect(request: Request, target_user_id: int, csrf_token: str = Form(...)):
    from xiaozhi.mcp.bridge import reset_bridge_failure

    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    token = store.get_xiaozhi_token(target_user_id)
    if not token:
        raise HTTPException(status_code=404, detail="User ini tidak memiliki MCP endpoint tersimpan.")

    token_info = store.get_xiaozhi_token_info(target_user_id)
    slot = int((token_info or {}).get("slot_number") or 1)
    task_key = f"{target_user_id}:{slot}"
    user_task = mcp_bridge_tasks.pop(task_key, None)
    if user_task and not user_task.done():
        user_task.cancel()

    reset_bridge_failure(task_key)
    token_hash = token_info.get("token_hash", "") if token_info else ""
    set_mcp_connection_state(target_user_id, token_hash, connected=False, message="Admin memaksa reconnect...", slot=slot)
    signal_mcp_reload()

    return {"success": True, "message": f"User {target_user_id} MCP reconnecting."}


@router.get("/admin/api/mcp/health")
async def admin_api_mcp_health(request: Request):
    admin = require_admin(request)
    store = get_store()

    with mcp_state_lock:
        all_states = {int(uid): dict(state) for uid, state in mcp_connection_states.items()}

    stored_tokens = store.list_xiaozhi_tokens()
    active_bridges = sum(1 for task in mcp_bridge_tasks.values() if not task.done())
    connected_count = sum(1 for s in all_states.values() if s.get("connected"))
    error_count = sum(1 for s in all_states.values() if not s.get("connected") and "Error" in s.get("message", ""))

    return {
        "success": True,
        "health": {
            "total_stored_endpoints": len(stored_tokens),
            "active_bridges": active_bridges,
            "connected": connected_count,
            "disconnected": len(all_states) - connected_count,
            "errors": error_count,
            "bridge_tasks": len(mcp_bridge_tasks),
        },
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
async def admin_api_youtube_stop(request: Request, session_id: str, csrf_token: Optional[str] = Form(None)):
    admin = require_admin(request)
    if csrf_token:
        validate_csrf(request, csrf_token, admin)
    stopped = playback_tracker.stop_session(session_id)
    return {
        "success": stopped,
        "message": "Pemutaran berhasil dihentikan." if stopped else "Sesi pemutaran tidak ditemukan atau sudah selesai.",
    }


# ── MCP Block/Unblock ────────────────────────────────────────────────────

@router.post("/admin/api/mcp/block/{target_user_id}")
async def admin_api_mcp_block(request: Request, target_user_id: int, csrf_token: str = Form(...), reason: str = Form("")):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    # Block the user
    store.set_mcp_blocked(target_user_id, True, reason)

    # Disconnect if currently connected
    cancel_mcp_bridges(target_user_id)
    signal_mcp_reload()

    clear_mcp_state(target_user_id)
    signal_mcp_reload()

    return {"success": True, "message": f"User {target_user_id} MCP diblokir."}


@router.post("/admin/api/mcp/unblock/{target_user_id}")
async def admin_api_mcp_unblock(request: Request, target_user_id: int, csrf_token: str = Form(...)):
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    store.set_mcp_blocked(target_user_id, False)
    signal_mcp_reload()

    return {"success": True, "message": f"User {target_user_id} MCP diaktifkan kembali."}


@router.get("/admin/api/mcp/settings")
async def admin_api_mcp_settings(request: Request):
    admin = require_admin(request)
    store = get_store()

    settings = store.get_all_mcp_settings_for_admin()
    return {"success": True, "settings": settings}


# ── MCP Tool Toggles ─────────────────────────────────────────────────────

@router.get("/admin/api/mcp/tools/{target_user_id}")
async def admin_api_mcp_tools(request: Request, target_user_id: int):
    admin = require_admin(request)
    store = get_store()

    toggles = store.get_mcp_tool_toggles(target_user_id)

    tools_with_status = []
    for tool_info in ALL_MCP_TOOLS_CATALOG:
        tool_name = tool_info["name"]
        tools_with_status.append({
            "name": tool_name,
            "title": tool_info.get("title", tool_name),
            "category": tool_info.get("category", "general"),
            "category_label": tool_info.get("category_label", "Umum"),
            "icon": tool_info.get("icon", "🔧"),
            "description": tool_info.get("description", ""),
            "enabled": toggles.get(tool_name, True),  # Default True
        })

    return {
        "success": True,
        "user_id": target_user_id,
        "tools": tools_with_status,
        "total_tools": len(tools_with_status)
    }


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
        return {"success": True, "active": True, "data": ann}
    return {"success": True, "active": False, "data": None}


# ── Akses Plus Management (Multi-Slot & Playlist Quotas) ───────────────────

@router.get("/admin/access-plus", response_class=HTMLResponse)
async def admin_access_plus_page(request: Request):
    """Admin dashboard page to monitor and restrict user MCP multi-slots and playlist quotas."""
    admin = require_admin(request)
    store = get_store()
    overview = store.list_access_plus_overview() if hasattr(store, "list_access_plus_overview") else []

    total_users = len(overview)
    multislot_users_count = sum(1 for u in overview if u.get("has_multislot"))
    playlist_users_count = sum(1 for u in overview if u.get("playlist", {}).get("has_playlist"))
    restricted_users_count = sum(1 for u in overview if u.get("is_restricted"))

    csrf_token = make_csrf_token(admin)
    return render(
        request,
        "admin/access_plus.html",
        {
            "user": admin,
            "page": "admin_access_plus",
            "active_page": "access_plus",
            "overview": overview,
            "total_users": total_users,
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
    overview = store.list_access_plus_overview() if hasattr(store, "list_access_plus_overview") else []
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
    cfg = store.set_user_access_plus(target_user_id, mcp_multislot_allowed=is_allowed)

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

    cfg = store.set_user_access_plus(target_user_id, playlist_quota_enabled=is_enabled, max_playlist_tracks=quota_limit)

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
    if active_bool and slot_number > 1 and not store.get_user_access_plus(target_user_id)["mcp_multislot_allowed"]:
        raise HTTPException(status_code=403, detail="Buka akses multi-slot sebelum mengaktifkan slot tambahan.")
    if not store.set_user_slot_active(target_user_id, slot_number, active_bool):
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
    tracks = store.get_user_playlist(target_user_id) if hasattr(store, "get_user_playlist") else []
    plus_cfg = store.get_user_access_plus(target_user_id) if hasattr(store, "get_user_access_plus") else {}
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
    updated = store.set_user_playlist_track_active(target_user_id, track_id, active_bool)
    return {
        "success": updated,
        "message": f"Status lagu berhasil " + ("diaktifkan." if active_bool else "dinonaktifkan (Paket Plus)."),
    }


# ============================================================================
# CHAT MEMORY MANAGEMENT & COMPACTION APIS (Non-Generic, Lightweight on VPS)
# ============================================================================


@router.get("/admin/api/chat-memory/stats")
async def admin_api_chat_memory_stats(
    request: Request,
    owner_id: Optional[int] = None,
):
    """
    Statistik kompresi dan penggunaan disk arsip memori percakapan.
    Ringan dan efisien untuk pemantauan VPS.
    """
    require_admin(request)
    store = get_store()
    try:
        from xiaozhi.services.chat_memory_service import get_chat_memory_archive_stats
        stats = get_chat_memory_archive_stats(store, owner_id=owner_id)
        return {
            "success": True,
            "status": "healthy",
            "archive_files_count": stats["archive_files_count"],
            "archive_disk_usage_bytes": stats["archive_disk_usage_bytes"],
            "archive_disk_usage_human": stats["archive_disk_usage_human"],
            "candidates_older_than_7d": stats["candidates_older_than_7d"],
            "scope": f"owner_{owner_id}" if owner_id else "global_system",
        }
    except Exception as exc:
        logging.getLogger("xiaozhi.admin").exception("Error fetching chat memory stats: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error_code": "STATS_CALCULATION_FAILED",
                "message": "Gagal menghitung statistik penyimpanan arsip memori percakapan.",
                "detail": str(exc),
            },
        )


@router.post("/admin/api/chat-memory/compact")
async def admin_api_chat_memory_compact(
    request: Request,
    days: int = 7,
    min_size_kb: int = 2,
    batch_size: int = 50,
    owner_id: Optional[int] = None,
):
    """
    Jalankan pembersihan dan kompresi arsip payload JSON riwayat percakapan secara bertahap.
    Aman, idempoten, dan dibatasi waktu eksekusi agar tidak membebani CPU VPS.
    """
    require_admin(request)
    store = get_store()

    if not (1 <= days <= 365):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error_code": "INVALID_DAYS_RANGE",
                "message": "Parameter 'days' harus bernilai antara 1 hingga 365 hari.",
                "received_value": days,
            },
        )

    if not (1 <= min_size_kb <= 100):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error_code": "INVALID_MIN_SIZE",
                "message": "Parameter 'min_size_kb' harus bernilai antara 1 hingga 100 KB.",
                "received_value": min_size_kb,
            },
        )

    if not (1 <= batch_size <= 200):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error_code": "INVALID_BATCH_SIZE",
                "message": "Parameter 'batch_size' maksimal 200 item per proses untuk menjaga stabilitas memori VPS.",
                "received_value": batch_size,
            },
        )

    try:
        from xiaozhi.services.chat_memory_service import run_chat_memory_compactor_batch
        res = run_chat_memory_compactor_batch(
            store,
            older_than_days=days,
            min_size_bytes=min_size_kb * 1024,
            batch_size=batch_size,
            owner_id=owner_id,
            max_seconds=4.0,
        )
        return {
            "success": True,
            "message": "Proses kompresi riwayat chat berhasil diselesaikan.",
            "data": res,
        }
    except Exception as exc:
        logging.getLogger("xiaozhi.admin").exception("Error during chat compaction: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error_code": "COMPACTION_EXECUTION_ERROR",
                "message": "Terjadi kendala teknis saat menjalankan batch kompresi riwayat.",
                "detail": str(exc),
            },
        )


@router.post("/admin/api/chat-memory/clear-slot")
async def admin_api_chat_memory_clear_slot(
    request: Request,
    target_owner_id: int = Form(...),
    slot_number: int = Form(...),
    csrf_token: str = Form(...),
):
    """
    Hapus memori percakapan secara terisolasi hanya pada slot tertentu untuk pengguna tertentu.
    """
    admin = require_admin(request)
    store = get_store()
    validate_csrf(request, csrf_token, admin)

    if not (1 <= slot_number <= 3):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error_code": "INVALID_SLOT_NUMBER",
                "message": "Nomor slot harus bernilai 1, 2, atau 3.",
                "received_value": slot_number,
            },
        )

    try:
        removed = store.clear_chat_history(owner_id=target_owner_id, slot_number=slot_number)
        return {
            "success": True,
            "message": f"Berhasil membersihkan {removed} percakapan pada Slot {slot_number} untuk User #{target_owner_id}.",
            "target_owner_id": target_owner_id,
            "slot_number": slot_number,
            "removed_records": removed,
        }
    except Exception as exc:
        logging.getLogger("xiaozhi.admin").exception("Error clearing slot chat memory: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error_code": "CLEAR_SLOT_FAILED",
                "message": "Gagal menghapus riwayat percakapan pada slot yang ditentukan.",
                "detail": str(exc),
            },
        )


@router.get("/admin/api/chat-memory/payload/{history_id}")
async def admin_api_chat_memory_payload(
    request: Request,
    history_id: int,
):
    """
    Melihat payload asli percakapan (mendekompresi otomatis jika sudah berada di arsip storage).
    """
    require_admin(request)
    store = get_store()

    record = store.get_chat_history_item(history_id)
    if not record:
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "error_code": "CHAT_RECORD_NOT_FOUND",
                "message": f"Record riwayat percakapan #{history_id} tidak ditemukan di database.",
            },
        )

    try:
        from xiaozhi.services.chat_memory_service import resolve_original_history_payload
        ok_req, original_req, err_req = resolve_original_history_payload(record, "request_payload")
        ok_res, original_res, err_res = resolve_original_history_payload(record, "response_payload")

        res_p = record.get("response_payload")
        is_archived = (
            isinstance(res_p, dict) and bool(res_p.get("_archived"))
            or isinstance(res_p, str) and '"_archived": true' in res_p
        )

        return {
            "success": True,
            "history_id": history_id,
            "owner_id": record["owner_id"],
            "slot_number": record.get("slot_number", 1),
            "tool_name": record.get("tool_name", ""),
            "created_at": record.get("created_at", ""),
            "request_payload": original_req,
            "response_payload": original_res,
            "is_archived": is_archived,
        }
    except Exception as exc:
        logging.getLogger("xiaozhi.admin").exception("Error resolving original payload: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error_code": "PAYLOAD_DECOMPRESSION_FAILED",
                "message": "Gagal membaca atau mendekompresi payload asli dari arsip.",
                "detail": str(exc),
            },
        )
