"""Clova ON+ smart speaker MCP tools (backed by gateway-go internal API)."""

import json
import logging
import os
import re
import urllib.error
import urllib.request

from xiaozhi.core.utils import normalize_mac_address
from xiaozhi.mcp.context import (
    mcp_active_mac_ctx,
    mcp_active_owner_ctx,
    mcp_active_slot_ctx,
)

logger = logging.getLogger("xiaozhi.mcp.clova")


def _gateway_base_url() -> str:
    return (
        os.getenv("GATEWAY_INTERNAL_URL")
        or os.getenv("GO_GATEWAY_URL")
        or "http://gateway:8080"
    ).rstrip("/")


def _internal_headers(request_id: str = "") -> dict:
    key = os.getenv("GATEWAY_INTERNAL_KEY") or os.getenv("APP_SECRET_KEY") or ""
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["X-Internal-Key"] = key
    if request_id:
        headers["X-Request-ID"] = request_id
    return headers


def _gateway_get_clova_status(owner_id: int, request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/status?owner_id={int(owner_id)}"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def is_clova_playback_target(owner_id: int | None, active_mac: str | None = None) -> bool:
    """Return True if the active playback target for owner_id is an online Clova ON+ speaker.

    Fails closed (returns False) on any network/timeout error or when active_mac belongs
    to a different device (e.g. ESP32), so ESP32 playback instructions are never altered.
    """
    if not owner_id:
        return False
    try:
        url = f"{_gateway_base_url()}/api/internal/clova/status?owner_id={int(owner_id)}"
        req = urllib.request.Request(url, headers=_internal_headers(), method="GET")
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        devices = [d for d in (data.get("devices") or []) if d.get("online", True)]
        if not devices:
            return False
        norm_active = (active_mac or "").strip().lower()
        if norm_active:
            clova_macs = {str(d.get("mac") or "").strip().lower() for d in devices if d.get("mac")}
            if clova_macs:
                return norm_active in clova_macs
        return True
    except Exception:
        return False


_REPEAT_COUNT_RE = re.compile(
    r"(?:\b(?:ulang(?:i|in)?|repeat|loop|puter\s+ulang|putar\s+ulang)\s*(?:sebanyak\s*)?(\d{1,2})\s*(?:kali|x)?\b|\b(\d{1,2})\s*(?:x|kali)\b)",
    re.IGNORECASE,
)


def extract_repeat_count(query: str) -> int:
    """Extract requested repeat count (clamped 1..10) from natural Indonesian/English voice queries."""
    text = (query or "").strip()
    if not text:
        return 1
    m = _REPEAT_COUNT_RE.search(text)
    if not m:
        return 1
    raw = m.group(1) or m.group(2)
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 1
    if val < 1:
        return 1
    return min(val, 10)


def apply_clova_playback_instructions(
    response: dict,
    owner_id: int | None,
    title: str,
    active_mac: str | None = None,
    *,
    video_id: str = "",
    duration: str = "",
    repeat_query: str = "",
) -> dict:
    """Replace ESP32 self.audio.play_youtube instructions when target is an online Clova ON+ speaker
    so Xiaozhi.me LLM does not fall back to built-in server play_music.
    Also registers a 1-track repeat session (1..10x) on Gateway when requested in Direct mode."""
    if not is_clova_playback_target(owner_id, active_mac=active_mac):
        return response
    clean_title = (title or "lagu").strip()
    repeat_count = extract_repeat_count(repeat_query)
    if repeat_count > 1 and video_id:
        try:
            _gateway_send_clova_payload(
                int(owner_id),
                {
                    "action": "playlist_play",
                    "tracks": [
                        {
                            "track_id": 0,
                            "video_id": str(video_id).strip(),
                            "title": clean_title[:160],
                            "duration": str(duration or "").strip()[:32],
                        }
                    ],
                    "start_track_id": 0,
                    "shuffle": False,
                    "repeat_count": repeat_count,
                    "wait_ack": False,
                },
            )
            response["repeat_count"] = repeat_count
            response["audio_mode"] = "clova"
            response["playback_source"] = "clova_direct"
            response["playback_target"] = "clova"
            response["message"] = (
                f"Lagu '{clean_title}' sudah dikirim dan akan diputar {repeat_count}x "
                "berturut-turut langsung di speaker Clova ON+ (Direct)."
            )
            response["instructions"] = (
                f"Lagu '{clean_title}' akan diputar {repeat_count} kali berturut-turut langsung di speaker Clova ON+. "
                "JANGAN panggil `self.audio.play_youtube`, JANGAN panggil `play_music`, dan JANGAN panggil tool musik lainnya. "
                f"Cukup konfirmasi singkat ke pengguna bahwa '{clean_title}' diputar {repeat_count} kali."
            )
            return response
        except Exception as exc:
            logger.warning("Failed to start Clova direct repeat session owner=%s vid=%s: %s", owner_id, video_id, exc)
    response["playback_target"] = "clova"
    response["message"] = (
        f"Lagu '{clean_title}' sudah otomatis dikirim dan sedang diputar langsung di speaker Clova ON+."
    )
    response["instructions"] = (
        f"Lagu '{clean_title}' sudah otomatis dikirim dan diputar langsung di speaker Clova ON+. "
        "JANGAN panggil `self.audio.play_youtube`, JANGAN panggil `play_music`, dan JANGAN panggil tool musik lainnya. "
        f"Cukup konfirmasi singkat ke pengguna bahwa '{clean_title}' sudah diputar."
    )
    return response


def try_stop_clova_playback(owner_id: int | None, active_mac: str | None = None) -> bool:
    """Stop active audio playback on an online Clova ON+ speaker only.

    Fails closed (returns False) when target is not an online Clova (e.g. ESP32)
    so ESP32 playback and instructions remain 100% untouched.
    """
    if not is_clova_playback_target(owner_id, active_mac=active_mac):
        return False
    try:
        _gateway_send_clova_payload(int(owner_id), {"action": "audio_stop", "wait_ack": False})
        return True
    except Exception as exc:
        logger.warning("try_stop_clova_playback failed for owner %s: %s", owner_id, exc)
        return False


def _gateway_get_clova_logs(owner_id: int, mac: str = "", request_id: str = "") -> dict:
    q = f"owner_id={int(owner_id)}"
    if mac:
        q += f"&mac={urllib.request.quote(mac)}"
    url = f"{_gateway_base_url()}/api/internal/clova/logs?{q}"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_command_timeout(payload: dict) -> int:
    action = str((payload or {}).get("action") or "").strip().lower()
    if action == "set_bluetooth":
        return 25
    return 10


def _gateway_send_clova_payload(owner_id: int, payload: dict, request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/command"
    body_obj = dict(payload)
    body_obj["owner_id"] = int(owner_id)
    body = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=_gateway_command_timeout(body_obj)) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_send_clova_command(owner_id: int, action: str, confirmed: bool, mac: str = "", request_id: str = "") -> dict:
    return _gateway_send_clova_payload(
        owner_id,
        {"mac": mac or "", "action": action, "confirmed": bool(confirmed)},
        request_id=request_id,
    )


def _gateway_get_clova_unclaimed(request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/unclaimed"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_claim_clova(owner_id: int, confirmed: bool, mac: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/claim"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "confirmed": bool(confirmed),
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_disconnect_clova(owner_id: int, mac: str = "", token_hash: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/disconnect"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "token_hash": token_hash or "",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_sync_clova_alarms(owner_id: int, alarms: list[dict], mac: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/alarms/sync"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "alarms": alarms or [],
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


_INDONESIAN_DAY_ALIASES = {
    "mon": "mon", "sen": "mon", "senin": "mon", "monday": "mon",
    "tue": "tue", "sel": "tue", "selasa": "tue", "tuesday": "tue",
    "wed": "wed", "rab": "wed", "rabu": "wed", "wednesday": "wed",
    "thu": "thu", "kam": "thu", "kamis": "thu", "thursday": "thu",
    "fri": "fri", "jum": "fri", "jumat": "fri", "jum'at": "fri", "friday": "fri",
    "sat": "sat", "sab": "sat", "sabtu": "sat", "saturday": "sat",
    "sun": "sun", "min": "sun", "minggu": "sun", "ahad": "sun", "sunday": "sun",
}
_PRESET_NAME_ALIASES = {
    "classic_bell": "classic_bell", "klasik": "classic_bell", "bel klasik": "classic_bell", "bel": "classic_bell",
    "digital_beep": "digital_beep", "beep": "digital_beep", "beep digital": "digital_beep", "digital": "digital_beep",
    "morning_chime": "morning_chime", "melodi pagi": "morning_chime", "pagi": "morning_chime", "melodi": "morning_chime",
    "siren_alert": "siren_alert", "sirine": "siren_alert", "sirine darurat": "siren_alert", "darurat": "siren_alert",
    "doorbell_dingdong": "doorbell_dingdong", "bel panggil": "doorbell_dingdong", "dingdong": "doorbell_dingdong", "panggil": "doorbell_dingdong",
    "mosque_chime": "mosque_chime", "chime": "mosque_chime", "chime pengingat": "mosque_chime", "pengingat": "mosque_chime", "masjid": "mosque_chime",
}


def _clean_mac_hex(mac: str) -> str:
    return "".join(ch for ch in (mac or "").lower() if ch in "0123456789abcdef")


def _resolve_strict_caller_clova_mac(owner_id: int, store) -> tuple[str, dict | None, str]:
    """Strictly resolve ONLY the active MCP slot's bound Clova MAC.

    Prevents any ESP32 slot or a different Clova slot from reading or modifying another Clova's alarms.
    """
    active_slot = int(mcp_active_slot_ctx.get() or 1)
    caller_mac = normalize_mac_address(mcp_active_mac_ctx.get() or "") or ""
    if not caller_mac and store is not None and hasattr(store, "get_xiaozhi_token_info"):
        try:
            tok = store.get_xiaozhi_token_info(owner_id, slot=active_slot) or {}
            caller_mac = normalize_mac_address(tok.get("board_mac") or "") or ""
        except Exception:
            caller_mac = ""

    if not caller_mac:
        return (
            "",
            None,
            f"Slot MCP {active_slot} belum terikat ke MAC Clova tertentu. Kunci MAC board Clova pada slot ini agar tidak dapat mengatur alarm Clova di slot lain.",
        )

    try:
        data = _gateway_get_clova_status(owner_id)
    except Exception:
        return "", None, "Gateway Clova tidak dapat dihubungi untuk memverifikasi perangkat."

    devices = [d for d in (data.get("devices") or []) if d.get("online", True)]
    caller_hex = _clean_mac_hex(caller_mac)
    for dev in devices:
        dev_mac = normalize_mac_address(dev.get("mac") or "") or ""
        if dev_mac and _clean_mac_hex(dev_mac) == caller_hex:
            return dev_mac, dev, ""

    return (
        "",
        None,
        f"Akses ditolak: perangkat pada Slot MCP {active_slot} ({caller_mac}) bukan Clova ON+ online milik slot ini. Clova hanya bisa mengatur alarm miliknya sendiri.",
    )


def _normalize_alarm_time_str(raw: str) -> str:
    s = (raw or "").strip().replace(".", ":")
    if ":" not in s and len(s) == 4 and s.isdigit():
        s = f"{s[:2]}:{s[2:]}"
    parts = s.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
    return s


def _parse_alarm_days_expr(val) -> list[str] | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        tokens = [str(x).strip().lower() for x in val if str(x).strip()]
    else:
        raw = str(val).strip().lower()
        if not raw:
            return None
        if raw in ("all", "semua", "semua hari", "tiap hari", "setiap hari", "daily"):
            return ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        if raw in ("weekday", "weekdays", "hari kerja", "kerja"):
            return ["mon", "tue", "wed", "thu", "fri"]
        if raw in ("weekend", "akhir pekan", "libur"):
            return ["sat", "sun"]
        tokens = [t.strip() for t in raw.replace(";", ",").replace(" ", ",").split(",") if t.strip()]
    out = []
    for t in tokens:
        mapped = _INDONESIAN_DAY_ALIASES.get(t)
        if mapped and mapped not in out:
            out.append(mapped)
    return out or None


def _parse_alarm_duration_sec(val) -> int | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return int(val)
    raw = str(val).strip().lower()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return None
    num = int(digits)
    if "menit" in raw or "mnt" in raw or raw.endswith("m"):
        return num * 60
    return num


def _parse_clova_alarm_opts(opts: str) -> dict:
    raw = (opts or "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    out: dict = {}
    for part in raw.replace(";", ",").split(","):
        if "=" not in part:
            if part.strip().isdigit() and "slot_no" not in out:
                out["slot_no"] = int(part.strip())
            continue
        k, v = [p.strip() for p in part.split("=", 1)]
        kl = k.lower()
        if kl in ("slot", "slot_no", "no"):
            try:
                out["slot_no"] = int(v)
            except ValueError:
                pass
        elif kl in ("time", "time_hhmm", "jam", "waktu"):
            out["time_hhmm"] = _normalize_alarm_time_str(v)
        elif kl in ("days", "hari"):
            out["days"] = v
        elif kl in ("preset", "preset_id", "suara", "nada"):
            out["preset_id"] = v
        elif kl in ("duration", "duration_sec", "durasi"):
            out["duration_sec"] = v
        elif kl in ("enabled", "aktif", "status"):
            out["enabled"] = v.lower() in ("1", "true", "yes", "on", "ya", "aktif", "nyala")
        elif kl in ("label", "nama", "catatan"):
            out["label"] = v
    return out


def _handle_clova_alarm_mcp(owner_id: int, store, sub_action: str, opts: str, record_mcp_tool_history) -> dict:
    caller_mac, _, err_msg = _resolve_strict_caller_clova_mac(owner_id, store)
    if err_msg:
        return {"success": False, "denied": True, "message": err_msg}

    act = (sub_action or "list").strip().lower()
    if act == "stop":
        try:
            _gateway_send_clova_payload(owner_id, {"mac": caller_mac, "action": "audio_stop", "wait_ack": False})
            resp = {"success": True, "mac": caller_mac, "message": f"Bunyi alarm di Clova ({caller_mac}) dihentikan."}
            record_mcp_tool_history(owner_id, "clova_device", "alarm_stop", {"mac": caller_mac}, resp)
            return resp
        except Exception:
            return {"success": False, "message": "Gagal menghentikan bunyi alarm di Clova."}

    if act in ("list", "info", "status"):
        slots = store.list_clova_alarm_schedules(owner_id, mac=caller_mac)
        active = [s for s in slots if s.get("enabled")]
        if not active:
            summary = f"Clova ({caller_mac}) memiliki 6 slot alarm, semuanya saat ini OFF (belum ada yang aktif)."
        else:
            items = [f"Slot {s['slot_no']} {s['time_hhmm']} WIB ({s['preset_label']})" for s in active]
            summary = f"Alarm aktif di Clova ({caller_mac}): " + "; ".join(items) + "."
        resp = {"success": True, "mac": caller_mac, "alarms": slots, "message": summary}
        record_mcp_tool_history(owner_id, "clova_device", "alarm_list", {"mac": caller_mac}, resp)
        return resp

    parsed = _parse_clova_alarm_opts(opts)
    slot_no = int(parsed.get("slot_no") or parsed.get("slot") or 1)
    if slot_no < 1 or slot_no > 6:
        return {"success": False, "message": "Slot alarm harus antara 1 sampai 6."}

    existing_slots = store.list_clova_alarm_schedules(owner_id, mac=caller_mac)
    cur_slot = next((s for s in existing_slots if int(s["slot_no"]) == slot_no), {})

    raw_preset = str(parsed.get("preset_id") or parsed.get("preset") or cur_slot.get("preset_id") or "classic_bell").strip().lower()
    preset_id = _PRESET_NAME_ALIASES.get(raw_preset, raw_preset)

    days_parsed = _parse_alarm_days_expr(parsed.get("days"))
    if days_parsed is None:
        days_parsed = cur_slot.get("days") or ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

    dur_parsed = _parse_alarm_duration_sec(parsed.get("duration_sec") if "duration_sec" in parsed else parsed.get("duration"))
    if dur_parsed is None:
        dur_parsed = int(cur_slot.get("duration_sec") or 60)

    time_raw = parsed.get("time_hhmm") or parsed.get("time") or cur_slot.get("time_hhmm") or "07:00"
    time_hhmm = _normalize_alarm_time_str(str(time_raw))

    if act in ("off", "disable"):
        enabled_val = False
    elif act in ("on", "enable"):
        enabled_val = True
    elif act == "toggle" and "enabled" not in parsed:
        enabled_val = not bool(cur_slot.get("enabled"))
    elif "enabled" in parsed:
        enabled_val = bool(parsed["enabled"])
    else:
        enabled_val = True

    payload = {
        "enabled": enabled_val,
        "label": str(parsed.get("label") if "label" in parsed else cur_slot.get("label") or f"Alarm {slot_no}"),
        "days": days_parsed,
        "time_hhmm": time_hhmm,
        "preset_id": preset_id,
        "sound_source": cur_slot.get("sound_source") or "preset",
        "playlist_video_id": cur_slot.get("playlist_video_id") or "",
        "playlist_title": cur_slot.get("playlist_title") or "",
        "duration_sec": dur_parsed,
    }

    from xiaozhi.database.clova_alarms import ClovaAlarmConflictError

    try:
        updated_slots = store.save_clova_alarm_slot(owner_id, slot_no, payload, mac=caller_mac)
    except ClovaAlarmConflictError as exc:
        return {"success": False, "conflict": True, "mac": caller_mac, "message": str(exc)}
    except ValueError as exc:
        return {"success": False, "mac": caller_mac, "message": str(exc)}

    synced_devices = 0
    try:
        sync_res = _gateway_sync_clova_alarms(owner_id, updated_slots, mac=caller_mac)
        synced_devices = int(sync_res.get("synced_devices") or 0)
    except Exception as exc:
        logger.warning("clova_device alarm sync failed owner=%s mac=%s: %s", owner_id, caller_mac, exc)

    saved_row = next((s for s in updated_slots if int(s["slot_no"]) == slot_no), {})
    st_txt = "AKTIF" if saved_row.get("enabled") else "NONAKTIF"
    msg = (
        f"Alarm Slot {slot_no} di Clova ({caller_mac}) disimpan ({st_txt}): "
        f"{saved_row.get('time_hhmm')} WIB, suara {saved_row.get('preset_label')}, durasi {saved_row.get('duration_sec')} detik"
        + (" — sudah disinkronkan ke speaker." if synced_devices > 0 else ".")
    )
    resp = {"success": True, "mac": caller_mac, "slot": saved_row, "synced": synced_devices > 0, "message": msg}
    record_mcp_tool_history(owner_id, "clova_device", f"alarm_{act}", {"mac": caller_mac, "slot_no": slot_no, **payload}, resp)
    return resp


def _parse_clova_playlist_opts(opts: str) -> tuple[int, str, bool, int]:
    """Parse flexible opts string (JSON, key=val, track number, or title query)."""
    raw = (opts or "").strip()
    track_number, query, shuffle, repeat_count = 0, "", False, 1
    if not raw:
        return track_number, query, shuffle, repeat_count
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                track_number = int(obj.get("track_number") or obj.get("track") or 0)
                query = str(obj.get("query") or obj.get("title") or "").strip()
                shuffle = bool(obj.get("shuffle", False))
                repeat_count = int(obj.get("repeat_count") or obj.get("repeat") or 1)
                return track_number, query, shuffle, repeat_count
        except Exception:
            pass
    if "=" in raw:
        for part in raw.replace(";", ",").split(","):
            if "=" not in part:
                continue
            k, v = [p.strip() for p in part.split("=", 1)]
            kl = k.lower()
            if kl in ("track", "track_number", "no"):
                try:
                    track_number = int(v)
                except ValueError:
                    pass
            elif kl in ("repeat", "repeat_count", "ulang"):
                try:
                    repeat_count = int(v)
                except ValueError:
                    pass
            elif kl in ("shuffle", "acak"):
                shuffle = v.lower() in ("1", "true", "yes", "on", "ya")
            elif kl in ("query", "q", "title", "judul"):
                query = v
        return track_number, query, shuffle, repeat_count
    if raw.isdigit():
        return int(raw), "", False, 1
    return 0, raw, False, 1


def register_clova_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def clova_device(action: str = "info", confirmed: bool = False, opts: str = "") -> dict:
        """Kontrol Clova ON+ (suara/web): info, claim, reset_wifi, stop, pause, resume, bluetooth_on/off,
        playlist_list, playlist_play (opts: judul/nomor atau 'query=...,repeat=1..10,shuffle=true'),
        playlist_shuffle (acak semua lagu playlist, opts: 'repeat=1..10'),
        playlist_next, playlist_prev, playlist_mode (opts: 'shuffle=true,repeat=1..10'), playlist_stop,
        alarm_list/alarm_set/alarm_toggle/alarm_delete."""
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada akun XiaoZhi aktif."}
        act = (action or "info").strip().lower()
        if act == "claim":
            return _handle_claim_clova(owner_id, confirmed, record_mcp_tool_history)
        if act == "reset_wifi":
            return _handle_reset_clova(owner_id, confirmed, record_mcp_tool_history)
        if act in ("stop", "audio_stop", "pause", "audio_pause", "resume", "audio_resume"):
            return _handle_clova_audio_action(owner_id, act, record_mcp_tool_history)
        if act in ("bluetooth_on", "bt_on", "bluetooth_off", "bt_off"):
            return _handle_clova_bluetooth(owner_id, act in ("bluetooth_on", "bt_on"), record_mcp_tool_history)
        if act.startswith("alarm_"):
            sub = act[len("alarm_"):]
            return _handle_clova_alarm_mcp(owner_id, store, sub, opts, record_mcp_tool_history)
        if act == "alarm":
            return _handle_clova_alarm_mcp(owner_id, store, "list", opts, record_mcp_tool_history)
        if act.startswith("playlist_"):
            sub = act[len("playlist_"):]
            track_number, query, shuffle, repeat_count = _parse_clova_playlist_opts(opts)
            if sub == "shuffle":
                sub = "play"
                shuffle = True
            return _handle_clova_playlist(
                owner_id,
                store=store,
                action=sub,
                track_number=track_number,
                query=query,
                shuffle=shuffle,
                repeat_count=repeat_count,
                record_mcp_tool_history=record_mcp_tool_history,
            )
        return _handle_info_clova(owner_id, record_mcp_tool_history)


def _handle_info_clova(owner_id: int, record_mcp_tool_history) -> dict:
    try:
        data = _gateway_get_clova_status(owner_id)
        devices = data.get("devices") or []
        if not devices:
            resp = {
                "success": False,
                "connected": False,
                "message": (
                    "Speaker Clova ON+ belum terhubung ke server xiaozhiscig.biz.id. "
                    "Pastikan Clova online dan Cloud Server URL di dashboard Clova sudah mengarah ke xiaozhiscig.biz.id."
                ),
            }
            record_mcp_tool_history(owner_id, "clova_device", "info", {}, resp)
            return resp

        dev = devices[0]
        lan_ip = dev.get("lan_ip") or ""
        ssid = dev.get("ssid") or "-"
        dash = dev.get("dashboard_url") or (f"http://{lan_ip}/" if lan_ip else "")
        hostname = dev.get("hostname") or "clova.local"

        raw_audio_mode = str(dev.get("audio_mode") or "clova").strip().lower()
        audio_mode = "server" if raw_audio_mode == "server" else "clova"
        music_state = str(dev.get("music_state") or "idle").strip().lower()
        music_title = str(dev.get("music_title") or "").strip()
        is_direct = audio_mode == "clova"
        playback_source = "clova_direct" if is_direct else "server"
        playback_source_label = (
            "Diputar langsung di Clova (Direct)" if is_direct else "Diputar melalui Server"
        )
        if music_state == "playing":
            audio_summary = (
                f"Status musik: sedang diputar — \"{music_title or 'Tanpa judul'}\" "
                f"({playback_source_label})."
            )
        elif music_state == "paused":
            audio_summary = (
                f"Status musik: dijeda — \"{music_title or 'Tanpa judul'}\" "
                f"({playback_source_label})."
            )
        else:
            mode_label = "Clova (Direct)" if is_direct else "Via Server"
            audio_summary = f"Status musik: tidak ada lagu yang sedang diputar (mode aktif: {mode_label})."

        fw_version = str(dev.get("fw_version") or "").strip()
        fw_log_evidence = ""
        try:
            logs_res = _gateway_get_clova_logs(owner_id, dev.get("mac", ""))
            for pool in (logs_res.get("device_logs") or [], logs_res.get("control_logs") or []):
                for entry in reversed(pool):
                    line = str((entry or {}).get("message") or "").strip()
                    if "VERSION-VERIFY" in line or "clova-agent v" in line:
                        fw_log_evidence = line
                        break
                if fw_log_evidence:
                    break
        except Exception:
            pass

        fw_summary = f"Firmware aktif: v{fw_version}." if fw_version else "Firmware: belum dilaporkan."
        if fw_log_evidence:
            fw_summary += f" Bukti log Clova: {fw_log_evidence}"

        msg = (
            f"Speaker Clova ON+ terhubung ke Wi-Fi {ssid}. "
            f"{fw_summary} "
            f"{audio_summary} "
            f"IP DHCP terbaru: {lan_ip or 'belum dilaporkan'}. "
            f"Alamat dashboard terpadu: {dash or 'http://clova.local/'} (atau http://{hostname}/)."
        )
        resp = {
            "success": True,
            "connected": True,
            "mac": dev.get("mac", ""),
            "fw_version": fw_version,
            "firmware_version": fw_version,
            "firmware_log_evidence": fw_log_evidence,
            "lan_ip": lan_ip,
            "ssid": ssid,
            "dashboard_url": dash,
            "hostname": hostname,
            "audio_mode": audio_mode,
            "music_state": music_state,
            "music_title": music_title,
            "playback_source": playback_source,
            "playback_source_label": playback_source_label,
            "message": msg,
            "instructions": (
                "Jawab sesuai pertanyaan pengguna: sebutkan versi firmware (dan bukti log Clova jika tersedia) saat ditanya versi Clova, "
                "sebutkan sumber pemutaran lagu (Diputar langsung di Clova (Direct) vs Diputar melalui Server) beserta judul dan status lagu "
                "jika ditanya soal pemutaran musik, atau sebutkan IP DHCP dan URL dashboard jika ditanya soal jaringan Clova."
            ),
        }
        record_mcp_tool_history(owner_id, "clova_device", "info", {}, resp)
        return resp
    except Exception as exc:
        logger.warning("clova_device(info) failed for owner=%s: %s", owner_id, exc)
        return {"success": False, "message": "Gagal mengambil status Clova ON+ dari gateway."}


def _handle_reset_clova(owner_id: int, confirmed: bool, record_mcp_tool_history) -> dict:
    if not confirmed:
        resp = {
            "success": False,
            "needs_confirmation": True,
            "message": (
                "Wi-Fi belum dihapus. Tanyakan dulu ke pengguna: "
                "'Apakah kamu yakin ingin menghapus Wi-Fi dan masuk ke mode konfigurasi hotspot?' "
                "Tunggu persetujuan pengguna sebelum memanggil ulang clova_device dengan action='reset_wifi', confirmed=true."
            ),
        }
        record_mcp_tool_history(owner_id, "clova_device", "reset_wifi", {"confirmed": False}, resp)
        return resp
    try:
        res = _gateway_send_clova_command(owner_id, "reset_wifi", confirmed=True)
        resp = {
            "success": bool(res.get("success")),
            "mac": res.get("mac", ""),
            "message": (
                "Konfirmasi diterima. Perintah reset Wi-Fi sudah dikirim ke speaker Clova ON+. "
                "Dalam beberapa detik speaker akan masuk ke hotspot Clova-Xiaozhi-Setup (tanpa password, lampu ungu). "
                "Sambungkan HP atau laptop ke hotspot tersebut lalu buka http://192.168.4.1."
            ),
        }
        record_mcp_tool_history(owner_id, "clova_device", "reset_wifi", {"confirmed": True}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server xiaozhiscig.biz.id."}
        logger.warning("clova_device(reset_wifi) HTTP %s: %s", exc.code, exc)
        return {"success": False, "message": "Gagal mengirim perintah reset Wi-Fi ke Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(reset_wifi) failed: %s", exc)
        return {"success": False, "message": "Gagal menghubungi gateway untuk reset Wi-Fi Clova ON+."}


def _handle_claim_clova(owner_id: int, confirmed: bool, record_mcp_tool_history) -> dict:
    if not confirmed:
        try:
            data = _gateway_get_clova_unclaimed()
            devices = data.get("devices") or []
            if not devices:
                return {
                    "success": False,
                    "message": "Tidak ada speaker Clova ON+ baru yang sedang online menunggu diklaim di xiaozhiscig.biz.id.",
                }
            if len(devices) > 1:
                return {
                    "success": False,
                    "ambiguous": True,
                    "count": len(devices),
                    "message": (
                        f"Ada {len(devices)} speaker Clova ON+ baru online bersamaan. "
                        "Silakan pilih dan tautkan lewat dashboard web xiaozhiscig.biz.id agar tidak salah speaker."
                    ),
                }
            mac = devices[0].get("mac", "")
            return {
                "success": False,
                "needs_confirmation": True,
                "mac": mac,
                "message": (
                    f"Ditemukan Clova ON+ baru (MAC: {mac}). "
                    "Tanyakan dulu ke pengguna: 'Mau sambungkan speaker Clova ini ke akun Anda?' "
                    "Setelah disetujui, panggil ulang clova_device dengan action='claim' dan confirmed=true."
                ),
            }
        except Exception as exc:
            logger.warning("clova_device(claim) check failed: %s", exc)
            return {"success": False, "message": "Gagal mengecek perangkat Clova ON+ baru di gateway."}
    try:
        res = _gateway_claim_clova(owner_id, confirmed=True)
        mac = res.get("mac", "")
        resp = {
            "success": bool(res.get("success")),
            "mac": mac,
            "lan_ip": res.get("lan_ip", ""),
            "ssid": res.get("ssid", ""),
            "message": f"Speaker Clova ON+ ({mac}) berhasil disambungkan ke akun Anda.",
        }
        record_mcp_tool_history(owner_id, "clova_device", "claim", {"confirmed": True}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Tidak ada speaker Clova ON+ baru yang menunggu diklaim."}
        if exc.code == 409:
            return {
                "success": False,
                "message": "Tidak bisa klaim otomatis (lebih dari 1 speaker baru atau sudah dimiliki akun lain). Silakan cek di dashboard web.",
            }
        logger.warning("clova_device(claim) HTTP %s: %s", exc.code, exc)
        return {"success": False, "message": "Gagal menyambungkan speaker Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(claim) failed: %s", exc)
        return {"success": False, "message": "Gagal menghubungi gateway untuk menyambungkan Clova ON+."}


def _handle_clova_playlist(
    owner_id: int,
    store,
    action: str,
    track_number: int,
    query: str,
    shuffle: bool,
    repeat_count: int,
    record_mcp_tool_history,
) -> dict:
    """Strictly Clova-only Direct YouTube playlist playback via Gateway (never touches ESP32 audio_queue)."""
    act = (action or "play").strip().lower()
    raw_tracks = store.get_user_playlist(int(owner_id)) if hasattr(store, "get_user_playlist") else []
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

    if act == "list":
        if not tracks:
            return {"success": False, "message": "Playlist YouTube Anda masih kosong."}
        summary = ", ".join(f"#{t['track_number']} {t['title']}" for t in tracks[:10])
        return {"success": True, "count": len(tracks), "tracks": tracks[:15], "message": f"Ada {len(tracks)} lagu di playlist: {summary}."}

    if act == "stop":
        try:
            _gateway_send_clova_payload(owner_id, {"action": "audio_stop", "wait_ack": False})
            resp = {"success": True, "message": "Pemutaran playlist Clova dihentikan."}
            record_mcp_tool_history(owner_id, "clova_playlist", "stop", {}, resp)
            return resp
        except Exception as exc:
            logger.warning("clova_playlist(stop) failed: %s", exc)
            return {"success": False, "message": "Speaker Clova ON+ sedang offline atau gagal dihentikan."}

    if act in ("next", "prev"):
        gw_act = "playlist_next" if act == "next" else "playlist_prev"
        try:
            res = _gateway_send_clova_payload(owner_id, {"action": gw_act, "wait_ack": False})
            st = res.get("playlist_state") or {}
            resp = {
                "success": True,
                "audio_mode": "clova",
                "playback_source": "clova_direct",
                "playback_source_label": "Diputar langsung di Clova (Direct)",
                "playlist_state": st,
                "message": f"Memutar lagu {'berikutnya' if act == 'next' else 'sebelumnya'} langsung di Clova (Direct): {st.get('active_title') or '-'}.",
            }
            record_mcp_tool_history(owner_id, "clova_playlist", act, {}, resp)
            return resp
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 409):
                return {"success": False, "message": "Belum ada sesi playlist Clova yang sedang berjalan."}
            return {"success": False, "message": "Gagal mengganti lagu playlist di Clova ON+."}
        except Exception as exc:
            logger.warning("clova_playlist(%s) failed: %s", act, exc)
            return {"success": False, "message": "Gateway tidak dapat dihubungi."}

    try:
        req_rep = int(repeat_count)
    except (TypeError, ValueError):
        req_rep = 1
    clamped_note = ""
    if req_rep > 10:
        req_rep = 10
        clamped_note = " (dibatasi maksimal 10 kali pengulangan)"
    elif req_rep < 1:
        req_rep = 1

    if act == "mode":
        try:
            res = _gateway_send_clova_payload(
                owner_id,
                {"action": "playlist_mode", "shuffle": bool(shuffle), "repeat_count": req_rep, "wait_ack": False},
            )
            st = res.get("playlist_state") or {}
            resp = {
                "success": True,
                "playlist_state": st,
                "message": f"Mode playlist Clova diperbarui: ulang {req_rep}x{clamped_note}, acak {'aktif' if shuffle else 'mati'}.",
            }
            record_mcp_tool_history(owner_id, "clova_playlist", "mode", {"shuffle": bool(shuffle), "repeat_count": req_rep}, resp)
            return resp
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"success": False, "message": "Belum ada playlist Clova yang sedang diputar. Mulai putar playlist Clova dulu."}
            return {"success": False, "message": "Gagal mengubah mode playlist Clova."}
        except Exception as exc:
            logger.warning("clova_playlist(mode) failed: %s", exc)
            return {"success": False, "message": "Gateway tidak dapat dihubungi."}

    # Default action: "play" (Clova Direct — only plays songs inside the owner's playlist!)
    if not tracks:
        return {"success": False, "message": "Playlist YouTube Anda masih kosong. Tambahkan lagu di menu Playlist web dulu."}

    start_track_id = 0
    q_low = (query or "").strip().lower()
    if track_number and int(track_number) > 0:
        for t in tracks:
            if t["track_number"] == int(track_number):
                start_track_id = t["track_id"]
                break
        if start_track_id == 0 and 1 <= int(track_number) <= len(tracks):
            start_track_id = tracks[int(track_number) - 1]["track_id"]
    elif q_low:
        for t in tracks:
            if q_low in t["title"].lower():
                start_track_id = t["track_id"]
                break

    payload = {
        "action": "playlist_play",
        "tracks": [
            {"track_id": t["track_id"], "video_id": t["video_id"], "title": t["title"], "duration": t["duration"]}
            for t in tracks
        ],
        "start_track_id": start_track_id,
        "shuffle": bool(shuffle),
        "repeat_count": req_rep,
        "wait_ack": False,
    }
    try:
        res = _gateway_send_clova_payload(owner_id, payload)
        st = res.get("playlist_state") or {}
        title = st.get("active_title") or tracks[0]["title"]
        resp = {
            "success": True,
            "audio_mode": "clova",
            "playback_source": "clova_direct",
            "playback_source_label": "Diputar langsung di Clova (Direct)",
            "playlist_state": st,
            "message": f"Memutar langsung di Clova (Direct): {title}, ulang {req_rep}x{clamped_note}, acak {'aktif' if shuffle else 'mati'}.",
        }
        record_mcp_tool_history(
            owner_id,
            "clova_playlist",
            "play",
            {"track_number": track_number, "query": query, "shuffle": bool(shuffle), "repeat_count": req_rep},
            resp,
        )
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server."}
        return {"success": False, "message": "Gagal memutar playlist langsung di Clova ON+."}
    except Exception as exc:
        logger.warning("clova_playlist(play) failed: %s", exc)
        return {"success": False, "message": "Gateway tidak dapat dihubungi untuk memutar playlist Clova."}


def _handle_clova_audio_action(owner_id: int, action: str, record_mcp_tool_history) -> dict:
    """Stop, pause, or resume audio playback directly on Clova ON+ via Gateway."""
    act = (action or "").strip().lower()
    if act in ("stop", "audio_stop"):
        gw_action = "audio_stop"
        ok_msg = "Pemutaran lagu di speaker Clova ON+ dihentikan."
    elif act in ("pause", "audio_pause"):
        gw_action = "audio_pause"
        ok_msg = "Pemutaran lagu di speaker Clova ON+ dijeda."
    else:
        gw_action = "audio_resume"
        ok_msg = "Pemutaran lagu di speaker Clova ON+ dilanjutkan."
    try:
        _gateway_send_clova_payload(owner_id, {"action": gw_action, "wait_ack": False})
        resp = {
            "success": True,
            "playback_target": "clova",
            "action": gw_action,
            "message": ok_msg,
        }
        record_mcp_tool_history(owner_id, "clova_device", gw_action, {"action": gw_action}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server."}
        return {"success": False, "message": f"Gagal menjalankan {gw_action} di Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(%s) failed: %s", gw_action, exc)
        return {"success": False, "message": "Gateway tidak dapat dihubungi untuk mengontrol audio Clova."}


def _handle_clova_bluetooth(owner_id: int, enabled: bool, record_mcp_tool_history) -> dict:
    """Toggle Bluetooth speaker mode on Clova ON+ with bidirectional ACK via Gateway."""
    label = "bluetooth_on" if enabled else "bluetooth_off"
    try:
        res = _gateway_send_clova_payload(
            owner_id,
            {"action": "set_bluetooth", "enabled": bool(enabled), "wait_ack": True},
        )
        if not res.get("success", True):
            msg = str(res.get("error") or res.get("message") or "Gagal mengubah mode Bluetooth Clova.")
            resp = {"success": False, "bluetooth_active": not enabled, "message": msg}
            record_mcp_tool_history(owner_id, "clova_device", label, {"enabled": bool(enabled)}, resp)
            return resp
        msg = (
            "Mode Bluetooth speaker Clova ON+ diaktifkan."
            if enabled
            else "Mode Bluetooth speaker Clova ON+ dimatikan, kembali ke mode XiaoZhi."
        )
        resp = {
            "success": True,
            "playback_target": "clova",
            "bluetooth_active": bool(enabled),
            "message": msg,
        }
        record_mcp_tool_history(owner_id, "clova_device", label, {"enabled": bool(enabled)}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server."}
        return {"success": False, "message": "Gagal mengubah mode Bluetooth di speaker Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(%s) failed: %s", label, exc)
        return {"success": False, "message": "Gateway tidak dapat dihubungi untuk mengubah mode Bluetooth Clova."}


