from xiaozhi.services.playback_tracker import playback_tracker
from xiaozhi.services.youtube_streamer import (
    extract_audio_url,
    schedule_pre_resolve,
    stream_video_to_websocket,
)
from xiaozhi.services.ytdlp_config import apply_ytdlp_options
import asyncio
import base64
import io
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, AsyncGenerator
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse

from xiaozhi.dependencies import get_current_user, get_store, require_user
from xiaozhi.services.mcp_service import is_mcp_connected
from xiaozhi.services.radio_service import get_radio_station, is_radio_id, resolve_radio_playback
from xiaozhi.core.utils import (
    is_generic_playlist_query,
    normalize_audio_quality,
    normalize_tiktok_url_for_ytdlp,
)

logger = logging.getLogger("xiaozhi.youtube")
router = APIRouter()

# ── PLAYLIST AUDIO DISK CACHE ────────────────────────────────────────────────
AUDIO_CACHE_DIR = Path(os.getenv("AUDIO_CACHE_DIR", str(Path(__file__).resolve().parent.parent.parent / "data" / "audio_cache")))
try:
    AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


def _get_playlist_cache_path(video_id: str, sample_rate: int, bitrate: str) -> Path:
    """Generate safe path for cached playlist audio (.opus) based on video_id, sample_rate, and bitrate."""
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    safe_br = re.sub(r"[^a-zA-Z0-9]", "", str(bitrate or "").strip().lower())
    return AUDIO_CACHE_DIR / f"{safe_vid}_{sample_rate}_{safe_br}.opus"


def _parse_cache_profile(filename: str) -> tuple[int, int, str]:
    m = re.search(r"_(\d+)_(\d+)k\.opus$", filename)
    if m:
        return int(m.group(1)), int(m.group(2)), f"{m.group(2)}k"
    return 0, 0, ""


def _select_playlist_cache_file(
    video_id: str,
    sample_rate: int,
    preferred_bitrate: str,
) -> tuple[Optional[Path], int, str]:
    """Select the best matching valid cache file and return (path, sample_rate, bitrate)."""
    if not AUDIO_CACHE_DIR.exists():
        return None, sample_rate, preferred_bitrate

    exact = _get_playlist_cache_path(video_id, sample_rate, preferred_bitrate)
    if exact.is_file() and exact.stat().st_size > 10240:
        return exact, sample_rate, preferred_bitrate

    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    matches_sr = [
        f for f in AUDIO_CACHE_DIR.glob(f"{safe_vid}_{sample_rate}_*.opus")
        if f.is_file() and f.stat().st_size > 10240 and ".tmp." not in f.name
    ]
    if matches_sr:
        chosen = max(matches_sr, key=lambda f: _parse_cache_profile(f.name)[1])
        _, kbps, parsed_br = _parse_cache_profile(chosen.name)
        return chosen, sample_rate, (parsed_br or preferred_bitrate)

    matches_any = [
        f for f in AUDIO_CACHE_DIR.glob(f"{safe_vid}_*.opus")
        if f.is_file() and f.stat().st_size > 10240 and ".tmp." not in f.name
    ]
    if matches_any:
        chosen = max(matches_any, key=lambda f: (_parse_cache_profile(f.name)[0], _parse_cache_profile(f.name)[1]))
        parsed_sr, _, parsed_br = _parse_cache_profile(chosen.name)
        return chosen, (parsed_sr or sample_rate), (parsed_br or preferred_bitrate)

    return None, sample_rate, preferred_bitrate

# YouTube imports (optional)
try:
    import yt_dlp
except ImportError:
    yt_dlp = None

_FFMPEG_PATH = None
if yt_dlp:
    try:
        import imageio_ffmpeg
        _FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, Exception):
        pass
    if not _FFMPEG_PATH:
        _FFMPEG_PATH = shutil.which("ffmpeg")


def _normalize_mac(mac: str) -> str:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", mac or "").lower()
    if len(cleaned) == 12:
        return ":".join(cleaned[i:i+2] for i in range(0, 12, 2))
    return mac.strip().lower()


def _can_bind_device_to_user(user_id: Optional[int]) -> bool:
    """
    Validasi apakah user memiliki koneksi MCP aktif sebelum menautkan/mengikat Board ID.
    Jika MCP tidak terhubung (is_mcp_connected == False), penautan board DITOLAK
    sehingga board tidak sembarangan diikat ke akun yang tidak aktif/terputus MCP-nya.
    """
    if not user_id:
        return False
    try:
        return bool(is_mcp_connected(int(user_id)))
    except Exception as exc:
        logger.warning("Error checking MCP connection for user %s: %s", user_id, exc)
        return False


def _resolve_owner_for_device(store, device_id: str, query: str = "", video_id: str = "") -> Optional[int]:
    """Resolve user owner ID based on ESP32 device_id or MAC address."""
    device_id = str(device_id or "").strip()
    if not device_id:
        return None

    raw_mac = device_id[6:] if device_id.lower().startswith("esp32-") else device_id
    mac_with_colons = _normalize_mac(raw_mac)
    raw_mac_clean = raw_mac.replace(":", "").replace("-", "").lower()

    # 1. HIGHEST AUTHORITY: Active slot in xiaozhi_tokens (kunci slot aktif oleh user)
    if hasattr(store, "find_user_by_active_token_mac"):
        try:
            owner_by_token = store.find_user_by_active_token_mac(mac_with_colons) or store.find_user_by_active_token_mac(raw_mac)
            if owner_by_token:
                return int(owner_by_token)
        except Exception as e:
            logger.debug("Active token MAC lookup failed: %s", e)

    # 2. RECENT AUDIO QUEUE CORRELATION (user yang baru saja meminta lagu ini diputar di XiaoZhi)
    if hasattr(store, "find_active_user_for_unassigned_device"):
        try:
            matched_owner = store.find_active_user_for_unassigned_device(mac_with_colons, query=query, video_id=video_id)
            if matched_owner:
                return int(matched_owner)
        except Exception as e:
            logger.debug("Audio queue correlation lookup failed: %s", e)

    # 2b. RECENT AUDIO COMMAND BY VIDEO_ID (dalam 45 menit terakhir)
    if video_id and hasattr(store, "find_recent_audio_command_by_video_id"):
        try:
            cmd = store.find_recent_audio_command_by_video_id(video_id, minutes=45)
            if cmd and cmd.get("owner_id"):
                return int(cmd["owner_id"])
        except Exception as e:
            logger.debug("Audio queue video_id lookup failed: %s", e)

    # 3. REGISTERED_DEVICES (dengan verifikasi anti-stale)
    try:
        dev = None
        if hasattr(store, "find_device_by_mac"):
            dev = (
                store.find_device_by_mac(device_id) or
                store.find_device_by_mac(mac_with_colons) or
                store.find_device_by_mac(raw_mac) or
                store.find_device_by_mac(raw_mac_clean)
            )
        if not dev and hasattr(store, "find_device_by_id"):
            dev = (
                store.find_device_by_id(device_id) or
                store.find_device_by_id(mac_with_colons) or
                store.find_device_by_id(raw_mac)
            )
        if dev and dev.get("owner_id"):
            reg_owner = int(dev["owner_id"])
            # VALIDASI ANTI-STALE:
            # Jika user ini memiliki token slot MCP, pastikan board MAC ini masih ada di salah satu slotnya,
            # atau setidaknya user masih memiliki slot kosong yang belum dikunci MAC lain.
            # JIKA SEMUA SLOT USER SUDAH TERISI MAC LAIN, atau board ini sudah berstatus DETACHED:
            # Maka data di registered_devices sudah STALE!
            if hasattr(store, "list_user_xiaozhi_tokens"):
                tokens = store.list_user_xiaozhi_tokens(reg_owner)
                if tokens:
                    has_matching_mac = any(
                        (t.get("board_mac") or "").replace(":", "").lower() == raw_mac_clean
                        for t in tokens
                    )
                    has_empty_slot = any(not (t.get("board_mac") or "") for t in tokens)
                    if has_matching_mac:
                        return reg_owner
                    elif not has_empty_slot:
                        # User memiliki token slot tapi semuanya terisi MAC board lain!
                        # Board ini BUKAN lagi milik user lama!
                        logger.info(f"[RESOLVE MAC] Board {mac_with_colons} di registered_devices milik user {reg_owner} dinyatakan STALE (semua slot terisi MAC lain).")
                        dev = None
                    elif dev.get("status") == "DETACHED":
                        dev = None
                    else:
                        return reg_owner
            else:
                return reg_owner
    except Exception as e:
        logger.debug("Device lookup by MAC failed: %s", e)

    # 4. MATCH AUDIO QUEUE ONLY IF THE URL/COMMAND EXPLICITLY CONTAINS THIS MAC
    try:
        if hasattr(store, "find_recent_audio_command_by_mac"):
            cmd = store.find_recent_audio_command_by_mac(mac_with_colons) or store.find_recent_audio_command_by_mac(raw_mac)
            if cmd and cmd.get("owner_id"):
                return int(cmd["owner_id"])
    except Exception as e:
        logger.debug("Audio queue lookup by MAC failed: %s", e)

    # Jika tidak terikat di token slot, registered_devices, atau antrean audio_queue 30 detik yang cocok persis:
    # Kembalikan None (jangan pernah mengaitkan board ke sembarang user).
    return None


def format_duration(sec_or_str) -> str:
    if not sec_or_str:
        return ""
    if isinstance(sec_or_str, str):
        sec_or_str = sec_or_str.strip()
        if ":" in sec_or_str:
            return sec_or_str
        try:
            sec_or_str = int(float(sec_or_str))
        except Exception:
            return ""
    if isinstance(sec_or_str, (int, float)):
        s = int(sec_or_str)
        m = s // 60
        sec = s % 60
        if m >= 60:
            h = m // 60
            m = m % 60
            return f"{h}:{m:02d}:{sec:02d}"
        return f"{m:02d}:{sec:02d}"
    return ""


