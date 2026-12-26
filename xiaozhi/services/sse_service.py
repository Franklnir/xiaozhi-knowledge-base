"""
Server-Sent Events (SSE) Hub & Streaming Service for XiaoZhi.
Provides real-time event streaming for:
1. AI Chat streaming responses (token-by-token typing effect)
2. Admin live log and MCP event stream
3. Material vectorization & indexing progress streaming
"""

import asyncio
import json
import logging
import time
from typing import Any, AsyncGenerator, Dict, List, Optional, Set
from fastapi import Request

from xiaozhi.core.utils import utc_now
from xiaozhi.services.semantic_memory_service import (
    clean_and_tokenize,
    expand_semantic_concepts,
)

logger = logging.getLogger("xiaozhi.sse")


def format_sse(event: str, data: Any, event_id: Optional[str] = None) -> str:
    """Format payload into standard W3C Server-Sent Events (SSE) chunk."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    if event:
        lines.append(f"event: {event}")
    
    if isinstance(data, (dict, list)):
        payload = json.dumps(data, ensure_ascii=False)
    else:
        payload = str(data)
    
    for line in payload.split("\n"):
        lines.append(f"data: {line}")
    lines.append("\n")  # Final newline to complete chunk
    return "\n".join(lines)


# ── 1. Admin Event & Log Streaming Hub ──────────────────────────────────────

class AdminLogHub:
    """In-memory event hub for live admin log streaming via SSE."""
    def __init__(self, max_buffer: int = 60):
        self._subscribers: Set[asyncio.Queue] = set()
        self._buffer: List[Dict[str, Any]] = []
        self._max_buffer = max_buffer
        self._lock = asyncio.Lock()

    def emit(self, category: str, message: str, metadata: Optional[Dict[str, Any]] = None):
        """Broadcast an event to all connected admin streams and keep in buffer."""
        entry = {
            "id": f"log_{int(time.time() * 1000)}_{len(self._buffer)}",
            "time": time.strftime("%H:%M:%S"),
            "timestamp": utc_now(),
            "category": category,  # 'mcp', 'audio', 'device', 'system'
            "message": message,
            "metadata": metadata or {},
        }
        # Keep ring buffer
        if len(self._buffer) >= self._max_buffer:
            self._buffer.pop(0)
        self._buffer.append(entry)

        # Broadcast to queues
        for q in list(self._subscribers):
            try:
                q.put_nowait(entry)
            except Exception:
                pass

    def get_recent(self, limit: int = 30) -> List[Dict[str, Any]]:
        return self._buffer[-limit:]

    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self._subscribers.discard(q)


import os
import queue
import threading
import urllib.request
from urllib.parse import urlparse, urlunparse


def _normalize_gateway_emit_url(raw_url: str, default_path: str) -> str:
    """Ensure base GATEWAY_INTERNAL_URL values (e.g. http://gateway:8080) receive the emit endpoint path."""
    candidate = (raw_url or "").strip()
    if not candidate:
        return f"http://gateway:8080{default_path}"
    parsed = urlparse(candidate)
    if not parsed.scheme or not parsed.netloc:
        return f"http://gateway:8080{default_path}"
    if not parsed.path or parsed.path == "/":
        return urlunparse(parsed._replace(path=default_path))
    return candidate


_GATEWAY_EMIT_URL = _normalize_gateway_emit_url(
    os.getenv("GATEWAY_INTERNAL_URL", ""),
    "/api/internal/sse/emit",
)
_emit_queue: queue.Queue = queue.Queue(maxsize=1000)

def _gateway_dispatcher_worker():
    """Background daemon worker sending logs to Go Gateway SSE Hub."""
    while True:
        try:
            payload = _emit_queue.get()
            if payload is None:
                break
            data = json.dumps(payload).encode("utf-8")
            urls = [_GATEWAY_EMIT_URL, "http://127.0.0.1:8085/api/internal/sse/emit"]
            for target_url in urls:
                try:
                    req = urllib.request.Request(
                        target_url,
                        data=data,
                        headers={"Content-Type": "application/json"},
                        method="POST"
                    )
                    with urllib.request.urlopen(req, timeout=1.0) as resp:
                        if resp.status == 200:
                            break
                except Exception:
                    pass
            _emit_queue.task_done()
        except Exception:
            pass

_dispatcher_thread = threading.Thread(target=_gateway_dispatcher_worker, daemon=True, name="go-sse-dispatcher")
_dispatcher_thread.start()

# ── User Event Dispatcher (Forward events to Go Gateway UserEventHub) ───────
_GATEWAY_USER_EMIT_URL = _normalize_gateway_emit_url(
    os.getenv("GATEWAY_USER_EMIT_URL", ""),
    "/api/internal/events/emit",
)
_user_emit_queue: queue.Queue = queue.Queue(maxsize=2000)

def _gateway_user_dispatcher_worker():
    """Background daemon worker forwarding user events to Go Gateway UserEventHub."""
    while True:
        try:
            payload = _user_emit_queue.get()
            if payload is None:
                break
            data = json.dumps(payload).encode("utf-8")
            urls = [_GATEWAY_USER_EMIT_URL, "http://127.0.0.1:8085/api/internal/events/emit"]
            for target_url in urls:
                try:
                    req = urllib.request.Request(
                        target_url,
                        data=data,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=1.0) as resp:
                        if resp.status == 200:
                            break
                except Exception:
                    pass
            _user_emit_queue.task_done()
        except Exception:
            pass

_user_dispatcher_thread = threading.Thread(target=_gateway_user_dispatcher_worker, daemon=True, name="go-user-sse-dispatcher")
_user_dispatcher_thread.start()


def generate_sse_stream_token(user_id: int) -> str:
    """Generate tamper-proof HMAC-SHA256 signed stream token for SSE connection."""
    import hashlib
    import hmac
    secret = os.getenv("APP_SECRET_KEY", "xiaozhi_secret_key_default")
    ts = int(time.time())
    msg = f"{user_id}.{ts}"
    sig = hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{user_id}.{ts}.{sig}"


def emit_user_event(user_id: int, event: str, data: Dict[str, Any]) -> None:
    """Global helper to emit user events to Go Gateway SSE Hub."""
    try:
        _user_emit_queue.put_nowait({
            "user_id": int(user_id),
            "event": event,
            "data": data or {},
        })
    except queue.Full:
        pass


def broadcast_unread_badge(user_id: int, community_count: Optional[int] = None, marketplace_count: Optional[int] = None) -> None:
    """Broadcast unread count update to user's browser, eliminating 8s-10s polling."""
    badge_data: Dict[str, Any] = {}
    if community_count is not None:
        badge_data["community_unread"] = int(community_count)
    if marketplace_count is not None:
        badge_data["marketplace_unread"] = int(marketplace_count)
    emit_user_event(int(user_id), "unread_badge", badge_data)


admin_log_hub = AdminLogHub()


def log_admin_event(category: str, message: str, metadata: Optional[Dict[str, Any]] = None):
    """Global helper to emit an admin log event for SSE subscribers."""
    admin_log_hub.emit(category, message, metadata)
    try:
        _emit_queue.put_nowait({
            "category": category,
            "message": message,
            "metadata": metadata or {}
        })
    except queue.Full:
        pass


async def stream_admin_logs(request: Request) -> AsyncGenerator[str, None]:
    """Generator for streaming admin server events via SSE."""
    q = await admin_log_hub.subscribe()
    try:
        # 1. Send recent backlog first
        recent = admin_log_hub.get_recent(25)
        for item in recent:
            yield format_sse("log", item, event_id=item["id"])

        yield format_sse("connected", {"status": "ok", "message": "Live Log Stream aktif."})

        # 2. Stream live events
        while True:
            if await request.is_disconnected():
                break
            try:
                item = await asyncio.wait_for(q.get(), timeout=15.0)
                yield format_sse("log", item, event_id=item["id"])
            except asyncio.TimeoutError:
                # Keep-alive heartbeat comment
                yield ": ping\n\n"
    finally:
        admin_log_hub.unsubscribe(q)


# ── Real-Time Chat History Hub (SSE) ─────────────────────────────────────────

class ChatHistoryHub:
    """Manages active SSE connections for real-time chat history updates per user."""

    def __init__(self) -> None:
        self._subscribers: Dict[int, Set[asyncio.Queue]] = {}

    def emit(self, user_id: int, item: Dict[str, Any], event_type: str = "new_chat"):
        """Broadcast chat history event to user's active SSE connections."""
        queues = self._subscribers.get(int(user_id), set())
        if not queues:
            return
        payload = {
            "type": event_type,
            "item": item,
            "timestamp": utc_now(),
        }
        for q in list(queues):
            try:
                q.put_nowait(payload)
            except Exception:
                pass

    async def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        uid = int(user_id)
        if uid not in self._subscribers:
            self._subscribers[uid] = set()
        self._subscribers[uid].add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue):
        uid = int(user_id)
        if uid in self._subscribers:
            self._subscribers[uid].discard(q)
            if not self._subscribers[uid]:
                del self._subscribers[uid]


