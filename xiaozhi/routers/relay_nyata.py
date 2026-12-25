import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
from urllib.parse import urlsplit
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from xiaozhi.config import (
    REAL_RELAY_MAX_RELAYS,
    REAL_RELAY_POLL_INTERVAL_MS,
    REAL_RELAY_DEVICE_ONLINE_SECONDS,
)
from xiaozhi.core.utils import (
    clean_text,
    normalize_relay_client_id,
    normalize_relay_state,
    normalize_voice_command,
    parse_int_range,
    slugify_topic_part,
    utc_now,
)
from xiaozhi.dependencies import (
    get_current_user,
    get_store,
    render,
    require_user,
    validate_csrf,
    redirect_with_message,
)
from xiaozhi.services.mcp_service import is_mcp_connected
from xiaozhi.services.relay_control import (
    control_all_real_relays,
    control_real_relay,
    real_relay_page_payload,
    real_relay_status_payload,
)
from xiaozhi.services.relay_matching import (
    NUMBER_WORDS_MAP,
    _format_action_verb,
    detect_relay_action,
    match_real_relay_actions,
    match_real_relay_command,
    match_real_relay_for_target,
    match_real_relay_for_target_detailed,
    normalize_smart_text,
    smart_match_real_relay,
    smart_match_real_relay_commands,
    smart_match_real_relay_detailed,
    smart_match_real_relay_for_target,
)
from xiaozhi.database.models import RealRelayControlCommand, RealRelayDeviceStatusCommand

router = APIRouter()
_relay_device_last_broadcast: Dict[int, float] = {}


def _device_token_matches(room: dict, supplied_token: str) -> bool:
    """Fail closed unless the room has a configured per-device credential."""
    supplied_token = str(supplied_token or "")
    if not supplied_token:
        return False
    expected = str(room.get("api_token") or "")
    if expected and hmac.compare_digest(supplied_token, expected):
        return True
    expected_hash = str(room.get("api_token_hash") or "")
    supplied_hash = hashlib.sha256(supplied_token.encode("utf-8")).hexdigest()
    return bool(expected_hash) and hmac.compare_digest(supplied_hash, expected_hash)


def _gateway_internal_key() -> str:
    from xiaozhi.config import APP_SECRET_KEY
    return os.getenv("GATEWAY_INTERNAL_KEY", "").strip() or str(APP_SECRET_KEY or "")


def _relay_mqtt_device_credentials() -> tuple[str, str]:
    username = os.getenv("MQTT_DEVICE_USERNAME", "xiaozhi_device").strip() or "xiaozhi_device"
    password = os.getenv("MQTT_DEVICE_PASSWORD", "").strip()
    return username, password


@router.get("/relay-nyata", response_class=HTMLResponse)
async def relay_nyata_page(request: Request, mode: str = Query(default=None)):
    if mode in ("virtual", "simulasi"):
        return RedirectResponse("/simulasi-smarthome-virtual", status_code=303)
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    payload = real_relay_page_payload(user["id"])
    feature_settings = store.get_feature_settings(user["id"])
    virtual_enabled = bool(feature_settings.get("virtual_smarthome_enabled", True))
    quota = store.user_quota(user["id"])
    mqtt_device_user, mqtt_device_pass = _relay_mqtt_device_credentials()
    api_defaults = {
        "max_relays": REAL_RELAY_MAX_RELAYS,
        "poll_interval_ms": REAL_RELAY_POLL_INTERVAL_MS,
        "device_online_window_seconds": REAL_RELAY_DEVICE_ONLINE_SECONDS,
        "mqtt_device_username": mqtt_device_user,
        "mqtt_device_password": mqtt_device_pass,
    }
    return render(
        request,
        "relay_nyata.html",
        {
            "user": user,
            "rooms": payload["rooms"],
            "quota": quota,
            "api_defaults": api_defaults,
            "virtual_smarthome_enabled": virtual_enabled,
            "mcp_connected": is_mcp_connected(user["id"]),
            "message": request.query_params.get("message", ""),
            "active_page": "relay_nyata",
            "page": "relay_nyata",
            "active_mode": "real",
        },
    )