def youtube_search(query: str, max_results: int = 5) -> list:
    if not yt_dlp:
        raise ValueError("yt_dlp tidak tersedia.")
    raw_q = (query or "").strip()
    if not raw_q:
        return []

    from xiaozhi.core.utils import (
        extract_youtube_video_id,
        extract_tiktok_media_info,
        normalize_tiktok_url_for_ytdlp,
    )

    # 1. Direct YouTube Video URL or 11-character Video ID
    direct_vid = extract_youtube_video_id(raw_q)
    if direct_vid:
        try:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
            }
            with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={direct_vid}", download=False)
                if info:
                    v_title = info.get("title", "") or f"YouTube Video ({direct_vid})"
                    v_dur = format_duration(info.get("duration") or info.get("duration_string"))
                    thumbs = info.get("thumbnails", [])
                    v_thumb = thumbs[-1].get("url", "") if thumbs else ""
                    return [{
                        "title": v_title,
                        "video_id": direct_vid,
                        "video_url": f"https://www.youtube.com/watch?v={direct_vid}",
                        "duration": v_dur,
                        "thumbnail": v_thumb,
                        "stream_url": f"/api/audio/stream/{direct_vid}",
                    }]
        except Exception as exc:
            logger.warning("Direct video extraction for %s failed (%s), fallback to search", direct_vid, exc)

    # 2. TikTok Video URL, Shortlink, or tt_ ID
    is_tiktok = (
        raw_q.startswith("tt_")
        or "tiktok.com" in raw_q.lower()
        or "douyin.com" in raw_q.lower()
    )
    if is_tiktok:
        tt_info = extract_tiktok_media_info(raw_q)
        tt_vid = tt_info.get("video_id") if tt_info else (raw_q if raw_q.startswith("tt_") else f"tt_{raw_q[-10:]}")
        norm_url = normalize_tiktok_url_for_ytdlp(tt_info.get("canonical_url") if tt_info else raw_q)
        try:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "socket_timeout": 15,
            }
            with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
                info = ydl.extract_info(norm_url, download=False)
                if info:
                    v_title = info.get("title", "") or f"TikTok Video ({tt_vid})"
                    v_dur = format_duration(info.get("duration") or info.get("duration_string"))
                    thumbs = info.get("thumbnails", [])
                    v_thumb = thumbs[-1].get("url", "") if thumbs else ""
                    return [{
                        "title": v_title,
                        "video_id": tt_vid,
                        "video_url": norm_url,
                        "duration": v_dur,
                        "thumbnail": v_thumb,
                        "stream_url": f"/api/audio/stream/{tt_vid}",
                    }]
        except Exception as exc:
            logger.warning("Direct TikTok extraction for %s failed (%s)", norm_url, exc)
            return [{
                "title": f"TikTok Audio ({tt_vid})",
                "video_id": tt_vid,
                "video_url": norm_url,
                "duration": "",
                "thumbnail": "",
                "stream_url": f"/api/audio/stream/{tt_vid}",
            }]

    # 2. YouTube Playlist URL
    m_list = re.search(r"[?&]list=([a-zA-Z0-9_-]+)", raw_q)
    if m_list:
        playlist_id = m_list.group(1)
        try:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "max_downloads": max_results,
            }
            with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
                res = ydl.extract_info(f"https://www.youtube.com/playlist?list={playlist_id}", download=False)
                entries = res.get("entries", [])
                items = []
                for entry in entries[:max_results]:
                    entry_id = entry.get("id", "")
                    if entry_id:
                        thumbs = entry.get("thumbnails", [])
                        items.append({
                            "title": entry.get("title", ""),
                            "video_id": entry_id,
                            "video_url": f"https://www.youtube.com/watch?v={entry_id}",
                            "duration": format_duration(entry.get("duration") or entry.get("duration_string")),
                            "thumbnail": thumbs[-1].get("url", "") if thumbs else "",
                            "stream_url": f"/api/audio/stream/{entry_id}",
                        })
                if items:
                    return items
        except Exception as exc:
            logger.warning("Playlist extraction for %s failed (%s), fallback to search", playlist_id, exc)

    # 3. Clean search keywords: strip conversational prefixes & suffixes
    clean_q = re.sub(
        r"(?i)^(?:tolong\s+)?(?:putar(?:kan)?|setel(?:kan)?|mainkan|cari(?:kan)?|dengarkan|play)\s+(?:lagu|musik|video)?\s*",
        "",
        raw_q,
    ).strip()
    clean_q = re.sub(r"(?i)\s+(?:di\s+)?youtube(?:\s+music)?$", "", clean_q).strip()
    target_q = clean_q if clean_q else raw_q

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "default_search": "ytsearch",
        "max_downloads": max_results,
    }
    with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
        result = ydl.extract_info(f"ytsearch{max_results}:{target_q}", download=False)
        entries = result.get("entries", [])
        items = []
        for entry in entries[:max_results]:
            video_id = entry.get("id", "")
            items.append({
                "title": entry.get("title", ""),
                "video_id": video_id,
                "video_url": f"https://www.youtube.com/watch?v={video_id}",
                "duration": format_duration(entry.get("duration") or entry.get("duration_string")),
                "thumbnail": entry.get("thumbnails", [{}])[-1].get("url", "") if entry.get("thumbnails") else "",
                "stream_url": f"/api/audio/stream/{video_id}",
            })
        return items


def _fetch_user(store, user_id: Optional[int]) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    try:
        uid = int(user_id)
        if hasattr(store, "get_user"):
            return store.get_user(uid)
        if hasattr(store, "get_user_by_id"):
            return store.get_user_by_id(uid)
    except Exception:
        pass
    return None


def _resolve_stream_user_and_info(store, video_id: str, request: Request, owner_id: Optional[int] = None, mac: Optional[str] = None, token: Optional[str] = None):
    user = None
    title = ""
    clean_mac = mac if isinstance(mac, str) else ""
    clean_token = token if isinstance(token, str) else ""
    resolved_owner = owner_id if isinstance(owner_id, int) else None
    device_mac = clean_mac.strip()
    if not device_mac and hasattr(request, "headers"):
        device_mac = (
            request.headers.get("Device-Id", "") or
            request.headers.get("X-Device-Mac", "") or
            request.headers.get("X-MAC-Address", "") or
            request.headers.get("X-Device-Id", "") or
            request.headers.get("device_id", "") or
            request.headers.get("mac", "")
        ).strip()
    if not device_mac and hasattr(request, "query_params"):
        device_mac = (
            request.query_params.get("mac", "") or
            request.query_params.get("device_id", "")
        ).strip()

    # 1. Highest priority: explicit owner_id from query parameter
    if resolved_owner:
        user = _fetch_user(store, resolved_owner)

    # 2. Check recent audio_queue for this video_id (created in last 20 minutes)
    # This directly identifies the user who just asked XiaoZhi to play this song!
    if not user and hasattr(store, "find_recent_audio_command_by_video_id"):
        try:
            cmd = store.find_recent_audio_command_by_video_id(video_id, minutes=20)
            if cmd and cmd.get("owner_id"):
                user = _fetch_user(store, cmd["owner_id"])
                if cmd.get("title") and not title:
                    title = cmd["title"]
        except Exception as e:
            logger.debug("Error resolving user from audio_queue: %s", e)

    # 3. If still not resolved, check MCP token
    if not user and clean_token:
        try:
            owner = store.find_user_by_mcp_token(token)
            if owner and owner.get("user_id"):
                user = _fetch_user(store, owner["user_id"])
        except Exception:
            pass

    # 4. If still not resolved, lookup user by device_mac in registered_devices
    if not user and device_mac:
        try:
            resolved_id = _resolve_owner_for_device(store, device_mac, video_id=video_id)
            if resolved_id:
                user = _fetch_user(store, resolved_id)
        except Exception:
            pass

    # 5. Check active session user (web browser session)
    if not user:
        try:
            session_user = get_current_user(request)
            if session_user:
                user = session_user
        except Exception:
            pass

    # 6. Fallback: recent audio_queue record within 45 minutes
    if not user and hasattr(store, "find_recent_audio_command_by_video_id"):
        try:
            cmd = store.find_recent_audio_command_by_video_id(video_id, minutes=45)
            if cmd and cmd.get("owner_id"):
                user = _fetch_user(store, cmd["owner_id"])
                if cmd.get("title") and not title:
                    title = cmd["title"]
        except Exception:
            pass

    # If user known but device_mac not provided in request, check if user already has registered MAC
    if user and not device_mac and hasattr(store, "get_user_mac_address"):
        try:
            device_mac = store.get_user_mac_address(user["id"]) or ""
        except Exception:
            pass

    # Extract detected_chip
    detected_chip = ""
    if hasattr(request, "query_params") and request.query_params.get("chip"):
        detected_chip = request.query_params.get("chip", "").strip().lower()
    if not detected_chip and hasattr(request, "headers"):
        detected_chip = (
            request.headers.get("X-Device-Chip", "") or
            request.headers.get("Device-Chip", "") or
            request.headers.get("X-Chip", "") or
            request.headers.get("X-Chip-Type", "")
        ).strip().lower()

    # Auto-register / rebind device MAC to this user in registered_devices
    # Validasi dulu apakah MCP terhubung sebelum mengikat user ke board!
    if user and device_mac and hasattr(store, "register_device"):
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                user_id = user["id"]
                dev_name, dev_type = _format_chip_name_and_type(detected_chip, clean_mac)
                if _can_bind_device_to_user(user_id):
                    res = store.register_device(
                        user_id,
                        device_id=clean_mac,
                        name=dev_name,
                        device_type=dev_type,
                        notes="Tertaut saat stream lagu ESP32 (MCP Terhubung)"
                    )
                    logger.info(f"[STREAM MAC] Device MAC {clean_mac} ({dev_type}) berhasil diikat ke user {user_id} ({user.get('username')}) [MCP AKTIF] -> {res}")
                    
                    # Auto-lock board MAC ke slot MCP pengguna (Slot 1..3)
                    if hasattr(store, "list_user_xiaozhi_tokens") and hasattr(store, "bind_board_to_slot"):
                        try:
                            user_tokens = store.list_user_xiaozhi_tokens(user_id)
                            target_slot = None
                            for t in user_tokens:
                                if t.get("board_mac") == clean_mac:
                                    target_slot = t["slot_number"]
                                    break
                            if not target_slot:
                                for t in user_tokens:
                                    if not t.get("board_mac"):
                                        target_slot = t["slot_number"]
                                        break
                            if target_slot:
                                store.bind_board_to_slot(user_id, slot=target_slot, device_mac=clean_mac, request_id="stream_audio")
                                try:
                                    from xiaozhi.services.mcp_service import set_mcp_connection_state, current_mcp_token_hash
                                    th = current_mcp_token_hash(user_id, slot=target_slot)
                                    set_mcp_connection_state(user_id, th, connected=True, slot=target_slot, board_mac=clean_mac, message=f"Board {clean_mac} auto-bound")
                                except Exception:
                                    pass
                        except Exception as b_exc:
                            logger.warning(f"Gagal auto-lock slot MAC stream: {b_exc}")
                else:
                    if hasattr(store, "record_device_activity"):
                        store.record_device_activity(clean_mac, user_id)
                    logger.warning(f"[STREAM MAC] Board MAC {clean_mac} TIDAK ditautkan ke user {user_id} karena MCP tidak terhubung.")
            except Exception as exc:
                logger.error(f"[STREAM MAC ERROR] Gagal memproses MAC {clean_mac}: {exc}")

    return user, title, device_mac