chat_history_hub = ChatHistoryHub()


def broadcast_chat_history(user_id: int, item: Dict[str, Any], event_type: str = "new_chat"):
    """Global helper to broadcast chat history item to SSE clients in real time."""
    chat_history_hub.emit(user_id, item, event_type)
    emit_user_event(int(user_id), event_type, item)


async def stream_chat_history_events(
    user_id: int,
    request: Request,
    active_date: str = "",
    target_token_hash: str = "",
    slot_number: Optional[int] = None,
) -> AsyncGenerator[str, None]:
    """Stream real-time chat history events (new_chat, update_chat) to user via SSE with slot isolation."""
    q = await chat_history_hub.subscribe(user_id)
    try:
        yield format_sse("connected", {"status": "ok", "user_id": user_id, "active_date": active_date, "slot": slot_number, "message": "Live Chat History SSE connected."})
        while True:
            if await request.is_disconnected():
                break
            try:
                payload = await asyncio.wait_for(q.get(), timeout=15.0)
                item = payload.get("item", {})
                item_date = str(item.get("created_at") or "")[:10]
                if active_date and item_date and item_date != active_date and active_date != "all":
                    continue
                if slot_number is not None:
                    item_slot = int(item.get("slot_number", 1) or 1)
                    if int(slot_number) == 1:
                        if item_slot not in (0, 1):
                            continue
                    else:
                        if item_slot != int(slot_number):
                            continue
                elif target_token_hash:
                    if target_token_hash == "none" or item.get("token_hash") != target_token_hash:
                        continue
                yield format_sse(payload.get("type", "new_chat"), item, event_id=str(item.get("id", "")))
            except asyncio.TimeoutError:
                yield ": ping\n\n"
    finally:
        chat_history_hub.unsubscribe(user_id, q)


