"""
Server-Side Audio Injection Streamer for ESP32-C3.
Extracts YouTube audio, transcodes to Opus Mono 24kHz (60ms frames),
demuxes Ogg container on the server, and streams raw Opus frames via WebSocket.
"""

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
import logging
import shutil
import threading
import time
from collections import OrderedDict
from typing import AsyncGenerator, Optional

from xiaozhi.services.ytdlp_config import apply_ytdlp_options

logger = logging.getLogger("xiaozhi.youtube_streamer")

_EXTRACT_CACHE_TTL_SEC = 7200  # 2 hours (YouTube googlevideo URLs remain valid ~5-6h)
_EXTRACT_CACHE_MAX_ITEMS = 256
_EXTRACT_CACHE: OrderedDict[tuple[str, str], tuple[float, str, str]] = OrderedDict()
_EXTRACT_CACHE_LOCK = threading.Lock()
_INFLIGHT_RESOLVES: dict[tuple[str, str], Future] = {}
_ACTIVE_PRERESOLVES = 0
_MAX_CONCURRENT_PRERESOLVE = 1
_RESOLVE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ytdlp-resolve")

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


PRECACHE_YTDLP_FORMAT = "bestaudio[abr<=160][acodec!=none]/bestaudio[acodec!=none]/bestaudio/best"


def get_ffmpeg_binary() -> Optional[str]:
    return _FFMPEG_PATH or shutil.which("ffmpeg")


def pick_audio_stream_url_from_info(info: dict) -> Optional[str]:
    """Extract the best audio-only stream URL from a yt-dlp info dictionary."""
    if not isinstance(info, dict):
        return None
    stream_url = info.get("url")
    if stream_url:
        return stream_url
    formats = info.get("formats") or []
    audio_formats = [f for f in formats if f.get("acodec") != "none" and f.get("url")]
    if audio_formats:
        return audio_formats[-1]["url"]
    if formats:
        return formats[-1].get("url")
    return None


def _normalize_extract_cache_key(video_id: str, target_url: Optional[str] = None) -> tuple[str, str]:
    vid = str(video_id or "").strip()
    url = str(target_url or "").strip()
    if vid and url in (
        f"https://www.youtube.com/watch?v={vid}",
        f"http://www.youtube.com/watch?v={vid}",
        f"https://youtube.com/watch?v={vid}",
        f"https://youtu.be/{vid}",
    ):
        url = ""
    return (vid, url)


def _extract_audio_url_sync(
    video_id: str,
    target_url: Optional[str],
    cache_key: tuple[str, str],
) -> tuple[Optional[str], str]:
    from xiaozhi.core.utils import normalize_tiktok_url_for_ytdlp

    ydl_opts = apply_ytdlp_options({
        "quiet": True,
        "no_warnings": True,
        "format": PRECACHE_YTDLP_FORMAT,
        "extractaudio": True,
        "socket_timeout": 15,
    })
    if target_url:
        if "tiktok.com" in target_url or "douyin.com" in target_url or video_id.startswith("tt_"):
            query = normalize_tiktok_url_for_ytdlp(target_url)
        else:
            query = target_url
    elif video_id.startswith("tt_"):
        query = normalize_tiktok_url_for_ytdlp(video_id)
    else:
        query = f"https://www.youtube.com/watch?v={video_id}"

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(query, download=False)
        stream_url = pick_audio_stream_url_from_info(info)
        title = info.get("title", "") if isinstance(info, dict) else ""

    if stream_url and cache_key[0]:
        with _EXTRACT_CACHE_LOCK:
            _EXTRACT_CACHE[cache_key] = (time.monotonic() + _EXTRACT_CACHE_TTL_SEC, stream_url, title)
            _EXTRACT_CACHE.move_to_end(cache_key)
            while len(_EXTRACT_CACHE) > _EXTRACT_CACHE_MAX_ITEMS:
                _EXTRACT_CACHE.popitem(last=False)

    return stream_url, title


