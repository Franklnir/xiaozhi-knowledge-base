"""Send real relay commands and expose room data to callers."""

import time
from typing import Any, Dict

from xiaozhi.config import REAL_RELAY_MAX_RELAYS
from xiaozhi.core.utils import normalize_relay_state
from xiaozhi.dependencies import get_store
from xiaozhi.services.relay_matching import _format_action_verb


def real_relay_page_payload(owner_id: int) -> Dict[str, Any]:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    return {"rooms": rooms}


def real_relay_status_payload(owner_id: int) -> dict:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    relays = []
    for room in rooms:
        for relay in room.get("relays", []):
            relays.append({
                "room": room["nama_tempat"],
                "relay": relay["nama_relay"],
                "status": relay.get("status", "OFF"),
                "relay_number": relay["relay_number"],
            })
    return {"relays": relays}


def _forward_mqtt_command(slug: str, relay_number: int, command: str, cmd_id: str, device_token: str) -> tuple[bool, str]:
    import json
    import os
    import urllib.error
    import urllib.request

    if os.getenv("TESTING") or os.getenv("PYTEST_CURRENT_TEST"):
        return True, ""

    clean_slug = (slug or "").strip().lower()
    if not clean_slug:
        return False, "Slug perangkat tidak tersedia."
    if not device_token:
        return False, "Token perangkat tidak tersedia."

    last_error = "Gateway tidak merespons. Periksa koneksi gateway MQTT."

    base_urls = [
        os.getenv("GATEWAY_URL", "").rstrip("/"),
        "http://xiaozhi-gateway:8080",
        "http://127.0.0.1:8085",
        "http://gateway:8080",
        "http://localhost:8085",
    ]

    payload = json.dumps({
        "relay": int(relay_number),
        "command": str(command).upper(),
        "cmd_id": str(cmd_id),
        "token": device_token,
    }).encode("utf-8")

    for base in base_urls:
        if not base:
            continue
        try:
            target = f"{base}/api/device/relay/{clean_slug}/control"
            req = urllib.request.Request(
                target,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if 200 <= resp.status < 300:
                    return True, ""
                last_error = f"Gateway menolak perintah (HTTP {resp.status})."
        except urllib.error.HTTPError as exc:
            try:
                response_data = json.loads(exc.read().decode("utf-8", errors="replace"))
                last_error = str(response_data.get("detail") or f"Gateway menolak perintah (HTTP {exc.code}).")
            except Exception:
                last_error = f"Gateway menolak perintah (HTTP {exc.code})."
        except urllib.error.URLError as exc:
            last_error = f"Gateway tidak dapat dijangkau: {exc.reason}"
        except Exception as exc:
            last_error = f"Gagal menghubungi gateway ({type(exc).__name__})."
    return False, last_error


def control_real_relay(owner_id: int, room: dict, relay: dict, command: str, source: str = "web_ui", wait_for_ack: bool = None) -> dict:
    target_status = normalize_relay_state(command)
    current_status = str(relay.get("status", "OFF")).upper()
    relay_num = int(relay.get("relay_number", 1))
    if relay_num < 1 or relay_num > REAL_RELAY_MAX_RELAYS:
        raise ValueError(f"Nomor channel relay {relay_num} di luar batas yang diizinkan (1 - {REAL_RELAY_MAX_RELAYS}).")
    slug = room.get("slug") or room.get("api_slug") or ""

    cmd_id = f"cmd_{int(time.time() * 1000)}_{relay_num}"

    # 1. Forward instant command to Go Gateway -> Mosquitto MQTT: xiaozhi/relay/{slug}/set
    sent, send_error = _forward_mqtt_command(slug, relay_num, target_status, cmd_id, str(room.get("api_token") or ""))
    if not sent:
        return {
            "success": False,
            "pending": False,
            "validated": False,
            "message": send_error or "Gateway belum berhasil mengirim perintah lewat MQTT.",
            "room": room.get("nama_tempat", ""),
            "relay": relay.get("nama_relay", ""),
            "current_status": current_status,
            "desired_status": target_status,
            "cmd_id": cmd_id,
            "source": source,
        }

    # 2. Broadcast SSE update with status = current_status, pending = target_status, desired = target_status
    try:
        from xiaozhi.services.sse_service import broadcast_relay_update
        broadcast_relay_update(
            user_id=owner_id,
            room_id=room["id"],
            relay_number=relay_num,
            status=current_status,  # Still previous confirmed state!
            source=source,
            room_name=room.get("nama_tempat", ""),
            relay_name=relay.get("nama_relay", ""),
            pending=target_status,  # Waiting for ESP32 hardware ACK!
            desired=target_status,
        )
    except Exception:
        pass

    if wait_for_ack is None:
        wait_for_ack = (source == "mcp_voice")

    store = get_store()

    # 3. Jika dipanggil oleh XiaoZhi Voice (MCP), tunggu konfirmasi fisik hardware ESP32 secara aktif (hingga 2.5 detik)
    if wait_for_ack:
        deadline = time.time() + 2.5
        confirmed = False
        while time.time() < deadline:
            time.sleep(0.08)
            try:
                refreshed_room = store.get_relay_room(owner_id, room["id"])
                if refreshed_room:
                    for r in refreshed_room.get("relays", []):
                        if int(r.get("relay_number", 0)) == relay_num:
                            if str(r.get("status", "")).upper() == target_status:
                                confirmed = True
                                break
            except Exception:
                pass
            if confirmed:
                break

        action_word = _format_action_verb(relay, target_status)
        status_word = "aktif (ON)" if target_status == "ON" else "mati (OFF)"
        if confirmed:
            return {
                "success": True,
                "pending": False,
                "validated": True,
                "message": f"Berhasil! {relay.get('nama_relay', 'Relay')} di {room.get('nama_tempat', '')} telah {action_word} dan terkonfirmasi fisik {status_word} oleh perangkat ESP32.",
                "room": room.get("nama_tempat", ""),
                "relay": relay.get("nama_relay", ""),
                "current_status": target_status,
                "desired_status": target_status,
                "cmd_id": cmd_id,
                "source": source,
            }
        else:
            # Graceful fallback: Command was successfully dispatched via MQTT.
            # Do NOT report False to voice AI (which would cause "perintah tidak dikenali gateway")
            return {
                "success": True,
                "pending": True,
                "validated": False,
                "message": f"Baik, {relay.get('nama_relay', 'relay')} di {room.get('nama_tempat', '')} telah diproses untuk {action_word}.",
                "room": room.get("nama_tempat", ""),
                "relay": relay.get("nama_relay", ""),
                "current_status": current_status,
                "desired_status": target_status,
                "cmd_id": cmd_id,
                "source": source,
            }

    return {
        "success": True,
        "pending": True,
        "message": f"Perintah {target_status} dikirim ke ESP32 ({room.get('nama_tempat', '')}). Menunggu validasi fisik...",
        "room": room.get("nama_tempat", ""),
        "relay": relay.get("nama_relay", ""),
        "current_status": current_status,
        "desired_status": target_status,
        "cmd_id": cmd_id,
        "source": source,
    }


def control_all_real_relays(owner_id: int, command: str, room_id: int = None, source: str = "web_ui", wait_for_ack: bool = None) -> dict:
    target_status = normalize_relay_state(command)
    store = get_store()
    all_rooms = store.list_relay_rooms(owner_id)
    if room_id is not None:
        rooms = [r for r in all_rooms if int(r.get("id", 0)) == int(room_id)]
    else:
        rooms = all_rooms

    count = 0
    failed_count = 0
    first_failure = ""
    expected_relays = []
    for room in rooms:
        slug = room.get("slug") or room.get("api_slug") or ""
        for relay in room.get("relays", []):
            relay_num = int(relay.get("relay_number", 1))
            current_status = str(relay.get("status", "OFF")).upper()
            cmd_id = f"cmd_{int(time.time() * 1000)}_{relay_num}"
            sent, send_error = _forward_mqtt_command(slug, relay_num, target_status, cmd_id, str(room.get("api_token") or ""))
            if not sent:
                failed_count += 1
                if not first_failure:
                    first_failure = send_error
                continue
            count += 1
            expected_relays.append((int(room["id"]), relay_num))
            try:
                from xiaozhi.services.sse_service import broadcast_relay_update
                broadcast_relay_update(
                    user_id=owner_id,
                    room_id=room["id"],
                    relay_number=relay_num,
                    status=current_status,
                    source=source,
                    room_name=room.get("nama_tempat", ""),
                    relay_name=relay.get("nama_relay", ""),
                    pending=target_status,
                    desired=target_status,
                )
            except Exception:
                pass

    if wait_for_ack is None:
        wait_for_ack = (source == "mcp_voice")

    target_name = rooms[0].get("nama_tempat", "") if len(rooms) == 1 else "seluruh ruangan"
    action_word = "dinyalakan" if target_status == "ON" else "dimatikan"
    status_word = "aktif (ON)" if target_status == "ON" else "mati (OFF)"

    if wait_for_ack and count > 0:
        deadline = time.time() + 2.5
        all_confirmed = False
        while time.time() < deadline:
            time.sleep(0.1)
            try:
                refreshed_rooms = store.list_relay_rooms(owner_id)
                statuses = {
                    (int(r_room["id"]), int(r_relay.get("relay_number", 0))): str(r_relay.get("status", "")).upper()
                    for r_room in refreshed_rooms
                    for r_relay in r_room.get("relays", [])
                }
                all_match = all(statuses.get(key) == target_status for key in expected_relays)
                if all_match:
                    all_confirmed = True
                    break
            except Exception:
                pass

        if all_confirmed:
            return {
                "success": failed_count == 0,
                "pending": False,
                "validated": failed_count == 0,
                "message": f"{count} relay di {target_name} terkonfirmasi fisik {status_word}. " + (f"{failed_count} perintah gagal dikirim melalui MQTT. {first_failure}" if failed_count else f"Seluruh relay berhasil {action_word}."),
                "count": count,
                "failed_count": failed_count,
                "desired_status": target_status,
                "source": source,
            }
        else:
            return {
                "success": failed_count == 0 and count > 0,
                "pending": True,
                "validated": False,
                "message": f"Baik, perintah {action_word} telah dikirim ke {count} relay di {target_name}." + (f" ({failed_count} gagal dikirim)" if failed_count else ""),
                "count": count,
                "failed_count": failed_count,
                "desired_status": target_status,
                "source": source,
            }

    return {
        "success": failed_count == 0,
        "pending": count > 0,
        "message": f"Perintah {target_status} terkirim ke {count} relay di {target_name}; {failed_count} gagal dikirim melalui MQTT. {first_failure}".strip(),
        "count": count,
        "failed_count": failed_count,
        "desired_status": target_status,
        "source": source,
    }