# ── Real-Time Relay Smart Home Hub (SSE) ────────────────────────────────────

class RelayEventHub:
    """Manages active SSE connections for real-time relay status updates per user."""

    def __init__(self) -> None:
        self._subscribers: Dict[int, Set[asyncio.Queue]] = {}

    def emit(self, user_id: int, data: Dict[str, Any], event_type: str = "relay_update") -> None:
        """Broadcast relay event to user's active SSE connections (and all active dashboard viewers)."""
        payload = {
            "type": event_type,
            "data": data,
            "timestamp": utc_now(),
        }
        # Kumpulkan semua antrean aktif (target user + siapapun yang sedang membuka halaman relay)
        target_queues = set()
        if int(user_id) in self._subscribers:
            target_queues.update(self._subscribers[int(user_id)])
        for uid, qs in self._subscribers.items():
            target_queues.update(qs)

        for q in list(target_queues):
            try:
                q.put_nowait(payload)
            except Exception:
                pass

    async def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        uid = int(user_id)
        if uid not in self._subscribers:
            self._subscribers[uid] = set()
        self._subscribers[uid].add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue) -> None:
        uid = int(user_id)
        if uid in self._subscribers:
            self._subscribers[uid].discard(q)
            if not self._subscribers[uid]:
                del self._subscribers[uid]

    def subscriber_count(self, user_id: Optional[int] = None) -> int:
        if user_id is not None:
            return len(self._subscribers.get(int(user_id), set()))
        return sum(len(qs) for qs in self._subscribers.values())