def generate_real_relay_api_config(nama_tempat: str) -> Dict[str, Any]:
    nama_tempat = clean_text(nama_tempat, max_len=80, min_len=2, field="Nama tempat")
    slug = slugify_topic_part(nama_tempat) if nama_tempat else "relay"
    suffix = secrets.token_hex(3)
    unique_slug = f"{slug}-{suffix}"
    return {
        "api_slug": unique_slug,
        "api_client_id": f"device-{unique_slug}",
        "api_token": secrets.token_urlsafe(32),
    }


def generate_relay_voice_commands(
    nama_tempat: str,
    nama_relay: str,
    relay_number: int,
    action_style: str = "nyala_mati",
    custom_verb_on: str = "",
    custom_verb_off: str = "",
) -> tuple[str, str]:
    """
    Generate natural, unique Indonesian voice commands for turning ON and OFF a relay device.
    Supports customizable action styles:
      - 'nyala_mati' : nyalakan / matikan (default)
      - 'buka_tutup' : buka / tutup
      - 'tarik_lepas': tarik / lepas
      - 'kunci'      : buka kunci / kunci
      - 'aktif_nonaktif': aktifkan / nonaktifkan
      - 'custom'     : custom_verb_on / custom_verb_off
    """
    room_clean = clean_text(nama_tempat or "ruangan", max_len=80, min_len=1, field="Nama tempat").lower().strip()
    relay_clean = clean_text(nama_relay or f"relay {relay_number}", max_len=80, min_len=1, field="Nama relay").lower().strip()

    # Normalize punctuation and special symbols
    room_norm = re.sub(r"[^a-zA-Z0-9\s]+", " ", room_clean).strip()
    relay_norm = re.sub(r"[^a-zA-Z0-9\s]+", " ", relay_clean).strip()

    # If the relay name already contains the room name, avoid repeating it
    if room_norm and room_norm in relay_norm:
        target = relay_norm
    elif room_norm:
        target = f"{relay_norm} {room_norm}"
    else:
        target = relay_norm or f"relay {relay_number}"

    target = re.sub(r"\s+", " ", target).strip()

    style = (action_style or "nyala_mati").lower().strip()
    if style == "buka_tutup":
        verb_on, verb_off = "buka", "tutup"
    elif style == "tarik_lepas":
        verb_on, verb_off = "tarik", "lepas"
    elif style == "kunci":
        verb_on, verb_off = "buka kunci", "kunci"
    elif style == "aktif_nonaktif":
        verb_on, verb_off = "aktifkan", "nonaktifkan"
    elif style == "custom" and (custom_verb_on or custom_verb_off):
        verb_on = custom_verb_on.strip() or "nyalakan"
        verb_off = custom_verb_off.strip() or "matikan"
    else:
        verb_on, verb_off = "nyalakan", "matikan"

    target_clean = target
    if verb_off and target_clean.startswith(f"{verb_off} "):
        cmd_off = target_clean
    else:
        cmd_off = f"{verb_off} {target_clean}".strip()

    if verb_on == "buka kunci" and target_clean.startswith("kunci "):
        cmd_on = f"buka {target_clean}".strip()
    elif verb_on and target_clean.startswith(f"{verb_on} "):
        cmd_on = target_clean
    else:
        cmd_on = f"{verb_on} {target_clean}".strip()

    return cmd_on, cmd_off


@router.post("/relay-nyata/toggle-simulasi")
async def toggle_simulasi(request: Request, csrf_token: str = Form(...)):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    validate_csrf(request, csrf_token, user)
    feature_settings = store.get_feature_settings(user["id"])
    current = bool(feature_settings.get("virtual_smarthome_enabled", True))
    store.set_feature_setting(user["id"], "virtual_smarthome_enabled", not current)
    status = "dinonaktifkan" if current else "diaktifkan"
    return redirect_with_message("/relay-nyata", f"Simulasi Smart Home Virtual {status}.")