def _format_chip_name_and_type(chip: Optional[str], clean_mac: str):
    c = (chip or "").lower().replace("-", "").strip()
    if "s3" in c:
        return f"ESP32-S3 ({clean_mac[-5:]})", "esp32-s3"
    elif "c3" in c:
        return f"ESP32-C3 ({clean_mac[-5:]})", "esp32-c3"
    elif "p4" in c:
        return f"ESP32-P4 ({clean_mac[-5:]})", "esp32-p4"
    elif "s2" in c:
        return f"ESP32-S2 ({clean_mac[-5:]})", "esp32-s2"
    elif c:
        return f"ESP32 ({clean_mac[-5:]})", c
    return f"ESP32 ({clean_mac[-5:]})", "esp32"


def resolve_chip_audio_profile(chip: Optional[str] = None, requested_sr: Optional[int] = None) -> int:
    """
    Menentukan sample_rate transcode Ogg/Opus berdasarkan tipe chip ESP32:
    - esp32-c3 / esp32c3:
      Codec hardware native 16kHz, single-core 160MHz tanpa PSRAM.
      Menggunakan sample_rate=16000 (16k) agar tidak ada overhead resampler di CPU C3,
      mencegah suara down/patah-patah dan audio jernih optimal.
    - esp32-s3 / esp32s3 / esp32-p4:
      Dual-core 240MHz + PSRAM, codec hi-fi.
      Menggunakan sample_rate=24000 (24k) untuk fidelity suara maksimal.
    - default / lain-lain: 24000 (atau sesuai requested_sr jika ada)
    """
    if requested_sr in (16000, 24000, 48000):
        return requested_sr

    chip_str = (chip or "").lower().strip()
    if "c3" in chip_str:
        return 16000
    if "s3" in chip_str or "p4" in chip_str:
        return 24000
    return 24000


def resolve_adaptive_bitrate(requested_br: str, rssi: Optional[int] = None, chip: Optional[str] = None) -> str:
    """
    Intelligently select the optimal Opus bitrate based on requested value, ESP32 Wi-Fi RSSI, and chip profile.
    ESP32-S3 (Dual Core 240MHz, 8MB PSRAM):
      - RSSI >= -65 dBm (Sinyal Sangat Kuat): 48k (Studio Quality Mono)
      - -75 to -65 dBm (Sinyal Kuat): 32k (High Quality)
      - -82 to -75 dBm (Sinyal Sedang): 24k
      - -88 to -82 dBm (Sinyal Lemah): 16k
      - < -88 dBm (Sinyal Sangat Lemah): 12k (Batas minimum aman S3)
    ESP32-C3 (Single Core 160MHz, No PSRAM):
      - RSSI >= -65 dBm (Sinyal Sangat Kuat): 16k
      - -75 to -65 dBm (Sinyal Kuat): 12k
      - -85 to -75 dBm (Sinyal Sedang): 10k
      - < -85 dBm (Sinyal Lemah): 8k
    """
    br_str = (requested_br or "").lower().strip()
    valid_bitrates = {"6k", "8k", "9k", "10k", "11k", "12k", "16k", "20k", "24k", "30k", "32k", "48k"}
    if br_str and br_str in valid_bitrates and br_str != "auto":
        return br_str

    valid_rssi = int(rssi) if isinstance(rssi, (int, float)) else None
    is_s3 = bool(chip and "s3" in chip.lower())
    is_c3 = bool(chip and "c3" in chip.lower())

    if is_s3:
        if valid_rssi is not None and valid_rssi < 0:
            if valid_rssi >= -65:
                return "48k"
            elif valid_rssi >= -75:
                return "32k"
            elif valid_rssi >= -82:
                return "24k"
            elif valid_rssi >= -88:
                return "16k"
            else:
                return "12k"
        return "48k"

    if is_c3:
        if valid_rssi is not None and valid_rssi < 0:
            if valid_rssi >= -65:
                return "16k"
            elif valid_rssi >= -75:
                return "12k"
            elif valid_rssi >= -85:
                return "10k"
            else:
                return "8k"
        return "16k"

    if valid_rssi is not None and valid_rssi < 0:
        if rssi >= -65:
            return "24k"
        elif rssi >= -75:
            return "16k"
        elif rssi >= -85:
            return "12k"
        else:
            return "8k"
    return "24k"


async def _stream_cached_opus_audio(
    video_id: str,
    cache_path: Path,
    bitrate: str = "11k",
    sample_rate: int = 24000,
    user_id: Optional[int] = None,
    username: str = "",
    title: str = "",
    device_mac: str = "",
    chip: str = "",
) -> AsyncGenerator[bytes, None]:
    """Stream audio directly from local .opus disk cache without running FFmpeg or yt-dlp (0% CPU)."""
    session = playback_tracker.start_session(
        user_id=user_id if user_id is not None else 0,
        username=username or (f"user-{user_id}" if user_id else "ESP32 Board"),
        video_id=video_id,
        title=title or f"Video {video_id} (Cached)",
        stream_type="HTTP Cache",
        device_mac=device_mac or "ESP32 Board",
        bitrate=f"{bitrate}@{sample_rate//1000}kHz",
        chip=chip or ""
    )

    total_bytes = 0
    loop_count = 0
    end_reason = "finished"
    br_num_match = re.match(r"^(\d+)", str(bitrate).strip().lower())
    bitrate_kbps = int(br_num_match.group(1)) if br_num_match else 24
    nominal_bps = (bitrate_kbps * 1000) // 8
    # Berikan 45% delivery headroom di atas nominal bitrate agar buffer ESP32 selalu terisi mantap
    bytes_per_sec = max(1800, int(nominal_bps * 1.45))
    target_send_time = time.monotonic()
    logger.info(f"Starting cached YouTube stream for {video_id} from {cache_path} (user={user_id})")

    try:
        with open(cache_path, "rb") as f:
            while True:
                if session and session.abort_event.is_set():
                    logger.info(f"Cached stream aborted by admin for video {video_id}")
                    end_reason = "aborted"
                    break

                chunk = f.read(1536)
                if not chunk:
                    logger.info(f"Cached stream for {video_id} reached EOF, total={total_bytes} bytes")
                    break

                total_bytes += len(chunk)
                loop_count += 1
                if session:
                    session.record_chunk(len(chunk))

                if total_bytes % (1536 * 50) == 0:
                    logger.info(f"Cached stream for {video_id}: sent {total_bytes // 1024} KB")

                # Adaptive Pacing:
                # 15 chunk pertama (~23KB = ~6-8 detik audio) dikirim instan tanpa delay agar buffer ESP32 penuh.
                # Setelahnya dialirkan dengan 45% headroom agar tidak pernah kering dan tidak membanjiri RAM ESP32.
                if loop_count > 15:
                    chunk_duration = len(chunk) / bytes_per_sec
                    target_send_time += chunk_duration
                    sleep_sec = target_send_time - time.monotonic()
                    if sleep_sec > 0:
                        await asyncio.sleep(min(sleep_sec, 0.4))
                    elif sleep_sec < -1.5:
                        target_send_time = time.monotonic()
                else:
                    await asyncio.sleep(0.001)

                yield chunk
    except (asyncio.CancelledError, GeneratorExit):
        end_reason = "cancelled"
        logger.warning(f"Cached stream for {video_id} client disconnected or cancelled after {total_bytes} bytes")
    except Exception as exc:
        end_reason = "error"
        logger.error(f"Cached stream for {video_id} error after {total_bytes} bytes: {exc}")
    finally:
        if session:
            playback_tracker.end_session(session.session_id, reason=end_reason)
        logger.info(f"Cached stream for {video_id} closed, reason={end_reason}")


