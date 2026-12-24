from fastapi import APIRouter, Query, Request, Form, WebSocket, WebSocketDisconnect, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
import asyncio
import json
import logging
import re
import secrets
import uuid
import time
from pathlib import Path
from typing import Optional

from xiaozhi.services.preset_approval_service import (
    get_user_status,
    get_user_authorized_presets,
    get_user_flash_history,
    is_user_authorized,
    get_decrypted_preset_binary,
    get_preset_version_binary,
    sanitize_preset_for_client,
    get_preset,
    list_presets,
    redeem_claim_code,
    record_user_flash,
    PRESETS,
)

from xiaozhi.config import CHAT_HISTORY_DEFAULT_LIMIT, ALL_MCP_TOOLS_CATALOG
from xiaozhi.dependencies import (
    get_current_user,
    get_store,
    render,
    require_user,
    validate_csrf,
    redirect_with_message,
)
from xiaozhi.services.mcp_service import is_mcp_connected, mcp_status_payload, mcp_slots_payload
from xiaozhi.services.sse_service import stream_ai_chat
from xiaozhi.services.community_chat_service import chat_hub
from xiaozhi.services.flasher_tutorial import get_tutorial_video_id
from xiaozhi.services.clova_flasher_service import (
    consume_download_ticket,
    infer_flash_mode,
    issue_download_ticket,
    record_flasher_audit,
    resolve_request_id,
)
from xiaozhi.core.rate_limiter import check_rate_limit
from xiaozhi.core.utils import utc_now

logger = logging.getLogger("xiaozhi.community_chat")

router = APIRouter()


@router.get("/chat", response_class=HTMLResponse)
async def community_chat_page(request: Request):
    """Interactive Community / Global Chat Room."""
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()

    # Fetch initial recent messages
    messages = store.list_community_chats(limit=100)
    # Mark messages as read for this user
    store.mark_chat_read(user["id"])

    return render(
        request,
        "chat.html",
        {
            "user": user,
            "messages": messages,
            "active_page": "chat",
        },
    )