@router.post("/api/relay-nyata/generate-api")
async def generate_api(request: Request):
    user = require_user(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    nama_tempat = str(body.get("nama_tempat", "")).strip()
    if not nama_tempat or len(nama_tempat) < 2:
        nama_tempat = "Ruangan Relay"
    try:
        config = generate_real_relay_api_config(nama_tempat)
    except Exception:
        slug = slugify_topic_part(nama_tempat) if nama_tempat else "relay"
        suffix = secrets.token_hex(3)
        config = {
            "api_slug": f"{slug}-{suffix}",
            "api_client_id": f"device-{slug}-{suffix}",
            "api_token": secrets.token_urlsafe(32),
        }
    return {"success": True, "config": config, **config}


@router.post("/relay-nyata/add")
async def add_relay_room(
    request: Request,
    csrf_token: str = Form(...),
    nama_tempat: str = Form(...),
    api_slug: str = Form(""),
    api_token: str = Form(""),
    api_client_id: str = Form(""),
):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    validate_csrf(request, csrf_token, user)

    # Check the account's current admin-configured limit before any side effects.
    quota = store.user_quota(user["id"])
    if quota.get("relay_rooms", {}).get("reached"):
        return redirect_with_message(
            "/relay-nyata",
            f"Batas perangkat Relay Nyata akun Anda ({quota.get('relay_rooms', {}).get('limit', 7)} ruangan) telah tercapai. "
            "Hubungi admin jika ingin menambah kuota."
        )

    try:
        form = await request.form()
        jumlah_relay = parse_int_range(form.get("jumlah_relay"), field="Jumlah relay", minimum=1, maximum=REAL_RELAY_MAX_RELAYS)
        relays = []
        for index in range(1, jumlah_relay + 1):
            nama_relay = str(form.get(f"relay_{index}_nama", "")).strip() or f"Relay {index}"
            voice_on = str(form.get(f"relay_{index}_on", "")).strip()
            voice_off = str(form.get(f"relay_{index}_off", "")).strip()
            action_style = str(form.get(f"relay_{index}_action_style", "nyala_mati")).strip()
            custom_on = str(form.get(f"relay_{index}_custom_on", "")).strip()
            custom_off = str(form.get(f"relay_{index}_custom_off", "")).strip()
            if not voice_on or not voice_off:
                auto_on, auto_off = generate_relay_voice_commands(
                    nama_tempat,
                    nama_relay,
                    index,
                    action_style=action_style,
                    custom_verb_on=custom_on,
                    custom_verb_off=custom_off,
                )
                voice_on = voice_on or auto_on
                voice_off = voice_off or auto_off
            relays.append({
                "relay_number": index,
                "nama_relay": nama_relay,
                "voice_command_on": voice_on,
                "voice_command_off": voice_off,
                "status": str(form.get(f"relay_{index}_status", "OFF")),
            })
        # Pastikan api_slug selalu unik di database
        clean_slug = slugify_topic_part(api_slug) if api_slug else ""
        if not clean_slug or store.find_relay_room_by_slug(clean_slug):
            base_slug = slugify_topic_part(nama_tempat) if nama_tempat else "relay"
            clean_slug = f"{base_slug}-{secrets.token_hex(3)}"
            while store.find_relay_room_by_slug(clean_slug):
                clean_slug = f"{base_slug}-{secrets.token_hex(3)}"
        
        api_slug = clean_slug
        if not api_token:
            api_token = secrets.token_urlsafe(32)
        if not api_client_id:
            api_client_id = f"device-{api_slug}"

        store.add_relay_room(user["id"], nama_tempat, api_slug, api_token, api_client_id, relays)
        feature_settings = store.get_feature_settings(user["id"])
        was_virtual_active = bool(feature_settings.get("virtual_smarthome_enabled", False))
        if was_virtual_active:
            store.set_feature_setting(user["id"], "virtual_smarthome_enabled", False)
        success_msg = f"Ruangan '{nama_tempat}' berhasil ditambahkan."
        if was_virtual_active:
            success_msg += " Simulasi Virtual otomatis dinonaktifkan agar perintah suara langsung mengontrol Relay Fisik."
        return redirect_with_message("/relay-nyata", success_msg)
    except Exception as exc:
        return redirect_with_message("/relay-nyata", f"Gagal: {exc}")


@router.post("/relay-nyata/update/{room_id}")
async def update_relay_room(
    request: Request,
    room_id: int,
    csrf_token: str = Form(...),
):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    validate_csrf(request, csrf_token, user)

    # 1. Pastikan simulasi virtual otomatis dinonaktifkan saat edit relay fisik
    feature_settings = store.get_feature_settings(user["id"])
    was_virtual_active = bool(feature_settings.get("virtual_smarthome_enabled", False))
    if was_virtual_active:
        store.set_feature_setting(user["id"], "virtual_smarthome_enabled", False)

    # 2. Pastikan ruangan milik user yang login
    existing_room = store.get_relay_room(user["id"], room_id)
    if not existing_room:
        return redirect_with_message("/relay-nyata", "Gagal: Ruangan tidak ditemukan atau Anda tidak memiliki akses.")

    try:
        form = await request.form()
        nama_tempat = str(form.get("nama_tempat", "")).strip()
        jumlah_relay = parse_int_range(form.get("jumlah_relay"), field="Jumlah relay", minimum=1, maximum=REAL_RELAY_MAX_RELAYS)
        relays = []
        for index in range(1, jumlah_relay + 1):
            nama_relay = str(form.get(f"relay_{index}_nama", "")).strip() or f"Relay {index}"
            voice_on = str(form.get(f"relay_{index}_on", "")).strip()
            voice_off = str(form.get(f"relay_{index}_off", "")).strip()
            action_style = str(form.get(f"relay_{index}_action_style", "nyala_mati")).strip()
            custom_on = str(form.get(f"relay_{index}_custom_on", "")).strip()
            custom_off = str(form.get(f"relay_{index}_custom_off", "")).strip()
            if not voice_on or not voice_off:
                auto_on, auto_off = generate_relay_voice_commands(
                    nama_tempat,
                    nama_relay,
                    index,
                    action_style=action_style,
                    custom_verb_on=custom_on,
                    custom_verb_off=custom_off,
                )
                voice_on = voice_on or auto_on
                voice_off = voice_off or auto_off
            relays.append({
                "relay_number": index,
                "nama_relay": nama_relay,
                "voice_command_on": voice_on,
                "voice_command_off": voice_off,
                "status": str(form.get(f"relay_{index}_status", "OFF")),
            })
        store.update_relay_room(user["id"], room_id, nama_tempat, relays)
        success_msg = f"Ruangan '{nama_tempat}' berhasil diperbarui."
        if was_virtual_active:
            success_msg += " Simulasi Virtual otomatis dinonaktifkan agar perintah suara langsung mengontrol Relay Fisik."
        return redirect_with_message("/relay-nyata", success_msg)
    except Exception as exc:
        return redirect_with_message("/relay-nyata", f"Gagal: {exc}")


@router.post("/relay-nyata/delete/{room_id}")
async def delete_relay_room(request: Request, room_id: int, csrf_token: str = Form(...)):
    user = get_current_user(request)
    if not user:
        return redirect_with_message("/login", "Silakan masuk terlebih dahulu.")
    store = get_store()
    validate_csrf(request, csrf_token, user)
    deleted = store.delete_relay_room(user["id"], room_id)
    return redirect_with_message("/relay-nyata", "Ruangan dihapus." if deleted else "Ruangan tidak ditemukan.")


@router.get("/api/relay-nyata/state")
async def relay_nyata_state(request: Request):
    user = require_user(request)
    payload = real_relay_status_payload(user["id"])
    return {"success": True, **payload}


@router.get("/api/relay-nyata/{room_id}/config")
async def relay_room_config(request: Request, room_id: int):
    user = require_user(request)
    store = get_store()
    room = store.get_relay_room(user["id"], room_id)
    if not room:
        raise HTTPException(status_code=404, detail="Ruangan tidak ditemukan.")
    base_url = str(request.base_url).rstrip("/")
    room["api_commands_url"] = f"{base_url}{room.get('api_commands_path', '')}"
    room["api_status_url"] = f"{base_url}{room.get('api_status_path', '')}"
    room["api_token_header"] = "X-Device-Token"
    return {"success": True, "room": room}


@router.post("/api/relay-nyata/control")
async def relay_nyata_control(request: Request, cmd: RealRelayControlCommand):
    user = require_user(request)
    store = get_store()

    # 1. Keamanan Mode: Tolak jika simulasi virtual sedang aktif
    feature_settings = store.get_feature_settings(user["id"])
    if bool(feature_settings.get("virtual_smarthome_enabled", True)):
        return JSONResponse({
            "success": False,
            "message": "Simulasi Smart Home Virtual sedang aktif. Nonaktifkan simulasi virtual terlebih dahulu untuk mengontrol relay fisik.",
        }, status_code=400)

    # 2. Keamanan Batas Sistem Relay
    if cmd.relay_number < 1 or cmd.relay_number > REAL_RELAY_MAX_RELAYS:
        return JSONResponse({
            "success": False,
            "message": f"Akses ditolak: Channel relay {cmd.relay_number} di luar batas yang diizinkan (1 s/d {REAL_RELAY_MAX_RELAYS}).",
        }, status_code=400)

    # 3. Keamanan Otorisasi Ruangan
    room = store.get_relay_room(user["id"], cmd.room_id)
    if not room:
        raise HTTPException(status_code=404, detail="Ruangan tidak ditemukan atau bukan milik akun Anda.")

    # 4. Keamanan Batas Ruangan: Pastikan relay terdaftar pada ruangan tersebut
    relay = next((r for r in room.get("relays", []) if r["relay_number"] == cmd.relay_number), None)
    if not relay:
        registered_numbers = [r["relay_number"] for r in room.get("relays", [])]
        return JSONResponse({
            "success": False,
            "message": f"Akses ditolak: Channel relay {cmd.relay_number} tidak terdaftar pada ruangan '{room.get('nama_tempat')}'. Ruangan ini hanya memiliki {len(registered_numbers)} relay terdaftar.",
        }, status_code=403)

    try:
        response = control_real_relay(user["id"], room, relay, cmd.command, source="web_ui")
        response["updated_room"] = store.get_relay_room(user["id"], cmd.room_id)
        return response
    except ValueError as exc:
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)