async def _stream_opus_audio(
    video_id: str,
    source_url: str,
    bitrate: str = "11k",
    sample_rate: int = 24000,
    rssi: Optional[int] = None,
    start_sec: float = 0.0,
    user_id: Optional[int] = None,
    username: str = "",
    title: str = "",
    device_mac: str = "",
    chip: str = "",
    cache_path: Optional[Path] = None,
    radio: bool = False,
) -> AsyncGenerator[bytes, None]:
    br = resolve_adaptive_bitrate(bitrate, rssi, chip=chip)
    ffmpeg_bin = _FFMPEG_PATH or shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg tidak terpasang di server.")

    session = playback_tracker.start_session(
        user_id=user_id if user_id is not None else 0,
        username=username or (f"user-{user_id}" if user_id else "ESP32 Board"),
        video_id=video_id,
        title=title or f"Video {video_id}",
        stream_type="Radio Live" if radio else "HTTP Stream",
        device_mac=device_mac or "ESP32 Board",
        bitrate=f"{br}@{sample_rate//1000}kHz",
        chip=chip or ""
    )

    cmd = [
        ffmpeg_bin,
    ]
    if radio:
        cmd.extend(["-nostdin", "-protocol_whitelist", "https,tls,tcp,crypto", "-rw_timeout", "12000000"])
    radio_hls = radio and urlsplit(source_url).path.lower().endswith(".m3u8")
    if start_sec > 0:
        cmd.extend(["-ss", f"{start_sec:.2f}"])
    cmd.extend([
        "-reconnect", "1",
        "-reconnect_at_eof", "0" if radio_hls else "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-headers", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)\r\n",
        "-i", source_url,
        "-vn",
        "-ac", "1",
        "-ar", str(sample_rate),
        "-c:a", "libopus",
        "-b:a", br,
        "-vbr", "on",
        "-compression_level", "5",
        "-application", "audio",
        "-flush_packets", "1",
        "-frame_duration", "60",
        "-page_duration", "60000",
        "-f", "ogg",
        "pipe:1"
    ])

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL
    )

    total_bytes = 0
    loop_count = 0
    end_reason = "finished"
    br_num_match = re.match(r"^(\d+)", str(br).strip().lower())
    bitrate_kbps = int(br_num_match.group(1)) if br_num_match else 24
    nominal_bps = (bitrate_kbps * 1000) // 8
    # Berikan 45% delivery headroom di atas nominal bitrate agar buffer ESP32 selalu terisi mantap
    bytes_per_sec = max(1800, int(nominal_bps * 1.45))
    target_send_time = time.monotonic()
    stream_label = "Radio" if radio else "YouTube"
    logger.info(f"Starting {stream_label} stream for {video_id}, FFmpeg PID={proc.pid} (user={user_id})")

    tmp_cache_path: Optional[Path] = None
    tmp_cache_file = None
    if cache_path:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_cache_path = cache_path.with_name(f"{cache_path.name}.tmp.{os.getpid()}.{time.time()}")
            tmp_cache_file = open(tmp_cache_path, "wb")
        except Exception as exc:
            logger.warning("Failed initializing cache temp file for %s: %s", video_id, exc)
            tmp_cache_path = None
            tmp_cache_file = None

    try:
        while True:
            if session and session.abort_event.is_set():
                logger.info(f"Stream aborted by admin for video {video_id}")
                end_reason = "aborted"
                break
            try:
                if radio:
                    chunk = await asyncio.wait_for(proc.stdout.read(1536), timeout=0.5)
                else:
                    chunk = await proc.stdout.read(1536)
            except asyncio.TimeoutError:
                if not radio:
                    raise
                continue
            if not chunk:
                if total_bytes == 0:
                    end_reason = "error"
                    logger.error(f"{stream_label} stream for {video_id} failed on start (0 bytes), FFmpeg returncode={proc.returncode}")
                    raise RuntimeError(f"FFmpeg failed to stream audio for {video_id}")
                if radio and await proc.wait() != 0:
                    end_reason = "error"
                logger.info(f"{stream_label} stream for {video_id} reached EOF, total={total_bytes} bytes")
                break
            total_bytes += len(chunk)
            loop_count += 1
            if session:
                session.record_chunk(len(chunk))

            if tmp_cache_file:
                try:
                    tmp_cache_file.write(chunk)
                except Exception as exc:
                    logger.warning("Failed writing audio cache chunk for %s: %s", video_id, exc)
                    try:
                        tmp_cache_file.close()
                    except Exception:
                        pass
                    tmp_cache_file = None

            if total_bytes % (1536 * 50) == 0:
                logger.info(f"{stream_label} stream for {video_id}: sent {total_bytes // 1024} KB")

            # Adaptive Pacing:
            # 15 chunk pertama (~23KB = ~6-8 detik audio) dikirim instan tanpa delay agar buffer ESP32 penuh.
            # Setelahnya dialirkan dengan 45% headroom agar tidak pernah kering dan tidak membanjiri RAM ESP32.
            if loop_count > 15:
                chunk_duration = len(chunk) / bytes_per_sec
                target_send_time += chunk_duration
                sleep_sec = target_send_time - time.monotonic()
                if sleep_sec > 0:
                    await asyncio.sleep(min(sleep_sec, 0.4))
                elif sleep_sec < -1.5:
                    target_send_time = time.monotonic()

            yield chunk
    except (asyncio.CancelledError, GeneratorExit) as exc:
        end_reason = "cancelled"
        logger.warning(f"{stream_label} stream for {video_id} client disconnected or cancelled after {total_bytes} bytes")
    except Exception as exc:
        end_reason = "error"
        logger.error(f"{stream_label} stream for {video_id} error after {total_bytes} bytes: {exc}")
    finally:
        if tmp_cache_file:
            try:
                tmp_cache_file.flush()
                tmp_cache_file.close()
            except Exception:
                pass
            tmp_cache_file = None

        if tmp_cache_path:
            if end_reason == "finished" and total_bytes > 10240 and tmp_cache_path.exists():
                try:
                    tmp_cache_path.replace(cache_path)
                    logger.info("Successfully cached playlist audio for %s -> %s (%d bytes)", video_id, cache_path, total_bytes)
                except Exception as exc:
                    logger.warning("Failed finalizing cache file %s: %s", cache_path, exc)
                    try:
                        tmp_cache_path.unlink(missing_ok=True)
                    except Exception:
                        pass
            else:
                try:
                    tmp_cache_path.unlink(missing_ok=True)
                except Exception:
                    pass
                logger.info("Discarded incomplete audio cache for %s (reason=%s, bytes=%d)", video_id, end_reason, total_bytes)

        if session:
            playback_tracker.end_session(session.session_id, reason=end_reason)
        if proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        logger.info(f"{stream_label} stream for {video_id} closed, proc_returncode={proc.returncode}")


@router.get("/api/audio/stream/{video_id}")
async def audio_stream_ogg_opus(
    video_id: str,
    request: Request,
    br: str = "auto",
    chip: Optional[str] = Query(None),
    rssi: Optional[int] = Query(None),
    start: float = 0.0,
    owner_id: Optional[int] = Query(None),
    mac: Optional[str] = Query(None),
    token: Optional[str] = Query(None),
):
    """Real-time Ogg/Opus transcoding stream for ESP32 hardware decoder with adaptive bitrate, chip profiling, seek resume, and playlist disk caching."""
    # Resolve chip from query or header
    detected_chip = (
        chip or
        request.headers.get("X-Device-Chip", "") or
        request.headers.get("Device-Chip", "") or
        request.headers.get("X-Chip", "")
    ).strip().lower()

    # Read RSSI from query param or header
    if rssi is None:
        header_rssi = request.headers.get("X-WiFi-RSSI", "")
        if header_rssi:
            try:
                rssi = int(header_rssi.strip())
            except ValueError:
                rssi = None

    selected_br = resolve_adaptive_bitrate(br, rssi, chip=detected_chip)
    sample_rate = resolve_chip_audio_profile(detected_chip)

    store = get_store()
    if is_radio_id(video_id):
        playback = resolve_radio_playback(store, video_id, request.query_params.get("radio_ticket", ""))
        if playback is None:
            device_mac = (
                mac
                or request.headers.get("X-Device-Mac", "")
                or request.headers.get("X-Device-Id", "")
                or request.headers.get("Device-Id", "")
            )
            if device_mac:
                device_owner = _resolve_owner_for_device(store, device_mac, video_id=video_id)
                if device_owner and hasattr(store, "find_playlist_track_by_video_id"):
                    device_track = store.find_playlist_track_by_video_id(video_id, owner_id=device_owner)
                    station = get_radio_station(video_id)
                    if device_track and station and device_track.get("is_active", True):
                        playback = (device_owner, device_track, station)
        if playback is None:
            raise HTTPException(status_code=403, detail="Sesi radio tidak valid. Minta Xiaozhi memutar ulang.")
        radio_owner, radio_track, station = playback
        return StreamingResponse(
            _stream_opus_audio(
                video_id, station.stream_url, bitrate=selected_br, sample_rate=sample_rate, rssi=rssi,
                user_id=radio_owner, title=radio_track["title"],
                device_mac=mac or request.headers.get("Device-Id", ""), chip=detected_chip, radio=True,
            ),
            media_type="audio/ogg",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Audio-Sample-Rate": str(sample_rate)},
        )
    user, title, device_mac = _resolve_stream_user_and_info(store, video_id, request, owner_id=owner_id, mac=mac, token=token)
    user_id = user["id"] if user else None
    username = user["username"] if user else ""

    # Check YouTube Music permission for this user
    if user_id:
        features = store.get_user_features(user_id) if hasattr(store, "get_user_features") else {}
        if not features.get("youtube_music", True):
            logger.warning(f"YouTube stream rejected for user {user_id} ({username}): feature youtube_music disabled.")
            raise HTTPException(
                status_code=403,
                detail="Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."
            )

    logger.info(
        f"Stream request for {video_id}: chip={detected_chip or 'default'} -> sample_rate={sample_rate}Hz, "
        f"requested_br={br}, rssi={rssi} dBm -> selected_br={selected_br}"
    )

    # ── AUDIO CACHE FOR PLAYLIST ONLY ──────────────────────────────────────────
    # Cek apakah lagu ini terdaftar di playlist (milik user saat ini atau user mana pun di database)
    is_playlist_track = False
    playlist_item = None
    if hasattr(store, "find_playlist_track_by_video_id"):
        try:
            playlist_item = store.find_playlist_track_by_video_id(video_id, owner_id=user_id) or store.find_playlist_track_by_video_id(video_id)
            if playlist_item:
                is_playlist_track = True
                if not title:
                    title = playlist_item.get("title") or ""
        except Exception as exc:
            logger.debug("Playlist cache check error: %s", exc)

    cache_preferred_br = selected_br
    if (
        is_playlist_track
        and playlist_item
        and sample_rate == 24000
        and (not br or br.strip().lower() == "auto")
        and playlist_item.get("audio_quality")
    ):
        cache_preferred_br = normalize_audio_quality(playlist_item.get("audio_quality"))

    cache_file = None
    cache_sample_rate = sample_rate
    cache_bitrate = cache_preferred_br
    if is_playlist_track:
        cache_file, cache_sample_rate, cache_bitrate = _select_playlist_cache_file(
            video_id, sample_rate, cache_preferred_br
        )

    # Fast Path: Jika lagu ada di cache playlist dan diputar dari awal (start == 0)
    # Langsung stream dari disk (0% CPU, no yt-dlp, no FFmpeg)!
    if is_playlist_track and start == 0.0 and cache_file is not None:
        logger.info(
            f"Serving CACHED playlist audio for {video_id} (size={cache_file.stat().st_size}B, file={cache_file.name}, sr={cache_sample_rate}Hz, br={cache_bitrate})"
        )
        return StreamingResponse(
            _stream_cached_opus_audio(
                video_id=video_id,
                cache_path=cache_file,
                bitrate=cache_bitrate,
                sample_rate=cache_sample_rate,
                user_id=user_id,
                username=username,
                title=title or f"Playlist Track {video_id}",
                device_mac=device_mac,
                chip=detected_chip,
            ),
            media_type="audio/ogg",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "Accept-Ranges": "none",
                "X-Adaptive-Bitrate": cache_bitrate,
                "X-Adaptive-RSSI": str(rssi if rssi is not None else "N/A"),
                "X-Device-MAC": device_mac or "none",
                "X-Device-Chip": detected_chip or "unknown",
                "X-Audio-Sample-Rate": str(cache_sample_rate),
                "X-Audio-Cache": "HIT",
                "X-MAC-Status": "Tersimpan OK" if device_mac else "none",
            }
        )

    # Cache Miss atau bukan dari awal (seek) atau bukan lagu playlist:
    target_url = None
    if playlist_item and playlist_item.get("youtube_url"):
        target_url = playlist_item.get("youtube_url")

    if not target_url and video_id.startswith("tt_"):
        if hasattr(store, "find_recent_audio_command_by_video_id"):
            try:
                cmd = store.find_recent_audio_command_by_video_id(video_id, minutes=60)
                if cmd and cmd.get("video_url"):
                    target_url = cmd.get("video_url")
            except Exception:
                pass
        if not target_url and hasattr(store, "find_playlist_track_by_video_id"):
            try:
                trk = store.find_playlist_track_by_video_id(video_id, owner_id=user_id)
                if trk and trk.get("youtube_url"):
                    target_url = trk.get("youtube_url")
            except Exception:
                pass

    try:
        source_url, extracted_title = await extract_audio_url(video_id, target_url=target_url)
        if not source_url:
            raise ValueError("Direct audio stream tidak ditemukan.")
        if not title:
            title = extracted_title
    except Exception as exc:
        logger.warning("Extraction failed for video %s: %s", video_id, exc)
        media_name = "TikTok" if video_id.startswith("tt_") else "YouTube"
        raise HTTPException(status_code=404, detail=f"Gagal mengekstrak audio {media_name}: {exc}")

    cache_target = cache_file if (is_playlist_track and start == 0.0) else None

    return StreamingResponse(
        _stream_opus_audio(
            video_id,
            source_url=source_url,
            bitrate=selected_br,
            sample_rate=sample_rate,
            rssi=rssi,
            start_sec=start,
            user_id=user_id,
            username=username,
            title=title,
            device_mac=device_mac,
            chip=detected_chip,
            cache_path=cache_target,
        ),
        media_type="audio/ogg",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Accept-Ranges": "none",
            "X-Adaptive-Bitrate": selected_br,
            "X-Adaptive-RSSI": str(rssi if rssi is not None else "N/A"),
            "X-Device-MAC": device_mac or "none",
            "X-Device-Chip": detected_chip or "unknown",
            "X-Audio-Sample-Rate": str(sample_rate),
            "X-Audio-Cache": "MISS" if is_playlist_track else "BYPASS",
            "X-MAC-Status": "Tersimpan OK" if device_mac else "none",
        }
    )


