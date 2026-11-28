"""Administrator API for MCP connection state and tool visibility."""

from fastapi import APIRouter, Form, HTTPException, Request

from xiaozhi.config import ALL_MCP_TOOLS_CATALOG
from xiaozhi.dependencies import get_store, require_admin, validate_csrf
from xiaozhi.services.mcp_service import (
    cancel_mcp_bridges,
    clear_mcp_state,
    mcp_bridge_tasks,
    mcp_connection_states,
    mcp_state_lock,
    set_mcp_connection_state,
    signal_mcp_reload,
)

router = APIRouter()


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