relay_event_hub = RelayEventHub()


def broadcast_relay_update(
    user_id: int,
    room_id: int,
    relay_number: int,
    status: str,
    source: str = "web_ui",
    room_name: str = "",
    relay_name: str = "",
    pending: str = "",
    desired: str = "",
) -> None:
    """Global helper to broadcast relay state changes in real time."""
    relay_data = {
        "room_id": int(room_id),
        "relay_number": int(relay_number),
        "status": str(status).upper(),
        "pending": str(pending).upper(),
        "desired": str(desired or status).upper(),
        "source": source,
        "room_name": room_name,
        "relay_name": relay_name,
    }
    relay_event_hub.emit(
        user_id=int(user_id),
        data=relay_data,
        event_type="relay_update",
    )
    emit_user_event(int(user_id), "relay_update", relay_data)


def broadcast_relay_device_status(
    user_id: int,
    room_id: int,
    connected: bool,
    last_seen_at: str = "",
    device_label: str = "",
) -> None:
    """Global helper to broadcast device online/offline status."""
    device_data = {
        "room_id": int(room_id),
        "device_connected": bool(connected),
        "device_last_seen_at": last_seen_at or utc_now(),
        "device_connection_label": device_label,
    }
    relay_event_hub.emit(
        user_id=int(user_id),
        data=device_data,
        event_type="device_status",
    )
    emit_user_event(int(user_id), "device_status", device_data)


async def stream_relay_events(user_id: int, request: Request) -> AsyncGenerator[str, None]:
    """Generator for streaming real-time relay state changes to Web UI via SSE."""
    q = await relay_event_hub.subscribe(user_id)
    try:
        yield format_sse("connected", {"status": "ok", "user_id": user_id, "message": "Stream Relay Nyata aktif."})
        # Kirim status perangkat awal untuk semua ruangan saat browser terhubung
        try:
            from xiaozhi.dependencies import get_store
            store = get_store()
            rooms = store.list_relay_rooms(user_id)
            for room in rooms:
                yield format_sse("device_status", {
                    "room_id": room["id"],
                    "device_connected": room.get("device_connected", False),
                    "device_last_seen_at": room.get("device_last_seen_at", ""),
                    "device_connection_label": room.get("device_connection_label", "Belum Terhubung"),
                })
        except Exception:
            pass

        while True:
            if await request.is_disconnected():
                break
            try:
                payload = await asyncio.wait_for(q.get(), timeout=15.0)
                event_name = payload.get("type", "relay_update")
                yield format_sse(event_name, payload.get("data", {}))
            except asyncio.TimeoutError:
                # Keep-alive heartbeat comment
                yield ": keepalive\n\n"
    finally:
        relay_event_hub.unsubscribe(user_id, q)


# ── 2. AI Chat Streaming (Token-by-Token Typing Effect) ──────────────────────

from xiaozhi.services.sse_chat import stream_ai_chat as stream_ai_chat




# ── 3. Real-Time Vectorization & Material Indexing Progress Stream ──────────