@router.post("/api/relay-nyata/room-control")
async def relay_nyata_room_control(request: Request):
    """Batch control all relays in a specific room (All ON / All OFF)."""
    user = require_user(request)
    store = get_store()

    # 1. Keamanan Mode: Tolak jika simulasi virtual sedang aktif
    feature_settings = store.get_feature_settings(user["id"])
    if bool(feature_settings.get("virtual_smarthome_enabled", True)):
        return JSONResponse({
            "success": False,
            "message": "Simulasi Smart Home Virtual sedang aktif. Nonaktifkan simulasi virtual terlebih dahulu untuk mengontrol relay fisik.",
        }, status_code=400)

    body = await request.json()
    room_id = body.get("room_id")
    command = str(body.get("command", "OFF")).upper()
    if not room_id:
        raise HTTPException(status_code=400, detail="room_id diperlukan.")

    room = store.get_relay_room(user["id"], int(room_id))
    if not room:
        raise HTTPException(status_code=404, detail="Ruangan tidak ditemukan atau bukan milik akun Anda.")

    results = [
        control_real_relay(user["id"], room, relay, command, source="web_ui")
        for relay in room.get("relays", [])
    ]
    failed = [item for item in results if not item.get("success")]
    updated_room = store.get_relay_room(user["id"], int(room_id))
    return {
        "success": not failed,
        "command": command,
        "failed_count": len(failed),
        "message": failed[0].get("message") if failed else f"Perintah {command} terkirim ke semua channel.",
        "updated_room": updated_room,
    }