def schedule_pre_resolve(video_id: str, target_url: Optional[str] = None) -> bool:
    """Warm up yt-dlp audio URL extraction in the background (single-flight, capped to 1 concurrent)."""
    global _ACTIVE_PRERESOLVES
    if not yt_dlp:
        return False

    cache_key = _normalize_extract_cache_key(video_id, target_url)
    vid = cache_key[0]
    if not vid or vid.startswith("radio_"):
        return False

    now = time.monotonic()
    with _EXTRACT_CACHE_LOCK:
        cached = _EXTRACT_CACHE.get(cache_key)
        if cached is not None:
            if cached[0] > now:
                _EXTRACT_CACHE.move_to_end(cache_key)
                return False
            _EXTRACT_CACHE.pop(cache_key, None)

        if cache_key in _INFLIGHT_RESOLVES:
            return False

        if _ACTIVE_PRERESOLVES >= _MAX_CONCURRENT_PRERESOLVE:
            return False

        _ACTIVE_PRERESOLVES += 1
        fut = _RESOLVE_EXECUTOR.submit(_extract_audio_url_sync, vid, target_url, cache_key)
        _INFLIGHT_RESOLVES[cache_key] = fut

    def _on_done(done_fut: Future) -> None:
        global _ACTIVE_PRERESOLVES
        with _EXTRACT_CACHE_LOCK:
            if _INFLIGHT_RESOLVES.get(cache_key) is done_fut:
                _INFLIGHT_RESOLVES.pop(cache_key, None)
            _ACTIVE_PRERESOLVES = max(0, _ACTIVE_PRERESOLVES - 1)
        try:
            done_fut.result()
        except Exception as exc:
            logger.debug("[PRE-RESOLVE] Background extract failed for %s: %s", vid, exc)

    fut.add_done_callback(_on_done)
    return True


async def extract_audio_url(
    video_id: str,
    target_url: Optional[str] = None,
    *,
    force_refresh: bool = False,
) -> tuple[Optional[str], str]:
    if not yt_dlp:
        raise RuntimeError("yt_dlp tidak tersedia di server.")

    cache_key = _normalize_extract_cache_key(video_id, target_url)
    vid = cache_key[0]

    with _EXTRACT_CACHE_LOCK:
        if not force_refresh and vid:
            now = time.monotonic()
            cached = _EXTRACT_CACHE.get(cache_key)
            if cached is not None:
                expires_at, cached_url, cached_title = cached
                if expires_at > now:
                    _EXTRACT_CACHE.move_to_end(cache_key)
                    return cached_url, cached_title
                _EXTRACT_CACHE.pop(cache_key, None)

            existing = _INFLIGHT_RESOLVES.get(cache_key)
            if existing is not None:
                fut = existing
                created_new = False
            else:
                fut = _RESOLVE_EXECUTOR.submit(_extract_audio_url_sync, vid, target_url, cache_key)
                _INFLIGHT_RESOLVES[cache_key] = fut
                created_new = True
        else:
            fut = _RESOLVE_EXECUTOR.submit(_extract_audio_url_sync, vid, target_url, cache_key)
            if vid:
                _INFLIGHT_RESOLVES[cache_key] = fut
            created_new = True

    if created_new and vid:
        def _cleanup(done_fut: Future) -> None:
            with _EXTRACT_CACHE_LOCK:
                if _INFLIGHT_RESOLVES.get(cache_key) is done_fut:
                    _INFLIGHT_RESOLVES.pop(cache_key, None)

        fut.add_done_callback(_cleanup)

    return await asyncio.wrap_future(fut)


async def demux_ogg_opus(proc_stdout) -> AsyncGenerator[bytes, None]:
    """
    Demux raw Opus packets from an FFmpeg Ogg bitstream.
    Discards Ogg header pages (OpusHead, OpusTags) and yields pure raw Opus frames.
    """
    buffer = bytearray()
    header_count = 0
    curr_packet = bytearray()

    while True:
        chunk = await proc_stdout.read(4096)
        if not chunk:
            break
        buffer.extend(chunk)

        while len(buffer) >= 27:
            pos = buffer.find(b"OggS")
            if pos < 0:
                buffer.clear()
                break
            if pos > 0:
                del buffer[:pos]
                if len(buffer) < 27:
                    break

            num_segs = buffer[26]
            hdr_size = 27 + num_segs
            if len(buffer) < hdr_size:
                break

            seg_table = buffer[27:hdr_size]
            body_size = sum(seg_table)
            page_total_size = hdr_size + body_size
            if len(buffer) < page_total_size:
                break

            page_body = buffer[hdr_size:page_total_size]
            del buffer[:page_total_size]

            offset = 0
            for seg_len in seg_table:
                curr_packet.extend(page_body[offset:offset + seg_len])
                offset += seg_len
                if seg_len < 255:
                    if header_count < 2:
                        header_count += 1
                    else:
                        yield bytes(curr_packet)
                    curr_packet.clear()