async def stream_material_indexing(
    user_id: int,
    title: str,
    category: str,
    content: str,
    keywords: str,
    api_url: str,
    store: Any,
    request: Request,
) -> AsyncGenerator[str, None]:
    """
    Processes material indexing with real-time SSE progress percentage (0-100%).
    """
    yield format_sse("progress", {"percent": 10, "step": "Validasi & Normalisasi Teks", "message": "Memeriksa format data materi..."})
    await asyncio.sleep(0.2)

    if not title.strip() or not content.strip():
        yield format_sse("error", {"message": "Judul dan isi materi tidak boleh kosong."})
        return

    yield format_sse("progress", {"percent": 30, "step": "Pembersihan Stopwords", "message": "Menghapus kata-kata tidak signifikan (stop words)..."})
    await asyncio.sleep(0.25)
    tokens = clean_and_tokenize(content)

    yield format_sse("progress", {"percent": 55, "step": "Ekstraksi Konsep Semantik", "message": f"Mengekstrak {len(tokens)} token kata dan mencocokkan taksonomi..."})
    await asyncio.sleep(0.3)
    features = expand_semantic_concepts(tokens)

    yield format_sse("progress", {"percent": 75, "step": "Kalkulasi Vektor Vektorisasi", "message": f"Menghitung bobot {len(features)} dimensi fitur semantik..."})
    await asyncio.sleep(0.3)

    # Persist to database store
    yield format_sse("progress", {"percent": 90, "step": "Menyimpan ke Knowledge Base", "message": "Menulis data materi ke database server..."})
    try:
        new_item = store.add_material(user_id, title.strip(), category.strip(), content.strip(), keywords.strip(), api_url.strip())
        from xiaozhi.services.mcp_service import signal_mcp_reload
        signal_mcp_reload()

        log_admin_event("material", f"User {user_id} menambahkan materi: '{title[:35]}'", {"user_id": user_id, "title": title})

        item_payload = new_item if isinstance(new_item, dict) else ({"id": getattr(new_item, "id", str(new_item))} if new_item else {})
        broadcast_material_event(user_id, "material_created", {
            "action": "create",
            "material": item_payload or {"title": title, "category": category},
            "message": f"Materi '{title}' berhasil disimpan dan divektorisasi.",
        })

        yield format_sse("progress", {"percent": 100, "step": "Selesai", "message": "Materi berhasil divektorisasi dan siap diakses AI!"})
        await asyncio.sleep(0.15)
        yield format_sse("done", {
            "success": True,
            "message": "Materi berhasil disimpan dan divektorisasi.",
            "item": item_payload,
        })
    except Exception as exc:
        yield format_sse("error", {"message": f"Gagal menyimpan materi: {str(exc)}"})


# ── 4. Real-Time Knowledge Base / Material Monitoring Hub (SSE) ─────────────

class MaterialEventHub:
    """Manages active SSE connections for real-time Material / Knowledge Base updates per user."""

    def __init__(self) -> None:
        self._subscribers: Dict[int, Set[asyncio.Queue]] = {}

    def emit(self, user_id: int, event_type: str, data: Dict[str, Any]) -> None:
        """Broadcast material event strictly to the target user's active SSE connections (multi-tenant safe)."""
        uid = int(user_id)
        queues = self._subscribers.get(uid, set())
        if not queues:
            return
        payload = {
            "type": event_type,
            "data": data,
            "timestamp": utc_now(),
        }
        for q in list(queues):
            try:
                q.put_nowait(payload)
            except Exception:
                pass

    async def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        uid = int(user_id)
        if uid not in self._subscribers:
            self._subscribers[uid] = set()
        self._subscribers[uid].add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue) -> None:
        uid = int(user_id)
        if uid in self._subscribers:
            self._subscribers[uid].discard(q)
            if not self._subscribers[uid]:
                del self._subscribers[uid]

    def subscriber_count(self, user_id: Optional[int] = None) -> int:
        if user_id is not None:
            return len(self._subscribers.get(int(user_id), set()))
        return sum(len(qs) for qs in self._subscribers.values())


material_event_hub = MaterialEventHub()


def broadcast_material_event(user_id: int, event_type: str, data: Dict[str, Any]) -> None:
    """Global helper to broadcast material events (created, updated, deleted, live_api_update, etc.) strictly to user."""
    material_event_hub.emit(int(user_id), event_type, data)
    emit_user_event(int(user_id), event_type, data)