@router.get("/api/relay-nyata/stream")
async def relay_nyata_stream(request: Request):
    """
    Real-time Server-Sent Events stream for 2-way live relay synchronization.
    Instantly pushes state updates triggered by XiaoZhi Voice Assistant (MCP),
    Web UI switches, or ESP32 hardware ACKs without polling.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Sesi tidak valid.")
    from xiaozhi.services.sse_service import stream_relay_events
    return StreamingResponse(
        stream_relay_events(user["id"], request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/device/relay/{api_slug}/commands")
async def device_relay_commands(request: Request, api_slug: str):
    store = get_store()
    auth_token = request.headers.get("X-Device-Token", "") or request.query_params.get("token", "")
    if not auth_token:
        raise HTTPException(status_code=400, detail="Token diperlukan.")
    owner = store.find_relay_room_by_slug(api_slug)
    if not owner:
        raise HTTPException(status_code=404, detail="API slug tidak ditemukan.")
    if not _device_token_matches(owner, auth_token):
        raise HTTPException(status_code=401, detail="Token perangkat tidak valid.")

    try:
        store.ack_relay_command(owner["user_id"], owner["room_id"])
    except Exception:
        pass

    # Broadcast status online ke SSE browser (dibatasi 5 detik per ruangan agar tidak banjir event)
    now_ts = time.time()
    room_id = owner["room_id"]
    last_broadcast = _relay_device_last_broadcast.get(room_id, 0.0)
    if (now_ts - last_broadcast) >= 5.0:
        _relay_device_last_broadcast[room_id] = now_ts
        try:
            from xiaozhi.services.sse_service import broadcast_relay_device_status
            broadcast_relay_device_status(
                user_id=owner["user_id"],
                room_id=room_id,
                connected=True,
                last_seen_at=utc_now(),
                device_label="ESP32 Terhubung",
            )
        except Exception:
            pass

    room = store.get_relay_room(owner["user_id"], owner["room_id"])
    commands = store.get_pending_relay_commands(owner["user_id"], owner["room_id"])
    relays = [
        {
            "relay": r["relay_number"],
            "name": r.get("nama_relay", f"Relay {r['relay_number']}"),
            "status": r.get("status", "OFF"),
            "desired_status": r.get("desired_status", r.get("status", "OFF")),
        }
        for r in (room.get("relays", []) if room else [])
    ]
    return {"success": True, "commands": commands, "relays": relays}


@router.post("/api/device/relay/{api_slug}/status")
async def device_relay_status(request: Request, api_slug: str, cmd: RealRelayDeviceStatusCommand):
    store = get_store()
    auth_token = cmd.token or request.headers.get("X-Device-Token", "")
    if not auth_token:
        raise HTTPException(status_code=400, detail="Token diperlukan.")
    owner = store.find_relay_room_by_slug(api_slug)
    if not owner:
        raise HTTPException(status_code=404, detail="API slug tidak ditemukan.")
    if not _device_token_matches(owner, auth_token):
        raise HTTPException(status_code=401, detail="Token perangkat tidak valid.")

    store.ack_relay_command(owner["user_id"], owner["room_id"], cmd.command_id)

    # If single relay was reported
    relay_num = cmd.relay or cmd.relay_number
    relay_st = cmd.status or cmd.command or cmd.state
    if relay_num and relay_st:
        try:
            st_clean = normalize_relay_state(str(relay_st))
            store.update_relay_status(owner["user_id"], owner["room_id"], int(relay_num), st_clean)
        except Exception:
            pass

    # If batch relays array was reported
    if cmd.relays:
        for r in cmd.relays:
            if isinstance(r, dict) and "relay" in r and "status" in r:
                try:
                    st_clean = normalize_relay_state(str(r["status"]))
                    store.update_relay_status(owner["user_id"], owner["room_id"], int(r["relay"]), st_clean)
                except Exception:
                    pass

    # 2-way broadcast: device is online and command acknowledged
    try:
        from xiaozhi.services.sse_service import broadcast_relay_device_status, broadcast_relay_update
        broadcast_relay_device_status(
            user_id=owner["user_id"],
            room_id=owner["room_id"],
            connected=True,
            last_seen_at=utc_now(),
            device_label="ESP32/8266 terhubung",
        )
        updated_room = store.get_relay_room(owner["user_id"], owner["room_id"])
        if updated_room:
            for r in updated_room.get("relays", []):
                broadcast_relay_update(
                    user_id=owner["user_id"],
                    room_id=owner["room_id"],
                    relay_number=r["relay_number"],
                    status=r.get("status", "OFF"),
                    source="device_ack",
                    room_name=updated_room.get("nama_tempat", ""),
                    relay_name=r.get("nama_relay", ""),
                    pending="",
                    desired=r.get("status", "OFF"),
                )
    except Exception:
        pass

    return {"success": True}


@router.post("/api/internal/relay/broadcast")
async def internal_relay_broadcast(request: Request):
    """
    Internal webhook called by gateway-go to notify Python's SSE stream
    whenever ESP32 polls commands or confirms hardware status.
    """
    internal_key = _gateway_internal_key()
    supplied_key = request.headers.get("X-Gateway-Internal-Key", "")
    if not internal_key or not supplied_key or not hmac.compare_digest(supplied_key, internal_key):
        raise HTTPException(status_code=401, detail="Akses internal ditolak.")

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"success": False, "detail": "JSON tidak valid"}, status_code=400)

    user_id = data.get("user_id")
    room_id = data.get("room_id")
    room_name = str(data.get("room_name", ""))
    relays = data.get("relays", [])
    connected = bool(data.get("connected", True))

    if not user_id or not room_id:
        return JSONResponse({"success": False, "detail": "user_id dan room_id diperlukan."}, status_code=400)

    try:
        from xiaozhi.services.sse_service import broadcast_relay_device_status, broadcast_relay_update
        last_seen_at = utc_now() if connected else ""
        device_label = "ESP32 Terhubung" if connected else "ESP32 Terputus"
        if not connected:
            last_room = await asyncio.to_thread(get_store().get_relay_room, int(user_id), int(room_id))
            if last_room:
                last_seen_at = str(last_room.get("device_last_seen_at") or "")
        broadcast_relay_device_status(
            user_id=int(user_id),
            room_id=int(room_id),
            connected=connected,
            last_seen_at=last_seen_at,
            device_label=device_label,
        )

        for r in (relays if connected else []):
            if isinstance(r, dict) and "relay" in r:
                r_num = int(r["relay"])
                r_status = str(r.get("status", "OFF")).upper()
                r_name = str(r.get("name", f"Relay {r_num}"))
                r_desired = str(r.get("desired_status", r_status)).upper()
                broadcast_relay_update(
                    user_id=int(user_id),
                    room_id=int(room_id),
                    relay_number=r_num,
                    status=r_status,
                    source="device_ack",
                    room_name=room_name,
                    relay_name=r_name,
                    pending="",
                    desired=r_desired,
                )
    except Exception as exc:
        return JSONResponse({"success": False, "detail": str(exc)}, status_code=500)

    return {"success": True}


@router.post("/api/internal/mqtt/event")
async def internal_mqtt_gateway_event(request: Request):
    """Persist gateway MQTT connection and device diagnostic events."""
    internal_key = _gateway_internal_key()
    supplied_key = request.headers.get("X-Gateway-Internal-Key", "")
    if not internal_key or not supplied_key or not hmac.compare_digest(supplied_key, internal_key):
        raise HTTPException(status_code=401, detail="Akses internal ditolak.")

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"success": False, "detail": "JSON tidak valid"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"success": False, "detail": "Payload harus berupa objek JSON."}, status_code=400)

    event_type = str(data.get("event_type") or "").strip().lower()
    allowed_events = {
        "broker_connecting",
        "broker_connected",
        "broker_connection_lost",
        "broker_connect_timeout",
        "broker_connect_failed",
        "broker_publish_failed",
        "device_online",
        "device_offline",
        "device_error",
    }
    if event_type not in allowed_events:
        return JSONResponse({"success": False, "detail": "Jenis event MQTT tidak dikenal."}, status_code=400)

    raw_broker = str(data.get("broker_url") or "")
    broker_url = ""
    try:
        parsed_broker = urlsplit(raw_broker)
        if parsed_broker.hostname:
            host = parsed_broker.hostname
            if ":" in host:
                host = f"[{host}]"
            if parsed_broker.port:
                host = f"{host}:{parsed_broker.port}"
            broker_url = f"{parsed_broker.scheme}://{host}"[:255]
    except ValueError:
        pass

    error_events = {
        "broker_connection_lost",
        "broker_connect_timeout",
        "broker_connect_failed",
        "broker_publish_failed",
        "device_error",
    }
    severity = "error" if event_type in error_events else ("warning" if event_type == "device_offline" else "info")
    event = {
        "event_type": event_type,
        "severity": severity,
        "connected": bool(data.get("connected", False)),
        "broker_url": broker_url,
        "detail": str(data.get("detail") or "")[:2000],
        "slug": str(data.get("slug") or "")[:100],
        "topic": str(data.get("topic") or "")[:255],
        "cmd_id": str(data.get("cmd_id") or "")[:128],
    }
    try:
        await asyncio.to_thread(get_store().record_mqtt_gateway_event, event)
    except Exception:
        return JSONResponse({"success": False, "detail": "Gagal menyimpan event MQTT."}, status_code=500)

    return {"success": True}


from xiaozhi.routers.relay_project_zip import (
    download_arduino_project_zip as download_arduino_project_zip,
    router as project_zip_router,
)

router.include_router(project_zip_router)