async def stream_video_to_websocket(
    websocket,
    video_id: str,
    title: str = "",
    sample_rate: int = 24000,
    user_id: Optional[int] = None,
    username: str = "",
    device_mac: str = "",
    bitrate: str = "auto",
    rssi: Optional[int] = None,
    chip: str = "",
    target_url: Optional[str] = None,
):
    """
    Streams a YouTube or TikTok audio as paced Opus frames over a WebSocket connection.
    Formatted to XiaoZhi BinaryProtocol3 / standard audio frames with adaptive bitrate.
    """
    from xiaozhi.services.playback_tracker import playback_tracker
    from xiaozhi.routers.youtube import resolve_adaptive_bitrate

    selected_br = resolve_adaptive_bitrate(bitrate, rssi, chip=chip)

    ffmpeg_bin = get_ffmpeg_binary()
    if not ffmpeg_bin:
        await websocket.send_json({"type": "error", "message": "FFmpeg tidak terpasang di server."})
        return

    try:
        source_url, extracted_title = await extract_audio_url(video_id, target_url=target_url)
        if not title:
            title = extracted_title
    except Exception as exc:
        logger.error("Gagal ekstrak direct audio URL: %s", exc)
        await websocket.send_json({"type": "error", "message": f"Gagal ekstrak audio: {exc}"})
        return


    session = None
    if user_id:
        session = playback_tracker.start_session(
            user_id=user_id,
            username=username or f"user-{user_id}",
            video_id=video_id,
            title=title,
            stream_type="WebSocket",
            device_mac=device_mac,
            bitrate=selected_br
        )

    cmd = [
        ffmpeg_bin,
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-re",
        "-i", source_url,
        "-vn",
        "-ac", "1",
        "-ar", str(sample_rate),
        "-c:a", "libopus",
        "-b:a", selected_br,
        "-vbr", "on",
        "-compression_level", "5",
        "-application", "audio",
        "-flush_packets", "1",
        "-frame_duration", "60",
        "-f", "ogg",
        "pipe:1"
    ]

    logger.info("Mulai FFmpeg Opus stream untuk %s (%s) @ %d Hz", video_id, title, sample_rate)
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL
    )

    abort_event = asyncio.Event()

    async def _listen_client():
        try:
            while not abort_event.is_set():
                data = await websocket.receive_text()
                if "abort" in data.lower() or "stop" in data.lower():
                    logger.info("Client meminta abort playback")
                    abort_event.set()
                    break
        except Exception:
            abort_event.set()

    listen_task = asyncio.create_task(_listen_client())

    try:
        # 1. Kirim state start
        await websocket.send_json({"type": "tts", "state": "start"})
        if title:
            await websocket.send_json({"type": "tts", "state": "sentence_start", "text": f"🎵 {title}"})

        # 2. Pacing loop (60ms frame = 0.06s)
        frame_idx = 0
        target_time = time.monotonic()

        async for packet in demux_ogg_opus(proc.stdout):
            if abort_event.is_set() or (session and session.abort_event.is_set()):
                logger.info("Stream dihentikan oleh user abort atau admin.")
                break

            # Pack ke XiaoZhi BinaryProtocol3:
            payload_len = len(packet)
            binary_frame = bytearray(4 + payload_len)
            binary_frame[0] = 0x00
            binary_frame[1] = 0x00
            binary_frame[2] = (payload_len >> 8) & 0xFF
            binary_frame[3] = payload_len & 0xFF
            binary_frame[4:] = packet

            await websocket.send_bytes(bytes(binary_frame))
            if session:
                session.record_chunk(len(binary_frame))
            frame_idx += 1

            # Pacing: Pre-buffer 8 frames (480ms), lalu kirim tepat setiap 60ms
            if frame_idx > 8:
                target_time += 0.060
                sleep_duration = target_time - time.monotonic()
                if sleep_duration > 0:
                    await asyncio.sleep(sleep_duration)
                elif sleep_duration < -0.300:
                    # Reset clock jika terjadi lag besar
                    target_time = time.monotonic()

        # 3. Kirim state stop saat selesai
        if not abort_event.is_set() and not (session and session.abort_event.is_set()):
            await websocket.send_json({"type": "tts", "state": "stop"})

    except (asyncio.CancelledError, GeneratorExit):
        pass
    except Exception as exc:
        logger.error("Error saat streaming audio: %s", exc)
    finally:
        listen_task.cancel()
        if session:
            playback_tracker.end_session(session.session_id)
        if proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        logger.info("FFmpeg stream selesai untuk %s (%d frame)", video_id, frame_idx)