@router.get("/api/audio/cache/status")
async def audio_cache_status():
    """Mengembalikan ringkasan status audio cache di VPS."""
    try:
        AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cached_files = [f for f in AUDIO_CACHE_DIR.glob("*.opus") if f.is_file()]
        total_size = sum(f.stat().st_size for f in cached_files)
        return {
            "success": True,
            "cache_dir": str(AUDIO_CACHE_DIR),
            "total_cached_tracks": len(cached_files),
            "total_size_bytes": total_size,
            "total_size_mb": round(total_size / (1024 * 1024), 2),
            "files": [
                {
                    "filename": f.name,
                    "size_bytes": f.stat().st_size,
                    "size_mb": round(f.stat().st_size / (1024 * 1024), 2),
                }
                for f in sorted(cached_files, key=lambda x: x.stat().st_mtime, reverse=True)[:50]
            ]
        }
    except Exception as exc:
        return {"success": False, "error": str(exc)}


@router.get("/api/audio/cache/status/{video_id}")
async def audio_track_cache_status(video_id: str):
    """Cek apakah sebuah video_id sudah tersimpan di cache disk VPS."""
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    matches = list(AUDIO_CACHE_DIR.glob(f"{safe_vid}_*.opus")) if AUDIO_CACHE_DIR.exists() else []
    return {
        "video_id": video_id,
        "is_cached": len(matches) > 0,
        "cached_files": [
            {
                "filename": m.name,
                "size_bytes": m.stat().st_size,
                "size_mb": round(m.stat().st_size / (1024 * 1024), 2),
            }
            for m in matches
        ]
    }


@router.get("/internal/audio/resolve/{video_id}")
async def internal_audio_resolve(video_id: str, request: Request, target_url: Optional[str] = Query(None)):
    """Internal endpoint called by Go Gateway to resolve direct YouTube stream URL using yt-dlp."""
    try:
        source_url, extracted_title = await extract_audio_url(video_id, target_url=target_url)
        if not source_url:
            raise HTTPException(status_code=404, detail="Direct audio stream tidak ditemukan.")
        return {
            "success": True,
            "video_id": video_id,
            "source_url": source_url,
            "title": extracted_title or f"Track {video_id}",
        }
    except Exception as exc:
        logger.warning(f"[INTERNAL AUDIO RESOLVE ERROR] {video_id}: {exc}")
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/internal/playback/start")
async def internal_playback_start(request: Request):
    """Internal endpoint called by Go Gateway to report when an audio stream starts."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    user_id = int(body.get("user_id") or 0)
    video_id = str(body.get("video_id") or "").strip()
    title = str(body.get("title") or "").strip()
    device_mac = str(body.get("device_mac") or "").strip()
    bitrate = str(body.get("bitrate") or "24k").strip()
    chip = str(body.get("chip") or "").strip()

    store = get_store()

    # ── AUTO-RESOLVE UNASSIGNED USER (Fix: ESP32 Board ID 0) ─────────────────
    if not user_id:
        try:
            # 1. Cek recent audio_queue berdasarkan video_id (paling akurat: siapa yang baru saja minta lagu ini diputar)
            if video_id and hasattr(store, "find_recent_audio_command_by_video_id"):
                cmd = store.find_recent_audio_command_by_video_id(video_id, minutes=45)
                if cmd and cmd.get("owner_id"):
                    user_id = int(cmd["owner_id"])
                    if not title and cmd.get("title"):
                        title = cmd["title"]
                    logger.info(f"[AUTO-RESOLVE] User {user_id} resolved from audio_queue for video_id {video_id}")

            # 2. Cek recent audio_queue berdasarkan device_mac (jika board ini pernah memutar lagu sebelumnya)
            if not user_id and device_mac and hasattr(store, "find_recent_audio_command_by_mac"):
                cmd_mac = store.find_recent_audio_command_by_mac(device_mac, minutes=60)
                if cmd_mac and cmd_mac.get("owner_id"):
                    user_id = int(cmd_mac["owner_id"])
                    if not title and cmd_mac.get("title"):
                        title = cmd_mac["title"]
                    logger.info(f"[AUTO-RESOLVE] User {user_id} resolved from audio_queue for MAC {device_mac}")

            # 3. Cek lewat _resolve_owner_for_device (token slot / registered_devices)
            if not user_id and device_mac:
                resolved = _resolve_owner_for_device(store, device_mac, video_id=video_id)
                if resolved:
                    user_id = int(resolved)
                    logger.info(f"[AUTO-RESOLVE] User {user_id} resolved from device mapping for MAC {device_mac}")

            # 4. Cek apakah lagu ini adalah lagu dari playlist salah satu user
            if not user_id and video_id and hasattr(store, "find_playlist_track_by_video_id"):
                pl_item = store.find_playlist_track_by_video_id(video_id)
                if pl_item and pl_item.get("owner_id"):
                    user_id = int(pl_item["owner_id"])
                    if not title and pl_item.get("title"):
                        title = pl_item["title"]
                    logger.info(f"[AUTO-RESOLVE] User {user_id} resolved from user playlist for video_id {video_id}")
        except Exception as exc:
            logger.warning("[AUTO-RESOLVE ERROR] Error resolving playback owner: %s", exc)

    user = store.get_user(user_id) if user_id else None
    username = user["username"] if user else (f"user-{user_id}" if user_id else "ESP32 Board")

    # ── AUTO-BIND DEVICE MAC TO USER SLOT & REGISTERED_DEVICES ──────────────
    if user_id and user and device_mac:
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                # 1. Auto-bind ke slot MCP user jika user punya slot kosong atau slot cocok
                if hasattr(store, "list_user_xiaozhi_tokens") and hasattr(store, "bind_board_to_slot"):
                    user_tokens = store.list_user_xiaozhi_tokens(user_id)
                    target_slot = None
                    for t in user_tokens:
                        if (t.get("board_mac") or "").replace(":", "").upper() == clean_mac.replace(":", ""):
                            target_slot = t.get("slot_number", 1)
                            break
                    if not target_slot:
                        for t in user_tokens:
                            if not (t.get("board_mac") or "").strip():
                                target_slot = t.get("slot_number", 1)
                                break
                    if target_slot:
                        bind_res = store.bind_board_to_slot(user_id, slot=target_slot, device_mac=clean_mac, request_id="auto_stream")
                        logger.info(f"[AUTO-BIND SLOT] MAC {clean_mac} auto-bound to User {user_id} ({username}) Slot {target_slot} -> {bind_res}")

                # 2. Register ke registered_devices jika belum ada
                if hasattr(store, "register_device"):
                    dev_name, dev_type = _format_chip_name_and_type(chip, clean_mac)
                    store.register_device(
                        user_id,
                        device_id=clean_mac,
                        name=dev_name,
                        device_type=dev_type,
                        notes="Auto-bound saat pemutaran stream YouTube"
                    )
            except Exception as bind_err:
                logger.warning(f"[AUTO-BIND ERROR] Gagal mengikat MAC {clean_mac} ke user {user_id}: {bind_err}")

    session = playback_tracker.start_session(
        user_id=user_id,
        username=username,
        video_id=video_id,
        title=title or f"YouTube {video_id}",
        stream_type="HTTP Stream",
        device_mac=device_mac,
        bitrate=bitrate,
        chip=chip,
    )

    from xiaozhi.routers.admin import broadcast_admin_users_update
    try:
        await broadcast_admin_users_update()
    except Exception:
        pass

    return {"success": True, "session_id": session.session_id}


@router.post("/internal/playback/progress")
async def internal_playback_progress(request: Request):
    """Internal endpoint called periodically by Go Gateway to report audio streaming byte progress."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    session_id = str(body.get("session_id") or "").strip()
    bytes_streamed = int(body.get("bytes_streamed") or 0)
    if session_id and bytes_streamed > 0:
        playback_tracker.update_bytes(session_id, bytes_streamed)
    return {"success": True}