@router.get("/api/community/chat/messages")
async def api_community_chat_messages(
    request: Request,
    before_id: Optional[int] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    """Retrieve community chat message history."""
    user = require_user(request)
    store = get_store()
    messages = store.list_community_chats(limit=limit, before_id=before_id)
    return JSONResponse({"success": True, "messages": messages})


@router.post("/api/community/chat/send")
async def api_community_chat_send(request: Request):
    """Send a text chat message with optional reply_to reference."""
    user = require_user(request)
    store = get_store()

    content = ""
    reply_to_id = None

    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await request.json()
        content = body.get("content", "")
        reply_to_id = body.get("reply_to_id")
    else:
        form = await request.form()
        content = form.get("content", "")
        reply_to_id = form.get("reply_to_id")

    content = str(content or "").strip()
    if not content:
        return JSONResponse({"success": False, "message": "Pesan tidak boleh kosong."}, status_code=400)

    # Ensure reply_to_id is integer or None
    try:
        if reply_to_id:
            reply_to_id = int(reply_to_id)
        else:
            reply_to_id = None
    except (ValueError, TypeError):
        reply_to_id = None

    # Save to database store
    message_data = store.add_community_chat(
        user_id=user["id"],
        username=user["username"],
        role=user.get("role", "user"),
        content=content,
        msg_type="text",
        reply_to_id=reply_to_id,
    )

    # Update reader status for author
    store.mark_chat_read(user["id"], message_data["id"])

    # Broadcast via WebSocket to all connected clients
    await chat_hub.broadcast_new_message(message_data)

    return JSONResponse({"success": True, "message": message_data})


@router.post("/api/community/chat/delete/{message_id}")
async def api_community_chat_delete(request: Request, message_id: int):
    """Delete a community chat message (admin or message owner only)."""
    user = require_user(request)
    store = get_store()
    is_admin = (user.get("role") == "admin")

    success = store.delete_community_chat(message_id, user["id"], is_admin=is_admin)
    if not success:
        return JSONResponse({"success": False, "message": "Tidak dapat menghapus pesan ini."}, status_code=403)

    # Broadcast deletion
    await chat_hub.broadcast_delete_message(message_id)
    return JSONResponse({"success": True, "message_id": message_id})


@router.get("/api/community/chat/unread-count")
async def api_community_chat_unread_count(request: Request):
    """Get the unread chat count for the navbar badge."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"success": True, "unread_count": 0})
    store = get_store()
    unread_count = store.get_unread_chat_count(user["id"])
    return JSONResponse({"success": True, "unread_count": unread_count})


@router.post("/api/community/chat/read")
async def api_community_chat_read(request: Request):
    """Mark all community chat messages as read for current user."""
    user = require_user(request)
    store = get_store()
    store.mark_chat_read(user["id"])
    return JSONResponse({"success": True})


@router.websocket("/ws/community/chat")
async def community_chat_websocket(websocket: WebSocket):
    """Real-time WebSocket endpoint for instant community chat delivery."""
    user = get_current_user(websocket)
    if not user:
        await websocket.close(code=1008)
        return

    await chat_hub.connect(websocket)
    try:
        while True:
            # Keep alive and receive heartbeats/ping from client
            raw_data = await websocket.receive_text()
            try:
                data = json.loads(raw_data)
                if data.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
            except Exception:
                pass
    except WebSocketDisconnect:
        chat_hub.disconnect(websocket)
    except Exception as e:
        logger.debug("WebSocket exception: %s", e)
        chat_hub.disconnect(websocket)


@router.post("/api/chat/stream")
async def api_chat_stream(request: Request):
    """Real-time SSE token-by-token streaming endpoint for AI Chat."""
    user = require_user(request)
    store = get_store()

    # Extract query from JSON or Form
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        body = await request.json()
        query = body.get("query", "")
    else:
        form = await request.form()
        query = form.get("query", "")

    return StreamingResponse(
        stream_ai_chat(query, user["id"], store, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/riwayat-chat", response_class=HTMLResponse)
async def chat_history_page(
    request: Request,
    q: str = Query("", max_length=120),
    limit: int = Query(CHAT_HISTORY_DEFAULT_LIMIT, ge=1, le=300),
    date: str = Query("", max_length=10),
    days: int = Query(5, ge=1, le=60),
    slot: Optional[int] = Query(None),
):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    user_tokens = store.list_user_xiaozhi_tokens(user["id"]) if hasattr(store, "list_user_xiaozhi_tokens") else []
    
    # Slot selection: Default to Slot 1 for dedicated per-slot isolation unless "all" or "0" is specified
    raw_slot = request.query_params.get("slot")
    if raw_slot in ("all", "0"):
        selected_slot = None
    elif raw_slot in ("1", "2", "3"):
        selected_slot = int(raw_slot)
    elif slot in (1, 2, 3):
        selected_slot = int(slot)
    else:
        # Default to Slot 1 per user requirement
        selected_slot = 1

    token_hash = ""
    if selected_slot is not None:
        target = next((t for t in user_tokens if int(t.get("slot_number", 1)) == selected_slot), None)
        token_hash = target.get("token_hash", "") if target else ""

    # Always get full date list for this specific slot
    date_list = store.chat_history_dates(user["id"], token_hash=token_hash, slot_number=selected_slot)

    # Default filter: Tampilkan percakapan HARI INI, atau tanggal percakapan terakhir jika hari ini belum ada obrolan
    from datetime import datetime
    today_str = datetime.now().strftime("%Y-%m-%d")

    has_chats_today = any(d.get("date") == today_str for d in date_list) if date_list else False

    if date == "all":
        effective_date = ""
        active_date_val = ""
    elif date:
        effective_date = date
        active_date_val = date
    else:
        if not has_chats_today and date_list and isinstance(date_list[0], dict) and date_list[0].get("date"):
            effective_date = date_list[0]["date"]
            active_date_val = effective_date
        else:
            effective_date = today_str
            active_date_val = today_str

    fetch_limit = max(limit, 500) if (effective_date and not q) else limit
    histories = store.list_chat_history(
        user["id"],
        q,
        fetch_limit,
        token_hash=token_hash,
        date=effective_date,
        slot_number=selected_slot,
    )
    stats = store.chat_history_stats(
        user["id"],
        token_hash=token_hash,
        date=effective_date,
        slot_number=selected_slot,
    )
    all_stats = store.chat_history_stats(
        user["id"],
        token_hash=token_hash,
        date="",
        slot_number=selected_slot,
    )

    token_info = store.get_xiaozhi_token_info(user["id"], slot=selected_slot or 1)
    mcp_status = mcp_status_payload(
        user["id"],
        token_saved=bool(token_info) or len(user_tokens) > 0,
        token_preview=token_info.get("preview", "") if token_info else "",
        token_hash=token_info.get("token_hash", "") if token_info else "",
        slot=selected_slot or 1,
    )
    # Map token_hash to slot info for badge rendering
    token_slots_map = {t["token_hash"]: t for t in user_tokens if t.get("token_hash")}
    for h in histories:
        th = h.get("token_hash") or ""
        sn = h.get("slot_number")
        if not sn or sn == 0:
            if th in token_slots_map:
                h["slot_number"] = token_slots_map[th].get("slot_number", 1)
            elif selected_slot:
                h["slot_number"] = selected_slot
            else:
                h["slot_number"] = 1
        resolved_slot = int(h.get("slot_number", 1) or 1)
        matched_tok = next((t for t in user_tokens if int(t.get("slot_number", 1)) == resolved_slot), None)
        if matched_tok and matched_tok.get("device_label"):
            h["device_label"] = matched_tok["device_label"]
        elif not h.get("device_label"):
            h["device_label"] = f"XiaoZhi {resolved_slot}"

    return render(
        request,
        "chat_history.html",
        {
            "user": user,
            "histories": histories,
            "stats": stats,
            "all_stats": all_stats,
            "mcp_status": mcp_status,
            "query": q,
            "limit": limit,
            "active_date": active_date_val,
            "today_date": today_str,
            "recent_days": days,
            "date_list": date_list,
            "user_tokens": user_tokens,
            "selected_slot": selected_slot,
            "message": request.query_params.get("message", ""),
            "active_page": "chat_history",
        },
    )


@router.get("/api/chat-history/stream")
async def api_chat_history_stream(
    request: Request,
    date: str = Query("", max_length=10),
    slot: Optional[str] = Query(None),
):
    """Real-time SSE token/chat event streaming endpoint for Chat History."""
    user = require_user(request)
    store = get_store()
    target_token_hash = ""
    selected_slot = None
    if slot not in (None, "", "all", "0"):
        try:
            val = int(slot)
            if val in (1, 2, 3):
                selected_slot = val
        except (ValueError, TypeError):
            pass

    if selected_slot is not None:
        user_tokens = store.list_user_xiaozhi_tokens(user["id"]) if hasattr(store, "list_user_xiaozhi_tokens") else []
        target = next((t for t in user_tokens if int(t.get("slot_number", 1)) == selected_slot), None)
        target_token_hash = target.get("token_hash", "") if target else ""

    from xiaozhi.services.sse_service import stream_chat_history_events
    effective_date = "" if date == "all" else date
    return StreamingResponse(
        stream_chat_history_events(
            user["id"],
            request,
            active_date=effective_date,
            target_token_hash=target_token_hash,
            slot_number=selected_slot,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/chat-history")
async def chat_history_api(
    request: Request,
    after_id: int = Query(0, ge=0),
    q: str = Query("", max_length=120),
    limit: int = Query(CHAT_HISTORY_DEFAULT_LIMIT, ge=1, le=300),
    date: str = Query("", max_length=10),
    slot: Optional[str] = Query(None),
):
    user = require_user(request)
    store = get_store()
    user_tokens = store.list_user_xiaozhi_tokens(user["id"]) if hasattr(store, "list_user_xiaozhi_tokens") else []
    
    selected_slot = None
    if slot not in (None, "", "all", "0"):
        try:
            val = int(slot)
            if val in (1, 2, 3):
                selected_slot = val
        except (ValueError, TypeError):
            pass

    token_hash = ""
    if selected_slot is not None:
        target = next((t for t in user_tokens if int(t.get("slot_number", 1)) == selected_slot), None)
        token_hash = target.get("token_hash", "") if target else ""

    req_date = "" if date == "all" else date
    fetch_limit = max(limit, 500) if (req_date and not q) else limit
    histories = store.list_chat_history(
        user["id"],
        q,
        fetch_limit,
        token_hash=token_hash,
        date=req_date,
        slot_number=selected_slot,
    )
    if after_id:
        recent_histories = histories[:5]
        new_histories = [item for item in histories if int(item.get("id", 0)) > int(after_id)]
        merged_by_id = {}
        for item in [*new_histories, *recent_histories]:
            merged_by_id[int(item.get("id", 0))] = item
        histories = sorted(merged_by_id.values(), key=lambda item: int(item.get("id", 0)), reverse=True)
    stats = store.chat_history_stats(
        user["id"],
        token_hash=token_hash,
        date=req_date,
        slot_number=selected_slot,
    )
    date_list = store.chat_history_dates(
        user["id"],
        token_hash=token_hash,
        slot_number=selected_slot,
    )

    token_slots_map = {t["token_hash"]: t for t in user_tokens if t.get("token_hash")}
    for h in histories:
        th = h.get("token_hash") or ""
        sn = h.get("slot_number")
        if not sn or sn == 0:
            if th in token_slots_map:
                h["slot_number"] = token_slots_map[th].get("slot_number", 1)
            elif selected_slot:
                h["slot_number"] = selected_slot
            else:
                h["slot_number"] = 1
        resolved_slot = int(h.get("slot_number", 1) or 1)
        matched_tok = next((t for t in user_tokens if int(t.get("slot_number", 1)) == resolved_slot), None)
        if matched_tok and matched_tok.get("device_label"):
            h["device_label"] = matched_tok["device_label"]
        elif not h.get("device_label"):
            h["device_label"] = f"XiaoZhi {resolved_slot}"

    token_info = store.get_xiaozhi_token_info(user["id"], slot=selected_slot or 1)
    return {
        "success": True,
        "items": histories,
        "stats": stats,
        "date_list": date_list,
        "selected_slot": selected_slot,
        "mcp_status": mcp_status_payload(
            user["id"],
            token_saved=bool(token_info) or len(user_tokens) > 0,
            token_preview=token_info.get("preview", "") if token_info else "",
            token_hash=token_info.get("token_hash", "") if token_info else "",
            slot=selected_slot or 1,
        ),
        "max_id": max((int(item.get("id", 0)) for item in histories), default=after_id),
        "server_time": utc_now(),
    }


@router.get("/api/chat-history/daily-recap")
@router.get("/api/v1/chat/daily-recap")
async def api_chat_daily_recap(
    request: Request,
    date: str = Query("today", max_length=20),
    slot: Optional[str] = Query(None),
):
    """Option 3: Get daily activity recap for voice and web UI with request ID."""
    req_id = f"recap_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    try:
        user = require_user(request)
        store = get_store()

        selected_slot = None
        if slot not in (None, "", "all", "0"):
            try:
                val = int(slot)
                if val in (1, 2, 3):
                    selected_slot = val
            except (ValueError, TypeError):
                pass

        from xiaozhi.services.chat_memory_service import build_daily_chat_recap
        data = build_daily_chat_recap(
            store=store,
            owner_id=int(user["id"]),
            slot_number=selected_slot,
            target_date=date,
        )
        data["request_id"] = data.get("req_id", req_id)
        return JSONResponse(data)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error building daily chat recap: %s", exc)
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "message": f"Gagal menghasilkan rekap harian: {exc}",
            },
            status_code=500,
        )


@router.get("/api/chat-history/action-items")
@router.get("/api/v1/chat/action-items")
async def api_chat_action_items(
    request: Request,
    date: str = Query("today", max_length=20),
    slot: Optional[str] = Query(None),
):
    """Option 4: Extract action items and to-do lists from chat history with request ID."""
    req_id = f"todo_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    try:
        user = require_user(request)
        store = get_store()

        selected_slot = None
        if slot not in (None, "", "all", "0"):
            try:
                val = int(slot)
                if val in (1, 2, 3):
                    selected_slot = val
            except (ValueError, TypeError):
                pass

        from xiaozhi.services.chat_memory_service import extract_action_items_from_history
        data = extract_action_items_from_history(
            store=store,
            owner_id=int(user["id"]),
            slot_number=selected_slot,
            target_date=date,
        )
        data["request_id"] = data.get("req_id", req_id)
        return JSONResponse(data)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error extracting action items: %s", exc)
        return JSONResponse(
            {
                "success": False,
                "request_id": req_id,
                "message": f"Gagal mendeteksi tugas dari riwayat obrolan: {exc}",
            },
            status_code=500,
        )


@router.post("/riwayat-chat/clear")
async def clear_chat_history(
    request: Request,
    csrf_token: str = Form(...),
    slot_number: Optional[str] = Form(None),
):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    validate_csrf(request, csrf_token, user)
    clean_slot = int(slot_number) if slot_number and str(slot_number).isdigit() else None
    removed = store.clear_chat_history(user["id"], slot_number=clean_slot)
    msg = f"{removed} riwayat chat Slot {clean_slot} berhasil dihapus." if clean_slot else f"{removed} riwayat chat berhasil dihapus."
    return redirect_with_message("/riwayat-chat", msg)


@router.post("/api/chat-history/clear-slot")
async def clear_chat_history_slot_api(
    request: Request,
    slot_number: int = Form(1),
    csrf_token: str = Form(...),
):
    user = require_user(request)
    store = get_store()
    validate_csrf(request, csrf_token, user)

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

    removed = store.clear_chat_history(user["id"], slot_number=slot_number)
    return {
        "success": True,
        "slot_number": slot_number,
        "removed_count": removed,
        "message": f"Riwayat percakapan untuk Slot {slot_number} berhasil dibersihkan.",
    }


@router.post("/riwayat-chat/delete/{chat_id}")
async def delete_single_chat_history(request: Request, chat_id: int, csrf_token: str = Form("")):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    if not csrf_token:
        csrf_token = request.headers.get("X-CSRF-Token", "")
    validate_csrf(request, csrf_token, user)
    success = store.delete_chat_history_item(user["id"], chat_id)
    accept = request.headers.get("accept", "")
    if "application/json" in accept or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return {"success": success, "message": "Riwayat chat berhasil dihapus." if success else "Gagal menghapus riwayat chat."}
    return redirect_with_message("/riwayat-chat", "Riwayat chat berhasil dihapus." if success else "Chat tidak ditemukan.")


@router.delete("/api/chat-history/{chat_id}")
async def delete_chat_history_api(request: Request, chat_id: int):
    user = require_user(request)
    store = get_store()
    success = store.delete_chat_history_item(user["id"], chat_id)
    return {"success": success, "message": "Riwayat chat berhasil dihapus." if success else "Item tidak ditemukan."}



@router.get("/web-flasher", response_class=HTMLResponse)
async def web_flasher_page(
    request: Request,
    preset: Optional[str] = Query(None),
    version: Optional[str] = Query(None),
):
    user = get_current_user(request)
    all_presets = list_presets()
    safe_presets = [p for p in (sanitize_preset_for_client(item) for item in all_presets) if p]
    preset_ids = [p["id"] for p in safe_presets if p.get("id")]
    authorized_presets = get_user_authorized_presets(user, preset_ids=preset_ids)

    requested_preset = (preset or "").strip().lower()
    if requested_preset and requested_preset in preset_ids:
        default_preset_id = requested_preset
    elif authorized_presets:
        default_preset_id = authorized_presets[0]
    else:
        default_preset_id = preset_ids[0] if preset_ids else "esp32s3_cam"

    requested_version = (version or "").strip()
    if requested_version and not re.match(r"^[a-zA-Z0-9_\.-]+$", requested_version):
        requested_version = ""

    preset_status = get_user_status(user, default_preset_id)
    user_flash_history = get_user_flash_history(user)
    tutorial_video_id = get_tutorial_video_id(get_store())
    return render(
        request,
        "web_flasher.html",
        {
            "user": user,
            "page": "web_flasher",
            "active_page": "web_flasher",
            "preset_status": preset_status,
            "presets": safe_presets,
            "authorized_presets": authorized_presets,
            "user_flash_history": user_flash_history,
            "selected_preset_id": default_preset_id,
            "selected_version": requested_version,
            "tutorial_video_id": tutorial_video_id,
            "mcp_required": False,
        },
    )


def _flasher_error(
    status_code: int,
    error_code: str,
    message: str,
    request_id: str,
    *,
    action: str = "flasher",
    preset_id: str = "",
    version: str = "",
    user=None,
    ip: str = "",
    detail: str = "",
) -> JSONResponse:
    record_flasher_audit(
        request_id=request_id,
        action=action,
        status_code=status_code,
        preset_id=preset_id,
        version=version,
        user=user,
        ip=ip,
        error_code=error_code,
        detail=detail or message,
    )
    return JSONResponse(
        status_code=status_code,
        content={
            "success": False,
            "error_code": error_code,
            "message": message,
            "detail": message,
            "request_id": request_id,
        },
        headers={
            "X-Request-ID": request_id,
            "Cache-Control": "no-store, private",
        },
    )


@router.get("/api/v1/flasher/preset/{preset_id}/status")
async def get_preset_status_api(request: Request, preset_id: str):
    req_id = resolve_request_id(request, prefix="req_sts")
    user = get_current_user(request)
    payload = get_user_status(user, preset_id)
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["request_id"] = req_id
    return JSONResponse(content=payload, headers={"X-Request-ID": req_id})


@router.post("/api/v1/flasher/preset/{preset_id}/flash-complete")
async def record_preset_flash_complete_api(request: Request, preset_id: str):
    req_id = resolve_request_id(request, prefix="req_flc")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "UNAUTHORIZED",
            "Silakan masuk terlebih dahulu untuk mencatat riwayat flash.",
            req_id,
            action="flash_complete",
            preset_id=preset_id,
            ip=client_ip,
        )
    if not is_user_authorized(user, preset_id):
        return _flasher_error(
            403,
            "FORBIDDEN",
            "Akses Ditolak: Anda tidak memiliki izin lisensi untuk preset ini.",
            req_id,
            action="flash_complete",
            preset_id=preset_id,
            user=user,
            ip=client_ip,
        )
    try:
        body = await request.json()
        version = str((body or {}).get("version") or "").strip()
    except Exception:
        version = ""

    if not version or not re.match(r"^[a-zA-Z0-9_\.-]+$", version):
        return _flasher_error(
            400,
            "INVALID_PARAMS",
            "Parameter versi firmware tidak valid.",
            req_id,
            action="flash_complete",
            preset_id=preset_id,
            version=version,
            user=user,
            ip=client_ip,
        )

    res = record_user_flash(user, preset_id, version)
    if not res.get("success"):
        code = res.get("error_code") or "FLASH_RECORD_ERROR"
        status_code = 404 if code in ("NOT_FOUND", "VERSION_NOT_FOUND") else (403 if code == "FORBIDDEN" else 400)
        return _flasher_error(
            status_code,
            code,
            str(res.get("message") or "Gagal mencatat riwayat flash."),
            req_id,
            action="flash_complete",
            preset_id=preset_id,
            version=version,
            user=user,
            ip=client_ip,
        )
    res = dict(res)
    res["request_id"] = req_id
    record_flasher_audit(
        request_id=req_id,
        action="flash_complete",
        status_code=200,
        preset_id=preset_id,
        version=version,
        user=user,
        ip=client_ip,
        detail="Riwayat flash berhasil dicatat",
    )
    return JSONResponse(content=res, headers={"X-Request-ID": req_id})


@router.post("/api/v1/flasher/preset/claim")
async def claim_preset_code_api(request: Request):
    user = get_current_user(request)
    trace_id = resolve_request_id(request, prefix="req_claim")
    client_ip = request.client.host if request.client else ""
    if not user:
        return _flasher_error(
            401,
            "UNAUTHORIZED",
            "Silakan masuk terlebih dahulu untuk mengklaim kode lisensi.",
            trace_id,
            action="claim_code",
            ip=client_ip,
        )
    try:
        body = await request.json()
        code = str(body.get("code") or "").strip()
    except Exception:
        code = ""
    res = redeem_claim_code(code, user, request_id=trace_id)
    record_flasher_audit(
        request_id=trace_id,
        action="claim_code",
        status_code=200 if res.get("success") else 400,
        preset_id=str(res.get("preset_id") or ""),
        user=user,
        ip=client_ip,
        error_code=str(res.get("error_code") or ""),
        detail=str(res.get("message") or ""),
    )
    return JSONResponse(content=res, headers={"X-Request-ID": trace_id})


@router.post("/api/v1/flasher/preset/{preset_id}/download-ticket")
async def create_preset_download_ticket_api(request: Request, preset_id: str):
    """Issue a short-lived, single-use, user-bound HMAC download ticket for Clova/licensed presets."""
    req_id = resolve_request_id(request, prefix="req_tkt")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "AUTH_REQUIRED",
            "Silakan masuk terlebih dahulu untuk mengakses endpoint ini.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            ip=client_ip,
        )
    if str(user.get("role") or "").lower() != "admin":
        return _flasher_error(
            403,
            "FLASH_ONLY_NO_DOWNLOAD",
            "Firmware preset hanya dapat di-flash langsung di RAM browser (Flash-Only) dan tidak dapat diunduh sebagai file mentah.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            user=user,
            ip=client_ip,
        )
    if not is_user_authorized(user, preset_id):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses Ditolak: Lisensi untuk preset ini belum aktif.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            user=user,
            ip=client_ip,
        )

    ticket_user = user
    rate_key = f"flasher_ticket:{ticket_user.get('id') or ticket_user.get('username')}:{client_ip}"
    if not check_rate_limit(rate_key, limit=12, window_seconds=600):
        return _flasher_error(
            429,
            "DOWNLOAD_RATE_LIMITED",
            "Batas permintaan tiket unduhan sementara tercapai. Coba lagi dalam beberapa menit.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            user=user,
            ip=client_ip,
        )

    try:
        body = await request.json()
        clean_version = str((body or {}).get("version") or "").strip()
    except Exception:
        clean_version = ""

    if clean_version and not re.match(r"^[a-zA-Z0-9_\.-]+$", clean_version):
        return _flasher_error(
            400,
            "INVALID_VERSION",
            "Parameter versi firmware tidak valid.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )

    preset_info = get_preset(preset_id) or PRESETS.get(preset_id)
    if not preset_info:
        return _flasher_error(
            404,
            "PRESET_NOT_FOUND",
            "Preset tidak ditemukan.",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            user=user,
            ip=client_ip,
        )

    try:
        ticket = issue_download_ticket(
            user=ticket_user,
            preset_id=preset_id,
            version=clean_version or None,
            request_id=req_id,
        )
    except ValueError as ve:
        return _flasher_error(
            400,
            "INVALID_TICKET_PARAMS",
            str(ve),
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )
    except Exception as exc:
        logger.exception("[%s] Error issuing download ticket for preset '%s': %s", req_id, preset_id, exc)
        return _flasher_error(
            500,
            "TICKET_GENERATION_ERROR",
            f"Gagal membuat tiket unduhan aman. Laporkan ID Request: {req_id}",
            req_id,
            action="ticket_create",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
            detail=str(exc),
        )

    record_flasher_audit(
        request_id=req_id,
        action="ticket_create",
        status_code=200,
        preset_id=preset_id,
        version=clean_version or str(preset_info.get("active_version") or ""),
        user=user,
        ip=client_ip,
        detail=f"ticket_id={ticket['ticket_id']}",
    )
    return JSONResponse(
        content={"success": True, **ticket},
        headers={
            "X-Request-ID": req_id,
            "Cache-Control": "no-store, private",
        },
    )


@router.get("/api/v1/flasher/download/{ticket_id}")
async def download_preset_with_ticket_api(request: Request, ticket_id: str, sig: str = Query("")):
    """Consume a single-use HMAC ticket (Admin-only; regular users are Flash-Only in browser RAM)."""
    req_id = resolve_request_id(request, prefix="req_dl")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "AUTH_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu.",
            req_id,
            action="ticket_download",
            ip=client_ip,
        )
    if str(user.get("role") or "").lower() != "admin":
        return _flasher_error(
            403,
            "FLASH_ONLY_NO_DOWNLOAD",
            "Firmware preset hanya dapat di-flash langsung di RAM browser (Flash-Only) dan tidak dapat diunduh sebagai file mentah.",
            req_id,
            action="ticket_download",
            user=user,
            ip=client_ip,
        )

    ok, err_code, rec = consume_download_ticket(ticket_id=ticket_id, sig=sig, user=user)
    if not ok or not rec:
        status_code = 401 if err_code == "AUTH_REQUIRED" else 403
        msg_map = {
            "AUTH_REQUIRED": "Silakan masuk ke akun Anda untuk mengunduh firmware.",
            "TICKET_OWNER_MISMATCH": "Tiket unduhan ini terikat ke akun lain.",
            "TICKET_SIGNATURE_INVALID": "Tanda tangan tiket unduhan tidak valid.",
            "TICKET_INVALID_OR_EXPIRED": "Tiket unduhan sudah kadaluarsa atau sudah digunakan. Klik tombol unduh ulang.",
        }
        return _flasher_error(
            status_code,
            err_code or "TICKET_INVALID_OR_EXPIRED",
            msg_map.get(err_code, "Tiket unduhan tidak valid."),
            req_id,
            action="ticket_download",
            user=user,
            ip=client_ip,
        )

    preset_id = rec["preset_id"]
    clean_version = rec.get("version") or ""
    if not is_user_authorized(user, preset_id):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Lisensi preset ini tidak lagi aktif pada akun Anda.",
            req_id,
            action="ticket_download",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )

    try:
        preset_info = get_preset(preset_id) or PRESETS.get(preset_id)
        if not preset_info:
            return _flasher_error(
                404,
                "PRESET_NOT_FOUND",
                "Preset tidak ditemukan.",
                req_id,
                action="ticket_download",
                preset_id=preset_id,
                version=clean_version,
                user=user,
                ip=client_ip,
            )

        raw_bytes, ver_meta = get_preset_version_binary(preset_id, version=clean_version or None)
        fn = Path(ver_meta.get("filename") or preset_info.get("filename", f"{preset_id}.bin")).name
        actual_ver = ver_meta.get("version") or clean_version or preset_info.get("active_version", "v001")
        sha = str(ver_meta.get("sha256", ""))

        record_flasher_audit(
            request_id=req_id,
            action="ticket_download",
            status_code=200,
            preset_id=preset_id,
            version=actual_ver,
            user=user,
            ip=client_ip,
            bytes_sent=len(raw_bytes),
            detail=f"filename={fn}",
        )

        return Response(
            content=raw_bytes,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{fn}"',
                "Content-Length": str(len(raw_bytes)),
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "X-Firmware-Version": actual_ver,
                "X-Firmware-SHA256": sha[:12],
                "X-Firmware-SHA256-Full": sha,
                "X-Request-ID": req_id,
            },
        )
    except ValueError as ve:
        code = 404 if "tidak ditemukan" in str(ve).lower() else 400
        return _flasher_error(
            code,
            "VERSION_NOT_FOUND" if code == 404 else "INVALID_FIRMWARE",
            str(ve),
            req_id,
            action="ticket_download",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )
    except FileNotFoundError as fnf:
        logger.error("[%s] Preset file not found: %s", req_id, fnf)
        return _flasher_error(
            404,
            "ARTIFACT_NOT_FOUND",
            "File firmware terenkripsi versi ini belum tersedia di penyimpanan server.",
            req_id,
            action="ticket_download",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
            detail=str(fnf),
        )
    except Exception as exc:
        logger.exception("[%s] Error downloading preset binary via ticket: %s", req_id, exc)
        return _flasher_error(
            500,
            "DECRYPT_OR_STORAGE_ERROR",
            f"Gagal memproses unduhan firmware aman. Laporkan ID Request: {req_id}",
            req_id,
            action="ticket_download",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
            detail=str(exc),
        )


@router.get("/api/v1/flasher/preset/{preset_id}/stream")
async def stream_preset_binary_api(request: Request, preset_id: str, version: Optional[str] = None):
    req_id = resolve_request_id(request, prefix="req_str")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    sec_fetch_dest = str(request.headers.get("sec-fetch-dest") or "").strip().lower()
    sec_fetch_mode = str(request.headers.get("sec-fetch-mode") or "").strip().lower()
    if sec_fetch_dest == "document" or sec_fetch_mode == "navigate":
        return _flasher_error(
            403,
            "FLASH_ONLY_NO_DOWNLOAD",
            "Firmware hanya dapat dimuat langsung ke memori RAM Web Flasher (Flash-Only) dan tidak dapat diunduh langsung.",
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=str(version or ""),
            user=user,
            ip=client_ip,
        )
    if not is_user_authorized(user, preset_id):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses Ditolak: Preset komersial ini membutuhkan izin lisensi dari Administrator atau klaim kode sekali pakai. Silakan masukkan kode lisensi atau ajukan izin akses.",
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=str(version or ""),
            user=user,
            ip=client_ip,
        )

    clean_version = (version or "").strip()
    if clean_version and not re.match(r"^[a-zA-Z0-9_\.-]+$", clean_version):
        return _flasher_error(
            400,
            "INVALID_VERSION",
            "Parameter versi firmware tidak valid.",
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )

    try:
        preset_info = get_preset(preset_id) or PRESETS.get(preset_id)
        if not preset_info:
            return _flasher_error(
                404,
                "PRESET_NOT_FOUND",
                "Preset tidak ditemukan.",
                req_id,
                action="preset_stream",
                preset_id=preset_id,
                version=clean_version,
                user=user,
                ip=client_ip,
            )

        raw_bytes, ver_meta = get_preset_version_binary(preset_id, version=clean_version or None)
        fn = Path(ver_meta.get("filename") or preset_info.get("filename", f"{preset_id}.bin")).name
        offset = preset_info.get("offset", "0x0")
        actual_ver = ver_meta.get("version") or clean_version or preset_info.get("active_version", "v001")
        sha = ver_meta.get("sha256", "")[:12]
        flash_mode = infer_flash_mode(
            preset_id=str(preset_info.get("id") or preset_id),
            chip=str(preset_info.get("chip") or ""),
            flash_mode=preset_info.get("flash_mode"),
        )

        record_flasher_audit(
            request_id=req_id,
            action="preset_stream",
            status_code=200,
            preset_id=preset_id,
            version=actual_ver,
            user=user,
            ip=client_ip,
            bytes_sent=len(raw_bytes),
            detail=f"mode={flash_mode} filename={fn}",
        )

        return Response(
            content=raw_bytes,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'inline; filename="{fn}"',
                "Content-Length": str(len(raw_bytes)),
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "X-Firmware-Offset": offset,
                "X-Firmware-Version": actual_ver,
                "X-Firmware-SHA256": sha,
                "X-Firmware-Flash-Mode": flash_mode,
                "X-Request-ID": req_id,
            },
        )
    except HTTPException:
        raise
    except ValueError as ve:
        logger.warning("[%s] Validation error streaming preset binary '%s': %s", req_id, preset_id, ve)
        code = 404 if "tidak ditemukan" in str(ve).lower() else 400
        return _flasher_error(
            code,
            "VERSION_NOT_FOUND" if code == 404 else "INVALID_FIRMWARE",
            str(ve),
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
        )
    except FileNotFoundError as fnf:
        logger.error("[%s] Preset file not found: %s", req_id, fnf)
        return _flasher_error(
            404,
            "ARTIFACT_NOT_FOUND",
            "File firmware terenkripsi versi ini belum tersedia di penyimpanan server.",
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
            detail=str(fnf),
        )
    except Exception as exc:
        logger.error("[%s] Error streaming preset binary: %s", req_id, exc, exc_info=True)
        return _flasher_error(
            500,
            "DECRYPT_OR_STORAGE_ERROR",
            f"Gagal memuat binary preset dari server. Laporkan ID Request: {req_id}",
            req_id,
            action="preset_stream",
            preset_id=preset_id,
            version=clean_version,
            user=user,
            ip=client_ip,
            detail=str(exc),
        )


_CLOVA_WEBUSB_BUNDLE_DIR = (
    Path(__file__).resolve().parents[1] / "protected_assets" / "firmware" / "clova_webusb"
)
_CLOVA_WEBUSB_ALLOWED_PARTS = frozenset({"manifest", "dtb", "kernel", "initrd", "rootfs"})


@router.get("/api/v1/flasher/clova/bundle/{part}")
async def stream_clova_webusb_bundle_part(request: Request, part: str):
    """Stream Clova ON+ Full-Factory WebUSB bundle parts into browser RAM (Flash-Only)."""
    req_id = resolve_request_id(request, prefix="req_clv")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    clean_part = str(part or "").strip().lower()

    sec_fetch_dest = str(request.headers.get("sec-fetch-dest") or "").strip().lower()
    sec_fetch_mode = str(request.headers.get("sec-fetch-mode") or "").strip().lower()
    if sec_fetch_dest == "document" or sec_fetch_mode == "navigate":
        return _flasher_error(
            403,
            "FLASH_ONLY_NO_DOWNLOAD",
            "Paket firmware Clova ON+ hanya dapat dimuat langsung ke memori RAM Web Flasher (Flash-Only).",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    if not user:
        return _flasher_error(
            401,
            "LOGIN_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu untuk menggunakan Web Flasher Clova ON+.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=None,
            ip=client_ip,
        )

    if not is_user_authorized(user, "clova_on_plus"):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses ditolak untuk paket firmware Clova ON+.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    if clean_part not in _CLOVA_WEBUSB_ALLOWED_PARTS:
        return _flasher_error(
            404,
            "INVALID_BUNDLE_PART",
            "Bagian paket firmware Clova ON+ tidak ditemukan.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    manifest_path = _CLOVA_WEBUSB_BUNDLE_DIR / "manifest.json"
    if not manifest_path.is_file():
        return _flasher_error(
            503,
            "CLOVA_BUNDLE_UNAVAILABLE",
            "Paket Full-Factory Clova ON+ belum tersedia di server.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    try:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _flasher_error(
            500,
            "CLOVA_MANIFEST_INVALID",
            f"Manifest paket Clova ON+ rusak. ID Request: {req_id}",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
            detail=str(exc),
        )

    if clean_part == "manifest":
        record_flasher_audit(
            request_id=req_id,
            action="clova_bundle_stream",
            status_code=200,
            preset_id="clova_on_plus",
            version=str(manifest_data.get("version") or "v1.2.3-webusb"),
            user=user,
            ip=client_ip,
            bytes_sent=manifest_path.stat().st_size,
            detail="part=manifest",
        )
        return JSONResponse(
            content=manifest_data,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
                "X-Content-Type-Options": "nosniff",
                "X-Request-ID": req_id,
            },
        )

    part_meta = (manifest_data.get("parts") or {}).get(clean_part)
    if not part_meta or not part_meta.get("filename"):
        return _flasher_error(
            404,
            "INVALID_BUNDLE_PART",
            f"Bagian '{clean_part}' tidak terdaftar di manifest Clova ON+.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    target_file = (_CLOVA_WEBUSB_BUNDLE_DIR / Path(str(part_meta["filename"])).name).resolve()
    if _CLOVA_WEBUSB_BUNDLE_DIR.resolve() not in target_file.parents or not target_file.is_file():
        return _flasher_error(
            404,
            "ARTIFACT_NOT_FOUND",
            f"File komponen '{clean_part}' tidak ditemukan di server.",
            req_id,
            action="clova_bundle_stream",
            preset_id="clova_on_plus",
            version=clean_part,
            user=user,
            ip=client_ip,
        )

    file_size = target_file.stat().st_size
    record_flasher_audit(
        request_id=req_id,
        action="clova_bundle_stream",
        status_code=200,
        preset_id="clova_on_plus",
        version=str(manifest_data.get("version") or "v1.2.3-webusb"),
        user=user,
        ip=client_ip,
        bytes_sent=file_size,
        detail=f"part={clean_part} filename={target_file.name}",
    )

    def _file_chunk_iter():
        with target_file.open("rb") as fh:
            while True:
                chunk = fh.read(262144)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _file_chunk_iter(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'inline; filename="{target_file.name}"',
            "Content-Length": str(file_size),
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0, private",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "X-Clova-Part": clean_part,
            "X-Clova-Addr": hex(int(part_meta.get("addr", 0))),
            "X-Firmware-SHA256": str(part_meta.get("sha256") or "")[:12],
            "X-Request-ID": req_id,
        },
    )


_CLOVA_USB_HELPER_FILE = (
    Path(__file__).resolve().parents[1] / "protected_assets" / "helpers" / "ClovaUsbHelper.exe"
)
_CLOVA_USB_HELPER_VERSION = "1.0.0"


def _clova_helper_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@router.get("/api/v1/flasher/clova/usb-helper/info")
async def clova_usb_helper_info(request: Request):
    """Return metadata for the Clova ON+ ONLY Local USB Helper (empty WinUSB bridge)."""
    req_id = resolve_request_id(request, prefix="req_hlp")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "LOGIN_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu untuk mengakses USB Helper Clova ON+.",
            req_id,
            action="clova_helper_info",
            preset_id="clova_on_plus",
            user=None,
            ip=client_ip,
        )
    if not is_user_authorized(user, "clova_on_plus"):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses ditolak untuk USB Helper Clova ON+.",
            req_id,
            action="clova_helper_info",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )
    available = _CLOVA_USB_HELPER_FILE.is_file()
    size_bytes = _CLOVA_USB_HELPER_FILE.stat().st_size if available else 0
    sha256 = _clova_helper_sha256(_CLOVA_USB_HELPER_FILE) if available else ""
    return JSONResponse(
        content={
            "ok": True,
            "available": available,
            "preset_scope": "clova_on_plus",
            "version": _CLOVA_USB_HELPER_VERSION,
            "filename": "ClovaUsbHelper.exe",
            "size_bytes": size_bytes,
            "sha256": sha256,
            "listen_url": "http://127.0.0.1:17890",
            "usb_vid_pid": "1B8E:C003",
            "download_url": "/api/v1/flasher/clova/usb-helper",
        },
        headers={
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "X-Request-ID": req_id,
        },
    )


@router.get("/api/v1/flasher/clova/usb-helper")
async def download_clova_usb_helper(request: Request):
    """Download the authenticated Clova ON+ ONLY Local USB Helper (no firmware embedded)."""
    req_id = resolve_request_id(request, prefix="req_hlp")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "LOGIN_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu untuk mengunduh USB Helper Clova ON+.",
            req_id,
            action="clova_helper_download",
            preset_id="clova_on_plus",
            user=None,
            ip=client_ip,
        )
    if not is_user_authorized(user, "clova_on_plus"):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses ditolak untuk USB Helper Clova ON+.",
            req_id,
            action="clova_helper_download",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )
    if not _CLOVA_USB_HELPER_FILE.is_file():
        return _flasher_error(
            503,
            "CLOVA_HELPER_UNAVAILABLE",
            "Binary ClovaUsbHelper.exe belum tersedia di server.",
            req_id,
            action="clova_helper_download",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )

    file_size = _CLOVA_USB_HELPER_FILE.stat().st_size
    sha256 = _clova_helper_sha256(_CLOVA_USB_HELPER_FILE)
    record_flasher_audit(
        request_id=req_id,
        action="clova_helper_download",
        status_code=200,
        preset_id="clova_on_plus",
        version=_CLOVA_USB_HELPER_VERSION,
        user=user,
        ip=client_ip,
        bytes_sent=file_size,
        detail="ClovaUsbHelper.exe (bridge only, no firmware)",
    )

    def _helper_chunk_iter():
        with _CLOVA_USB_HELPER_FILE.open("rb") as fh:
            while True:
                chunk = fh.read(262144)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _helper_chunk_iter(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": 'attachment; filename="ClovaUsbHelper.exe"',
            "Content-Length": str(file_size),
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "X-Helper-Scope": "clova_on_plus",
            "X-Helper-Version": _CLOVA_USB_HELPER_VERSION,
            "X-Helper-SHA256": sha256,
            "X-Request-ID": req_id,
        },
    )


@router.get("/api/v1/flasher/clova/release-bundle/info")
async def api_clova_release_bundle_info(request: Request):
    """Metadata paket unduhan Clova-Xiaozhi-Simple-Release (KHUSUS preset clova_on_plus)."""
    req_id = resolve_request_id(request, prefix="req_clova_rel")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "LOGIN_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu untuk melihat paket unduhan Clova ON+.",
            req_id,
            action="clova_release_info",
            preset_id="clova_on_plus",
            user=None,
            ip=client_ip,
        )
    if not is_user_authorized(user, "clova_on_plus"):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akun Anda belum memiliki akses preset Clova ON+.",
            req_id,
            action="clova_release_info",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )
    from xiaozhi.services.clova_release_service import get_clova_release_bundle_info
    info = get_clova_release_bundle_info()
    info["request_id"] = req_id
    info["download_url"] = "/api/v1/flasher/clova/release-bundle/download"
    return JSONResponse(
        content=info,
        headers={
            "X-Request-ID": req_id,
            "X-Release-Scope": "clova_on_plus",
            "Cache-Control": "no-store, private",
        },
    )


@router.get("/api/v1/flasher/clova/release-bundle/download")
async def api_clova_release_bundle_download(request: Request):
    """
    Unduh paket ZIP Clova-Xiaozhi-Simple-Release (KHUSUS preset clova_on_plus).
    Disimpan di S3_BUCKET_PRIVATE (Pre-signed URL jangka pendek 5 menit) dengan fallback lokal.
    Tidak pernah mengakses atau mengekspose firmware preset ESP32.
    """
    req_id = resolve_request_id(request, prefix="req_clova_dl")
    client_ip = request.client.host if request.client else ""
    user = get_current_user(request)
    if not user:
        return _flasher_error(
            401,
            "LOGIN_REQUIRED",
            "Silakan masuk ke akun Anda terlebih dahulu untuk mengunduh paket Clova ON+.",
            req_id,
            action="clova_release_download",
            preset_id="clova_on_plus",
            user=None,
            ip=client_ip,
        )
    if not is_user_authorized(user, "clova_on_plus"):
        return _flasher_error(
            403,
            "LICENSE_REQUIRED",
            "Akses ditolak. Hanya pengguna dengan akses preset Clova ON+ yang dapat mengunduh paket ini.",
            req_id,
            action="clova_release_download",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )

    from xiaozhi.services.clova_release_service import get_clova_release_download_target
    try:
        kind, target, manifest = get_clova_release_download_target(expires_in=300)
    except FileNotFoundError as exc:
        return _flasher_error(
            503,
            "CLOVA_RELEASE_UNAVAILABLE",
            str(exc),
            req_id,
            action="clova_release_download",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )
    except Exception as exc:
        logger.exception("[%s] Error preparing Clova release download", req_id)
        return _flasher_error(
            500,
            "CLOVA_RELEASE_DOWNLOAD_ERROR",
            f"Gagal menyiapkan unduhan paket Clova ON+. (ID: {req_id})",
            req_id,
            action="clova_release_download",
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
        )

    ver = str(manifest.get("version") or "1.7.4")
    size_bytes = int(manifest.get("size_bytes") or 0)
    sha256 = str(manifest.get("sha256") or "")
    download_name = str(manifest.get("filename") or f"Clova-Xiaozhi-Simple-Release-v{ver}.zip")

    record_flasher_audit(
        request_id=req_id,
        action="clova_release_download",
        status_code=302 if kind == "presigned" else 200,
        preset_id="clova_on_plus",
        version=ver,
        user=user,
        ip=client_ip,
        bytes_sent=size_bytes,
        detail=f"backend={kind} filename={download_name}",
    )

    if kind == "presigned":
        return RedirectResponse(
            url=str(target),
            status_code=302,
            headers={
                "Cache-Control": "no-store, private",
                "X-Release-Scope": "clova_on_plus",
                "X-Release-Version": ver,
                "X-Request-ID": req_id,
            },
        )

    def _zip_chunk_iter():
        with target.open("rb") as fh:
            while True:
                chunk = fh.read(262144)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _zip_chunk_iter(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "Content-Length": str(target.stat().st_size),
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "X-Release-Scope": "clova_on_plus",
            "X-Release-Version": ver,
            "X-Release-SHA256": sha256,
            "X-Request-ID": req_id,
        },
    )


@router.get("/dokumentasi", response_class=HTMLResponse)
async def documentation_page(request: Request):
    user = get_current_user(request)
    return render(
        request,
        "documentation.html",
        {
            "user": user,
            "active_page": "documentation",
        },
    )


@router.get("/app-chronos", response_class=HTMLResponse)
@router.get("/chronos", response_class=HTMLResponse)
async def app_chronos_page(request: Request):
    user = get_current_user(request)
    return render(
        request,
        "app_chronos.html",
        {
            "user": user,
            "page": "app_chronos",
            "active_page": "app_chronos",
            "mcp_required": False,
        },
    )


@router.get("/profil", response_class=HTMLResponse)
async def profile_page(request: Request, mode: Optional[str] = "profile", sub: Optional[str] = "products"):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    token_info = store.get_xiaozhi_token_info(user["id"])
    token_hash = token_info.get("token_hash", "") if token_info else ""
    features = store.get_user_features(user["id"])
    mcp_status = mcp_status_payload(
        user["id"],
        token_saved=bool(token_info),
        token_preview=token_info.get("preview", "") if token_info else "",
        token_hash=token_hash,
    )
    mcp_slots_data = mcp_slots_payload(user["id"], store)
    user_tokens = store.list_user_xiaozhi_tokens(user["id"]) if hasattr(store, "list_user_xiaozhi_tokens") else []
    board_history = store.get_board_binding_history(user_id=user["id"], limit=50) if hasattr(store, "get_board_binding_history") else []

    persona_analysis = store.get_user_persona_analysis(user["id"])
    device_mac = store.get_user_mac_address(user["id"]) if hasattr(store, "get_user_mac_address") else None

    # Load MCP tool toggles for this user
    toggles = store.get_mcp_tool_toggles(user["id"]) if hasattr(store, "get_mcp_tool_toggles") else {}
    tools_catalog = []
    total_active = 0
    total_disabled = 0
    for tool_info in ALL_MCP_TOOLS_CATALOG:
        tool_name = tool_info["name"]
        is_enabled = toggles.get(tool_name, True)
        if tool_name in {"play_youtube_song", "play_playlist_song", "list_user_playlist", "get_playlist_top_played", "get_playlist_cache_status"} and not features.get("youtube_music", True):
            is_enabled = False
        if is_enabled:
            total_active += 1
        else:
            total_disabled += 1
        tools_catalog.append({
            **tool_info,
            "enabled": is_enabled,
        })

    return render(
        request,
        "profile.html",
        {
            "user": user,
            "features": features,
            "mcp_status": mcp_status,
            "mcp_slots": mcp_slots_data.get("slots", []),
            "mcp_multislot_allowed": mcp_slots_data.get("multislotAllowed", True),
            "user_tokens": user_tokens,
            "board_history": board_history,
            "persona_analysis": persona_analysis,
            "tools_catalog": tools_catalog,
            "total_tools": len(tools_catalog),
            "total_active": total_active,
            "total_disabled": total_disabled,
            "device_mac": device_mac,
            "active_page": "profile",
        },
    )



@router.post("/api/profile/scan-persona")
async def api_scan_persona(request: Request):
    user = get_current_user(request)
    if not user:
        return JSONResponse({"success": False, "message": "Unauthorized"}, status_code=401)
    store = get_store()
    analysis = store.get_user_persona_analysis(user["id"], force_refresh=True)
    return JSONResponse({
        "success": True,
        "message": "Profil persona dan karakter berhasil dipindai ulang via RAG Vector.",
        "analysis": analysis
    })