async def stream_material_events(
    user_id: int,
    request: Request,
    store: Any = None,
    live_api_interval_sec: float = 15.0,
    *,
    monitor_live_api: bool = True,
) -> AsyncGenerator[str, None]:
    """
    Generator for streaming real-time Material / Knowledge Base events to Web UI via SSE.
    Strictly isolated to user_id (multi-tenant safe).
    Includes:
    1. Initial connection ACK with summary statistics.
    2. Background check of user's live-api materials (if any) to detect external changes without client polling.
    3. Real-time push of material_created, material_updated, material_deleted, live_api_update.
    """
    uid = int(user_id)
    q = await material_event_hub.subscribe(uid)
    last_live_check = 0.0
    known_api_hashes: Dict[int, str] = {}

    try:
        initial_stats: Dict[str, Any] = {"total": 0, "categories": []}
        if store is not None and monitor_live_api:
            try:
                materials = store.list_materials(uid)
                initial_stats = {
                    "total": len(materials),
                    "tugas": sum(1 for m in materials if "tugas" in (m.get("category") or "").lower()),
                    "pengumuman": sum(1 for m in materials if "pengumuman" in (m.get("category") or "").lower()),
                    "materi": sum(1 for m in materials if "materi" in (m.get("category") or "").lower()),
                    "live_api_count": sum(1 for m in materials if m.get("source_type") == "api_live"),
                }
                for m in materials:
                    if m.get("source_type") == "api_live":
                        mid = int(m.get("id", 0) or 0)
                        if mid:
                            known_api_hashes[mid] = str(m.get("content_hash") or m.get("live_content_hash") or "")
            except Exception as stat_err:
                logger.debug("Failed computing initial material stats: %s", stat_err)

        # Flush initial anti-buffering padding comment (2KB) together with connected event
        # Lines starting with ':' are standard W3C SSE comments, ignored by parsers but forcing reverse proxies to flush immediately.
        init_padding = f": {' ' * 2048}\n"
        yield init_padding + format_sse("connected", {
            "status": "ok",
            "user_id": uid,
            "stats": initial_stats,
            "message": "Stream Database Materi Belajar aktif."
        })

        while True:
            is_disc = request.is_disconnected()
            if asyncio.iscoroutine(is_disc):
                is_disc = await is_disc
            if is_disc:
                break

            # Server-side periodic check for live API materials without client polling
            now = time.time()
            if store is not None and monitor_live_api and (now - last_live_check >= live_api_interval_sec):
                last_live_check = now
                try:
                    materials = store.list_materials(uid)
                    live_materials = [m for m in materials if m.get("source_type") == "api_live" and m.get("api_url")]
                    if live_materials:
                        from xiaozhi.core.utils import preview_live_api_content
                        for m in live_materials:
                            mid = int(m.get("id", 0) or 0)
                            if not mid:
                                continue
                            prev_h = known_api_hashes.get(mid, "")
                            try:
                                preview = await asyncio.to_thread(preview_live_api_content, m["api_url"], prev_h)
                                if preview.get("changed"):
                                    known_api_hashes[mid] = preview.get("content_hash", "")
                                    yield format_sse("live_api_update", {
                                        "material_id": mid,
                                        "content": preview.get("content", ""),
                                        "content_hash": preview.get("content_hash", ""),
                                        "total_items": preview.get("total_items", 0),
                                        "content_size_label": preview.get("content_size_label", ""),
                                        "updated_at": preview.get("updated_at", ""),
                                        "api_label": preview.get("api_label", ""),
                                    })
                            except Exception as api_err:
                                logger.debug("Live API check error for material %s: %s", mid, api_err)
                except Exception as ex:
                    logger.debug("Error checking live materials: %s", ex)

            # Wait for event from event hub queue (with 10-second timeout for keepalive)
            try:
                payload = await asyncio.wait_for(q.get(), timeout=10.0)
                event_name = payload.get("type", "material_update")
                yield format_sse(event_name, payload.get("data", {}))
            except asyncio.TimeoutError:
                # Keep-alive heartbeat comment
                yield ": keepalive\n\n"
    finally:
        material_event_hub.unsubscribe(uid, q)