@router.post("/internal/playback/end")
async def internal_playback_end(request: Request):
    """Internal endpoint called by Go Gateway to report when an audio stream ends."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    session_id = str(body.get("session_id") or "").strip()
    reason = str(body.get("reason") or "finished").strip()
    user_id = int(body.get("user_id") or 0)
    device_mac = str(body.get("device_mac") or "").strip()
    video_id = str(body.get("video_id") or "").strip()
    total_bytes = int(body.get("total_bytes") or 0)

    if session_id:
        if total_bytes > 0:
            playback_tracker.update_bytes(session_id, total_bytes)
        playback_tracker.end_session(session_id, reason=reason)
    elif user_id:
        playback_tracker.handle_device_status(user_id, reason, video_id=video_id, device_mac=device_mac)

    from xiaozhi.routers.admin import broadcast_admin_users_update
    try:
        await broadcast_admin_users_update()
    except Exception:
        pass

    return {"success": True}


@router.get("/api/audio/commands/{device_id}")
async def audio_commands_for_device(device_id: str, request: Request):
    """ESP32 firmware command poll endpoint."""
    store = get_store()
    owner_id = _resolve_owner_for_device(store, device_id)
    if not owner_id:
        return {"commands": []}

    # Record device activity timestamp without mutating hardware ownership
    if device_id and hasattr(store, "record_device_activity"):
        clean_mac = device_id[6:] if device_id.lower().startswith("esp32-") else device_id
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                store.record_device_activity(clean_mac, owner_id)
            except Exception:
                pass

    commands = store.get_pending_audio_commands(owner_id) if hasattr(store, "get_pending_audio_commands") else store.get_audio_commands(owner_id)

    formatted_commands = []
    base_url = str(request.base_url).rstrip("/")

    for cmd in commands:
        stream_url = cmd.get("stream_url", "")
        if stream_url.startswith("/"):
            stream_url = f"{base_url}{stream_url}"
        if device_id and stream_url.startswith("https://"):
            stream_url = stream_url.replace("https://", "http://", 1)

        formatted_commands.append({
            "id": str(cmd.get("id", "")),
            "title": cmd.get("title", ""),
            "stream_url": stream_url,
            "video_id": cmd.get("video_id", ""),
        })

    return {"commands": formatted_commands}


@router.post("/api/audio/ack/{command_id}")
async def audio_ack_for_device(command_id: str, request: Request):
    """ESP32 firmware playback ACK endpoint."""
    store = get_store()
    device_id = ""
    try:
        body = await request.json()
        device_id = str(body.get("device_id", "")).strip()
    except Exception:
        pass

    if not device_id:
        device_id = request.headers.get("Device-Id", "").strip() or request.headers.get("X-Device-Mac", "").strip()

    owner_id = _resolve_owner_for_device(store, device_id)
    if owner_id:
        store.ack_audio_command(owner_id, command_id)
        if device_id and hasattr(store, "register_device"):
            clean_mac = device_id[6:] if device_id.lower().startswith("esp32-") else device_id
            clean_mac = clean_mac.strip().upper()
            if len(clean_mac) >= 11:
                try:
                    if _can_bind_device_to_user(owner_id):
                        detected_chip = ""
                        try:
                            if isinstance(body, dict):
                                detected_chip = str(body.get("chip", "")).strip().lower()
                        except Exception:
                            pass
                        if not detected_chip:
                            detected_chip = (
                                request.headers.get("X-Device-Chip", "") or
                                request.headers.get("Device-Chip", "") or
                                request.headers.get("X-Chip", "") or
                                request.headers.get("X-Chip-Type", "")
                            ).strip().lower()
                        dev_name, dev_type = _format_chip_name_and_type(detected_chip, clean_mac)
                        store.register_device(
                            owner_id,
                            device_id=clean_mac,
                            name=dev_name,
                            device_type=dev_type,
                            notes="Tertaut saat ACK audio playback (MCP Terhubung)"
                        )
                    elif hasattr(store, "record_device_activity"):
                        store.record_device_activity(clean_mac, owner_id)
                except Exception:
                    pass
    return {"success": True}


@router.get("/api/youtube-audio/{video_id}")
async def youtube_audio_stream(video_id: str, request: Request):
    if not yt_dlp:
        raise HTTPException(status_code=503, detail="yt_dlp tidak tersedia.")
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Login diperlukan.")
    store = get_store()
    features = store.get_user_features(user["id"])
    if not features.get("youtube_music", True):
        raise HTTPException(status_code=403, detail="Fitur YouTube Music dinonaktifkan.")

    try:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "format": "bestaudio/best",
            "extractaudio": True,
            "audioformat": "opus",
            "audio_quality": 0,
        }
        if _FFMPEG_PATH:
            ydl_opts["ffmpeg_location"] = _FFMPEG_PATH

        with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            stream_url = info.get("url")
            if not stream_url:
                raise HTTPException(status_code=404, detail="Audio stream tidak ditemukan.")
            return JSONResponse({
                "success": True,
                "video_id": video_id,
                "title": info.get("title", ""),
                "stream_url": stream_url,
                "duration": info.get("duration_string", ""),
            })
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal mengambil audio: {str(exc)[:100]}")


@router.post("/api/audio/queue")
async def queue_audio(request: Request):
    user = require_user(request)
    store = get_store()
    features = store.get_user_features(user["id"]) if hasattr(store, "get_user_features") else {}
    if not features.get("youtube_music", True):
        raise HTTPException(
            status_code=403,
            detail="Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."
        )
    body = await request.json()
    title = str(body.get("title", "")).strip()
    stream_url = str(body.get("stream_url", "")).strip()
    video_url = str(body.get("video_url", "")).strip()
    duration = str(body.get("duration", "")).strip()
    video_id = str(body.get("video_id", "")).strip()
    if is_radio_id(video_id):
        raise HTTPException(status_code=403, detail="Putar stasiun radio lewat perintah suara Xiaozhi.")
    if not stream_url:
        if video_id:
            stream_url = f"/api/audio/stream/{video_id}"
        else:
            raise HTTPException(status_code=400, detail="stream_url diperlukan.")
    store.queue_audio_command(user["id"], title=title, stream_url=stream_url, video_url=video_url, duration=duration, video_id=video_id)
    return {"success": True, "message": f"Lagu '{title}' berhasil di-queue."}


@router.get("/api/audio/now-playing")
async def now_playing(request: Request):
    user = get_current_user(request)
    if not user:
        return {"success": False, "message": "Login diperlukan."}
    store = get_store()
    current = store.get_current_audio(user["id"])
    return {"success": True, "current": current}


@router.get("/api/audio/play_direct")
async def audio_play_direct(
    request: Request,
    q: str = Query(""),
    mac: str = Query(""),
    token: str = Query(""),
    owner_id: Optional[int] = Query(None),
):
    """Direct search and stream for ESP32 instant on-demand playback with auto MAC binding."""
    q = (q if isinstance(q, str) else "").strip()
    mac = (mac if isinstance(mac, str) else "").strip()
    token = (token if isinstance(token, str) else "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="Query required")
    store = get_store()

    # Extract device MAC
    device_mac = mac
    if not device_mac and hasattr(request, "headers"):
        device_mac = (
            request.headers.get("Device-Id", "") or
            request.headers.get("X-Device-Mac", "") or
            request.headers.get("X-MAC-Address", "") or
            request.headers.get("X-Device-Id", "") or
            request.headers.get("device_id", "") or
            request.headers.get("mac", "")
        ).strip()

    # Resolve owner
    resolved_owner_id = int(owner_id) if isinstance(owner_id, int) or (isinstance(owner_id, str) and owner_id.isdigit()) else None
    if not resolved_owner_id and token:
        owner = store.find_user_by_mcp_token(token)
        if owner and owner.get("user_id"):
            resolved_owner_id = owner["user_id"]
    if not resolved_owner_id and device_mac:
        resolved_owner_id = _resolve_owner_for_device(store, device_mac, query=q)
    if not resolved_owner_id:
        try:
            su = get_current_user(request)
            if su and su.get("id"):
                resolved_owner_id = su["id"]
        except Exception:
            pass

    # Check YouTube Music permission for owner
    if resolved_owner_id:
        features = store.get_user_features(resolved_owner_id) if hasattr(store, "get_user_features") else {}
        if not features.get("youtube_music", True):
            logger.warning(f"[PLAY DIRECT] Rejected for owner {resolved_owner_id}: youtube_music feature disabled.")
            return JSONResponse(
                status_code=403,
                content={
                    "success": False,
                    "error": "feature_disabled",
                    "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube.",
                    "detail": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube.",
                    "owner_id": resolved_owner_id,
                }
            )
        if hasattr(store, "consume_trial_playback"):
            trial_res = store.consume_trial_playback(resolved_owner_id)
            if not trial_res.get("allowed", True):
                logger.warning(f"[PLAY DIRECT] Rejected for owner {resolved_owner_id}: trial quota exhausted or disabled.")
                return JSONResponse(
                    status_code=403,
                    content={
                        "success": False,
                        "error": "feature_disabled",
                        "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube.",
                        "detail": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube.",
                        "owner_id": resolved_owner_id,
                    }
                )

    clean_mac = ""
    if device_mac:
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()

    base_url = os.getenv("SERVER_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")

    # Record device activity timestamp without mutating hardware ownership
    if resolved_owner_id and clean_mac and len(clean_mac) >= 11 and hasattr(store, "record_device_activity"):
        try:
            store.record_device_activity(clean_mac, resolved_owner_id)
        except Exception:
            pass

    # Confirmed video requests carry their exact stream URL. Skip playlist/title
    # lookup and avoid creating a second pending command for the device call.
    if resolved_owner_id and clean_mac and re.fullmatch(r"[A-Za-z0-9_-]{11}", q):
        try:
            for command in reversed(store.get_pending_audio_commands(resolved_owner_id)):
                if command.get("video_id") != q:
                    continue
                params = parse_qs(urlsplit(command["stream_url"]).query)
                created = datetime.fromisoformat(str(command["created_at"]))
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                command_mac = _normalize_mac(params.get("mac", [""])[0])
                device_mac = _normalize_mac(clean_mac)
                if params.get("mode") != ["video"]:
                    break
                device_matches = command_mac == device_mac if command_mac else (
                    store.find_user_by_active_token_mac(device_mac) == resolved_owner_id
                )
                if (
                    device_matches
                    and timedelta(0) <= datetime.now(timezone.utc) - created <= timedelta(minutes=2)
                ):
                    device_base = base_url.replace("https://", "http://", 1)
                    stream_params = urlencode({"owner_id": resolved_owner_id, "mac": clean_mac, "mode": "video"})
                    return {
                        "success": True, "video_id": q, "title": command["title"],
                        "duration": format_duration(command.get("duration")),
                        "stream_url": f"{device_base}/api/audio/stream/{q}?{stream_params}",
                        "owner_id": resolved_owner_id,
                    }
                break
        except Exception as exc:
            logger.debug("Confirmed video lookup failed: %s", type(exc).__name__)

    try:
        vid = ""
        title = ""
        target_video_url = ""
        matched_track = None
        results = None

        # 0. Cek apakah query langsung berupa URL stream audio internal (misal: /api/audio/stream/xyz)
        m_stream = re.search(r"/(?:api/)?audio/stream/([a-zA-Z0-9_-]+)", q)
        stream_vid = m_stream.group(1) if m_stream else q
        if is_radio_id(stream_vid):
            raise HTTPException(status_code=403, detail="Putar stasiun radio lewat perintah suara Xiaozhi.")
        elif m_stream:
            if resolved_owner_id and hasattr(store, "find_playlist_track_by_video_id"):
                try:
                    matched_track = store.find_playlist_track_by_video_id(stream_vid, owner_id=resolved_owner_id)
                    if matched_track:
                        vid = matched_track.get("video_id", stream_vid)
                        title = matched_track.get("title", "")
                        target_video_url = matched_track.get("youtube_url", "")
                        if hasattr(store, "increment_playlist_play_count") and matched_track.get("id"):
                            try:
                                store.increment_playlist_play_count(resolved_owner_id, track_id=matched_track["id"])
                            except Exception:
                                pass
                except Exception as exc:
                    logger.debug(f"[PLAY DIRECT] Stream URL playlist lookup error: {exc}")
            if not vid:
                vid = stream_vid
                title = stream_vid
                target_video_url = (
                    normalize_tiktok_url_for_ytdlp(stream_vid)
                    if stream_vid.startswith("tt_")
                    else f"https://www.youtube.com/watch?v={stream_vid}"
                )

        # 1. Cek apakah query cocok dengan lagu di Playlist milik user (nomor lagu, judul, atau link video)
        if not vid and resolved_owner_id and hasattr(store, "find_playlist_track_by_query"):
            try:
                matched_track = store.find_playlist_track_by_query(resolved_owner_id, q)
                if matched_track:
                    vid = matched_track.get("video_id", "")
                    title = matched_track.get("title", "")
                    target_video_url = matched_track.get("youtube_url", "")
                    if not is_radio_id(vid) and hasattr(store, "increment_playlist_play_count") and matched_track.get("id"):
                        try:
                            store.increment_playlist_play_count(resolved_owner_id, track_id=matched_track["id"])
                        except Exception:
                            pass
                    logger.info(f"[PLAY DIRECT] Ditemukan di playlist user {resolved_owner_id}: #{matched_track.get('track_number')} {title} ({vid})")
            except Exception as exc:
                logger.debug(f"[PLAY DIRECT] Playlist lookup error: {exc}")

        # 1b. Fallback untuk query umum playlist ('putar playlist') jika hardware memanggil langsung
        if not vid and resolved_owner_id and is_generic_playlist_query(q):
            try:
                top_tracks = store.get_top_played_playlist(resolved_owner_id, limit=1) if hasattr(store, "get_top_played_playlist") else []
                if not top_tracks and hasattr(store, "get_user_playlist"):
                    top_tracks = store.get_user_playlist(resolved_owner_id)
                if top_tracks:
                    matched_track = top_tracks[0]
                    vid = matched_track.get("video_id", "")
                    title = matched_track.get("title", "")
                    target_video_url = matched_track.get("youtube_url", "")
                    if not is_radio_id(vid) and hasattr(store, "increment_playlist_play_count") and matched_track.get("id"):
                        try:
                            store.increment_playlist_play_count(resolved_owner_id, track_id=matched_track["id"])
                        except Exception:
                            pass
                    logger.info(f"[PLAY DIRECT] Fallback generic playlist user {resolved_owner_id}: #{matched_track.get('track_number')} {title} ({vid})")
            except Exception as exc:
                logger.debug(f"[PLAY DIRECT] Generic playlist fallback error: {exc}")

        # 2. Jika tidak ditemukan di playlist, lakukan ekstraksi / pencarian audio (YouTube atau TikTok)
        if is_radio_id(vid):
            raise HTTPException(status_code=403, detail="Putar stasiun radio lewat perintah suara Xiaozhi.")

        if not vid:
            results = youtube_search(q, max_results=1)
            if not results:
                raise HTTPException(status_code=404, detail="Song not found")
            vid = results[0]["video_id"]
            title = results[0]["title"]
            target_video_url = results[0].get("video_url", "")

        # Tentukan URL video yang valid
        if not target_video_url:
            if vid.startswith("tt_"):
                raw_tt = vid[3:]
                target_video_url = f"https://www.tiktok.com/@video/video/{raw_tt}" if raw_tt.isdigit() else f"https://vt.tiktok.com/{raw_tt}/"
            else:
                target_video_url = f"https://www.youtube.com/watch?v={vid}"

        # Queue command jika owner dikenali
        if resolved_owner_id:
            mac_param = f"&mac={clean_mac}" if clean_mac else ""
            stream_url = f"/api/audio/stream/{vid}?owner_id={resolved_owner_id}{mac_param}"
            device_base_url = base_url.replace("https://", "http://") if clean_mac else base_url
            full_stream = f"{device_base_url}{stream_url}"
            try:
                store.queue_audio_command(
                    resolved_owner_id,
                    title=title,
                    stream_url=full_stream,
                    video_url=target_video_url,
                    video_id=vid
                )
            except Exception:
                pass
        else:
            mac_param = f"&mac={clean_mac}" if clean_mac else ""
            stream_url = f"/api/audio/stream/{vid}?{mac_param.lstrip('&')}" if mac_param else f"/api/audio/stream/{vid}"

        dur = ""
        if matched_track and matched_track.get("duration"):
            dur = format_duration(matched_track.get("duration"))
        elif results and results[0].get("duration"):
            dur = format_duration(results[0].get("duration"))

        if not dur and vid:
            try:
                ydl_opts = {"quiet": True, "no_warnings": True, "extract_flat": True}
                with yt_dlp.YoutubeDL(apply_ytdlp_options(ydl_opts)) as ydl:
                    v_info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
                    if v_info:
                        dur = format_duration(v_info.get("duration") or v_info.get("duration_string"))
            except Exception:
                pass

        if matched_track and not matched_track.get("duration") and dur and hasattr(store, "update_playlist_track"):
            try:
                store.update_playlist_track(resolved_owner_id, matched_track["id"], duration=dur)
            except Exception:
                pass

        final_stream_url = full_stream if (resolved_owner_id and full_stream) else (
            f"{base_url}{stream_url}" if stream_url.startswith("/") else stream_url
        )
        if clean_mac and final_stream_url.startswith("https://"):
            final_stream_url = final_stream_url.replace("https://", "http://", 1)

        if vid and not is_radio_id(vid) and _select_playlist_cache_file(vid, 24000, "40k")[0] is None:
            schedule_pre_resolve(vid, target_url=target_video_url or None)

        return {
            "success": True,
            "video_id": vid,
            "title": title,
            "duration": dur,
            "stream_url": final_stream_url,
            "owner_id": resolved_owner_id,
        }
    except HTTPException:
        raise

    except Exception as exc:
        logger.error(f"[PLAY DIRECT ERROR] {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))



@router.get("/api/device/audio/commands")
async def device_audio_commands(
    request: Request,
    token: str = Query(""),
    mac: str = Query(""),
    chip: str = Query("")
):
    store = get_store()
    detected_chip = (
        chip or
        request.headers.get("X-Device-Chip", "") or
        request.headers.get("Device-Chip", "") or
        request.headers.get("X-Chip", "")
    ).strip().lower()

    if hasattr(store, "expire_audio_commands"):
        try:
            store.expire_audio_commands(minutes=30)
        except Exception:
            pass

    owner_id = None
    if token:
        owner = store.find_user_by_mcp_token(token)
        if owner:
            owner_id = owner["user_id"]
    if not owner_id and mac:
        owner_id = _resolve_owner_for_device(store, mac)

    if not owner_id:
        device_hdr = request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "")
        if device_hdr:
            owner_id = _resolve_owner_for_device(store, device_hdr)

    # If owner_id is still None, check if there's an audio command specifically targeted to this device MAC
    if not owner_id and (mac or request.headers.get("Device-Id", "")):
        dev_mac = mac or request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "")
        if hasattr(store, "find_recent_audio_command_by_mac"):
            try:
                recent = store.find_recent_audio_command_by_mac(dev_mac, minutes=10)
                if recent and recent.get("owner_id"):
                    owner_id = int(recent["owner_id"])
            except Exception:
                pass

    if not owner_id:
        return {"success": True, "commands": []}

    # Record device activity timestamp without mutating hardware ownership
    device_mac = mac or request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "") or request.headers.get("X-MAC-Address", "")
    mac_saved_ok = False
    if owner_id and device_mac and hasattr(store, "record_device_activity"):
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                store.record_device_activity(clean_mac, owner_id)
                mac_saved_ok = True
            except Exception:
                pass

    commands = store.get_pending_audio_commands(owner_id) if hasattr(store, "get_pending_audio_commands") else store.get_audio_commands(owner_id)
    if commands:
        latest = commands[-1]
        for old in commands[:-1]:
            try:
                store.ack_audio_command(owner_id, old["id"])
            except Exception:
                pass
        commands = [latest]

    formatted_commands = []
    base_url = str(request.base_url).rstrip("/")
    for cmd in commands:
        c = dict(cmd)
        surl = c.get("stream_url", "")
        if surl.startswith("/"):
            surl = f"{base_url}{surl}"
        if (device_mac or detected_chip) and surl.startswith("https://"):
            surl = surl.replace("https://", "http://", 1)
        sep = "&" if "?" in surl else "?"
        if "owner_id=" not in surl and owner_id:
            surl = f"{surl}{sep}owner_id={owner_id}"
            sep = "&"
        if "mac=" not in surl and device_mac:
            surl = f"{surl}{sep}mac={device_mac}"
            sep = "&"
        if "chip=" not in surl and detected_chip:
            surl = f"{surl}{sep}chip={detected_chip}"
            sep = "&"
        c["stream_url"] = surl
        formatted_commands.append(c)

    return {
        "success": True,
        "commands": formatted_commands,
        "chip": detected_chip or "unknown",
        "mac_status": "Tersimpan OK" if mac_saved_ok else None
    }


@router.post("/api/device/audio/ack")
async def device_audio_ack(request: Request):
    store = get_store()
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    if not body:
        form = await request.form()
        body = dict(form)

    token = str(body.get("token", "")).strip()
    command_id = str(body.get("command_id", "")).strip()
    mac = str(body.get("mac", "")).strip()

    owner_id = None
    if token:
        owner = store.find_user_by_mcp_token(token)
        if owner:
            owner_id = owner["user_id"]
    if not owner_id and mac:
        owner_id = _resolve_owner_for_device(store, mac)
    if not owner_id:
        device_hdr = request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "")
        if device_hdr:
            owner_id = _resolve_owner_for_device(store, device_hdr)

    device_mac = mac or request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "")
    mac_saved_ok = False
    if owner_id and device_mac and hasattr(store, "register_device"):
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                if _can_bind_device_to_user(owner_id):
                    detected_chip = (
                        request.headers.get("X-Device-Chip", "") or
                        request.headers.get("Device-Chip", "") or
                        request.headers.get("X-Chip", "") or
                        request.headers.get("X-Chip-Type", "")
                    ).strip().lower()
                    dev_name, dev_type = _format_chip_name_and_type(detected_chip, clean_mac)
                    store.register_device(
                        owner_id,
                        device_id=clean_mac,
                        name=dev_name,
                        device_type=dev_type,
                        notes="Tertaut saat ACK audio command (MCP Terhubung)"
                    )
                    mac_saved_ok = True
                    logger.info(f"[ACK] Device MAC {clean_mac} ({dev_type}) berhasil diikat ke owner {owner_id} [MCP AKTIF]")
                else:
                    if hasattr(store, "record_device_activity"):
                        store.record_device_activity(clean_mac, owner_id)
            except Exception as exc:
                logger.error(f"[ACK ERROR] Gagal memproses MAC {clean_mac}: {exc}")

    if owner_id and command_id:
        store.ack_audio_command(owner_id, command_id)
        return {"success": True, "message": "Command acknowledged", "mac_status": "Tersimpan OK" if mac_saved_ok else None}
    return {"success": True, "mac_status": "Tersimpan OK" if mac_saved_ok else None}


@router.post("/api/device/audio/status")
async def device_audio_status(request: Request):
    """
    Handle real-time playback state events reported from ESP32 board:
    - 'playing': audio streaming/decoding active
    - 'finished': audio reached natural EOF
    - 'stopped' / 'aborted': playback interrupted by user or stop command
    - 'error': connection interrupted
    """
    store = get_store()
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    if not body:
        try:
            form = await request.form()
            body = dict(form)
        except Exception:
            pass

    status = str(body.get("status", "")).strip().lower()
    mac = str(body.get("mac", "") or body.get("device_id", "")).strip()
    video_id = str(body.get("video_id", "")).strip()
    token = str(body.get("token", "")).strip()

    device_mac = mac or request.headers.get("Device-Id", "") or request.headers.get("X-Device-Mac", "") or request.headers.get("X-MAC-Address", "") or request.headers.get("device_id", "")
    device_mac = device_mac.strip()

    if not status:
        return {"success": False, "error": "status parameter is required"}

    owner_id = None
    if token:
        owner = store.find_user_by_mcp_token(token)
        if owner and owner.get("user_id"):
            owner_id = owner["user_id"]

    # 1. Check audio_queue for this video_id in the last 30 minutes
    if not owner_id and video_id and hasattr(store, "find_recent_audio_command_by_video_id"):
        try:
            recent = store.find_recent_audio_command_by_video_id(video_id, minutes=30)
            if recent and recent.get("owner_id"):
                owner_id = int(recent["owner_id"])
        except Exception:
            pass

    # 2. Fallback: find active session by video_id or device_mac in playback_tracker
    if not owner_id:
        for s in playback_tracker.get_active_sessions():
            if video_id and s.get("video_id") == video_id:
                owner_id = s.get("user_id")
                break
            if device_mac and s.get("device_mac", "").upper() == device_mac.upper():
                owner_id = s.get("user_id")
                break

    # 3. Fallback: resolve from registered_devices
    if not owner_id and device_mac:
        owner_id = _resolve_owner_for_device(store, device_mac)

    # CRITICAL: Auto-register / rebind device MAC to this user in registered_devices only if MCP is connected
    mac_saved_ok = False
    clean_mac = ""
    if device_mac:
        clean_mac = device_mac[6:] if device_mac.lower().startswith("esp32-") else device_mac
        clean_mac = clean_mac.strip().upper()
        if owner_id and len(clean_mac) >= 11 and hasattr(store, "register_device"):
            try:
                if _can_bind_device_to_user(owner_id):
                    detected_chip = (
                        request.headers.get("X-Device-Chip", "") or
                        request.headers.get("Device-Chip", "") or
                        request.headers.get("X-Chip", "") or
                        request.headers.get("X-Chip-Type", "")
                    ).strip().lower()
                    dev_name, dev_type = _format_chip_name_and_type(detected_chip, clean_mac)
                    store.register_device(
                        owner_id,
                        device_id=clean_mac,
                        name=dev_name,
                        device_type=dev_type,
                        notes="Tertaut saat update status perangkat (MCP Terhubung)"
                    )
                    mac_saved_ok = True
                    logger.info(f"[STATUS MAC] Device MAC {clean_mac} ({dev_type}) diikat ke user {owner_id} [MCP AKTIF]")

                    # Auto-lock board MAC ke slot MCP pengguna (Slot 1..3)
                    if hasattr(store, "list_user_xiaozhi_tokens") and hasattr(store, "bind_board_to_slot"):
                        try:
                            user_tokens = store.list_user_xiaozhi_tokens(owner_id)
                            target_slot = None
                            for t in user_tokens:
                                if t.get("board_mac") == clean_mac:
                                    target_slot = t["slot_number"]
                                    break
                            if not target_slot:
                                for t in user_tokens:
                                    if not t.get("board_mac"):
                                        target_slot = t["slot_number"]
                                        break
                            if target_slot:
                                store.bind_board_to_slot(owner_id, slot=target_slot, device_mac=clean_mac, request_id="device_status")
                        except Exception as b_exc:
                            logger.warning(f"Gagal auto-lock slot MAC status: {b_exc}")
                else:
                    if hasattr(store, "record_device_activity"):
                        store.record_device_activity(clean_mac, owner_id)
                    logger.warning(f"[STATUS MAC] Board MAC {clean_mac} TIDAK diikat ke user {owner_id} karena MCP tidak terhubung")
            except Exception as exc:
                logger.error(f"[STATUS MAC ERROR] Failed to save MAC {clean_mac}: {exc}")

    if owner_id:
        playback_tracker.handle_device_status(owner_id, status, video_id=video_id, device_mac=clean_mac)
        from xiaozhi.routers.admin import broadcast_admin_users_update
        try:
            await broadcast_admin_users_update()
        except Exception:
            pass
        return {"success": True, "owner_id": owner_id, "status": status, "device_mac": clean_mac, "mac_saved": mac_saved_ok}

    return {"success": True, "status": status, "device_mac": clean_mac, "warning": "Unmapped device"}


@router.websocket("/ws/audio/stream/{video_id}")
async def ws_audio_stream_endpoint(
    websocket: WebSocket,
    video_id: str,
    sample_rate: int = 24000,
    title: str = "",
    owner_id: Optional[int] = Query(None),
    mac: Optional[str] = Query(None),
    token: Optional[str] = Query(None)
):
    """WebSocket Opus 24kHz stream for ESP32 hardware decoder."""
    await websocket.accept()
    store = get_store()
    user, extracted_title, device_mac = _resolve_stream_user_and_info(store, video_id, websocket, owner_id=owner_id, mac=mac, token=token)
    user_id = user["id"] if user else None
    username = user["username"] if user else ""
    if not title and extracted_title:
        title = extracted_title
    try:
        await stream_video_to_websocket(
            websocket,
            video_id,
            title=title,
            sample_rate=sample_rate,
            user_id=user_id,
            username=username,
            device_mac=device_mac
        )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.error("WebSocket stream error: %s", exc)


@router.websocket("/ws/device/audio/{device_id}")
async def ws_device_audio_channel(websocket: WebSocket, device_id: str):
    """Persistent audio streaming channel for ESP32 device."""
    await websocket.accept()
    store = get_store()
    owner_id = _resolve_owner_for_device(store, device_id)
    if owner_id and device_id and hasattr(store, "register_device"):
        clean_mac = device_id[6:] if device_id.lower().startswith("esp32-") else device_id
        clean_mac = clean_mac.strip().upper()
        if len(clean_mac) >= 11:
            try:
                if _can_bind_device_to_user(owner_id):
                    detected_chip = (
                        websocket.query_params.get("chip", "") or
                        websocket.headers.get("X-Device-Chip", "") or
                        websocket.headers.get("Device-Chip", "") or
                        websocket.headers.get("X-Chip", "") or
                        websocket.headers.get("X-Chip-Type", "")
                    ).strip().lower()
                    dev_name, dev_type = _format_chip_name_and_type(detected_chip, clean_mac)
                    store.register_device(
                        owner_id,
                        device_id=clean_mac,
                        name=dev_name,
                        device_type=dev_type,
                        notes="Tertaut saat WebSocket audio channel aktif (MCP Terhubung)"
                    )
                elif hasattr(store, "record_device_activity"):
                    store.record_device_activity(clean_mac, owner_id)
            except Exception:
                pass
    user = _fetch_user(store, owner_id)
    username = user["username"] if user else f"user-{owner_id}"
    logger.info("Device connected to persistent audio channel: %s (owner=%s)", device_id, owner_id)
    
    try:
        while True:
            # Poll for pending audio commands for this device
            if owner_id:
                commands = store.get_pending_audio_commands(owner_id) if hasattr(store, "get_pending_audio_commands") else store.get_audio_commands(owner_id)
                if commands:
                    cmd = commands[0]
                    cmd_id = str(cmd.get("id", ""))
                    video_id = cmd.get("video_id", "")
                    title = cmd.get("title", "")
                    if video_id:
                        store.ack_audio_command(owner_id, cmd_id)
                        await stream_video_to_websocket(
                            websocket,
                            video_id,
                            title=title,
                            sample_rate=24000,
                            user_id=owner_id,
                            username=username,
                            device_mac=device_id
                        )
            
            # Non-blocking check or wait
            try:
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=2.0)
                if "ping" in msg.lower():
                    await websocket.send_text("pong")
            except asyncio.TimeoutError:
                pass
    except WebSocketDisconnect:
        logger.info("Device disconnected from audio channel: %s", device_id)
    except Exception as exc:
        logger.error("Device audio channel error: %s", exc)
