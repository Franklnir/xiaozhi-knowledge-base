import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from xiaozhi.core.utils import (
    format_duration,
    normalize_audio_quality,
    normalize_tiktok_url_for_ytdlp,
)
from xiaozhi.services.radio_service import is_radio_id
from xiaozhi.services.youtube_streamer import PRECACHE_YTDLP_FORMAT, pick_audio_stream_url_from_info

logger = logging.getLogger("xiaozhi.audio_cache_worker")

AUDIO_CACHE_DIR = Path(
    os.getenv(
        "AUDIO_CACHE_DIR",
        str(Path(__file__).resolve().parent.parent.parent / "data" / "audio_cache"),
    )
)
try:
    AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

_queue: asyncio.Queue = asyncio.Queue()
_queue_set: Set[str] = set()
_queued_requests: Dict[str, str] = {}
_active_downloads: Set[str] = set()
_active_qualities: Dict[str, str] = {}
_cancelled_downloads: Set[str] = set()
_progress_state: Dict[str, Dict[str, Any]] = {}
_active_processes: Dict[str, Any] = {}
_extracted_url_cache: Dict[str, tuple[str, float]] = {}
_EXTRACTED_URL_TTL_SEC = 120.0
_worker_task: Optional[asyncio.Task] = None


def _store_extracted_url(keys: List[str], stream_url: Optional[str]) -> None:
    if not stream_url:
        return
    now = time.monotonic()
    if len(_extracted_url_cache) > 128:
        expired = [k for k, (_, ts) in _extracted_url_cache.items() if now - ts > _EXTRACTED_URL_TTL_SEC]
        for k in expired:
            _extracted_url_cache.pop(k, None)
    for k in keys:
        if k:
            _extracted_url_cache[k] = (stream_url, now)


def _pop_cached_source_url(video_id: str, youtube_url: str) -> Optional[str]:
    now = time.monotonic()
    for key in (youtube_url.strip(), video_id.strip()):
        if not key:
            continue
        entry = _extracted_url_cache.pop(key, None)
        if entry and (now - entry[1]) <= _EXTRACTED_URL_TTL_SEC:
            return entry[0]
    return None
_cache_semaphore = asyncio.Semaphore(1)


def check_media_duration_limit(
    media_url: str,
    max_seconds: int = 4200,
    platform: str = "youtube",
) -> Dict[str, Any]:
    """
    Validates that a YouTube or TikTok audio does not exceed max_seconds (default 1 hour 10 minutes / 4200s).
    Also checks if the media is a live stream.
    Returns:
        {
            "valid": bool,
            "duration_sec": Optional[int],
            "formatted_duration": str,
            "title": Optional[str],
            "artist": Optional[str],
            "error": Optional[str],
        }
    """
    try:
        import yt_dlp
    except ImportError:
        logger.warning("yt_dlp not installed, duration check skipped.")
        return {
            "valid": True,
            "duration_sec": None,
            "formatted_duration": "",
            "title": None,
            "artist": None,
            "error": None,
        }

    target_url = media_url.strip()
    if platform == "tiktok" or "tiktok.com" in target_url:
        target_url = normalize_tiktok_url_for_ytdlp(target_url)

    from xiaozhi.services.ytdlp_config import apply_ytdlp_options

    ydl_opts = apply_ytdlp_options({
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "format": PRECACHE_YTDLP_FORMAT,
        "socket_timeout": 8,
    })

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target_url, download=False)
            if not info:
                return {
                    "valid": True,
                    "duration_sec": None,
                    "formatted_duration": "",
                    "title": None,
                    "artist": None,
                    "error": None,
                }

            # Check if live stream
            if info.get("is_live") or info.get("live_status") == "is_live":
                return {
                    "valid": False,
                    "duration_sec": None,
                    "formatted_duration": "Live Stream",
                    "title": info.get("title"),
                    "artist": info.get("uploader") or info.get("creator"),
                    "error": "Video siaran langsung (live stream) tidak dapat disimpan ke playlist.",
                }

            raw_duration = info.get("duration") or info.get("duration_string")
            duration_sec = None
            if isinstance(raw_duration, (int, float)):
                duration_sec = int(raw_duration)
            elif isinstance(raw_duration, str):
                parts = raw_duration.strip().split(":")
                try:
                    if len(parts) == 2:
                        duration_sec = int(parts[0]) * 60 + int(parts[1])
                    elif len(parts) == 3:
                        duration_sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
                    else:
                        duration_sec = int(float(raw_duration))
                except Exception:
                    duration_sec = None

            fmt_dur = format_duration(duration_sec or raw_duration)
            title = info.get("title")
            artist = info.get("uploader") or info.get("creator") or info.get("channel") or ""

            if duration_sec is not None and duration_sec > max_seconds:
                h = duration_sec // 3600
                m = (duration_sec % 3600) // 60
                s = duration_sec % 60
                if h > 0:
                    dur_text = f"{h} jam {m} menit" if m > 0 else f"{h} jam"
                else:
                    dur_text = f"{m} menit {s} detik" if m > 0 else f"{s} detik"

                max_h = max_seconds // 3600
                max_rem_m = (max_seconds % 3600) // 60
                max_text = (
                    f"{max_h} jam {max_rem_m} menit"
                    if (max_h > 0 and max_rem_m > 0)
                    else (f"{max_h} jam" if max_h > 0 else f"{max_seconds // 60} menit")
                )
                return {
                    "valid": False,
                    "duration_sec": duration_sec,
                    "formatted_duration": fmt_dur,
                    "title": title,
                    "artist": artist,
                    "error": f"Durasi audio ({dur_text}) melebihi batas maksimal {max_text}. Video di atas {max_text} tidak dapat disimpan ke playlist.",
                }

            stream_url = pick_audio_stream_url_from_info(info)
            vid_key = str(info.get("id") or "").strip()
            _store_extracted_url([media_url.strip(), target_url, vid_key], stream_url)

            return {
                "valid": True,
                "duration_sec": duration_sec,
                "formatted_duration": fmt_dur,
                "title": title,
                "artist": artist,
                "error": None,
            }

    except Exception as exc:
        logger.warning("Duration check error for %s: %s", media_url, exc)
        return {
            "valid": True,
            "duration_sec": None,
            "formatted_duration": "",
            "title": None,
            "artist": None,
            "error": None,
        }


def _list_valid_cache_files(safe_vid: str) -> List[Path]:
    """Return finalized cached .opus files (>10KB) for safe_vid."""
    if not AUDIO_CACHE_DIR.exists():
        return []
    matches = list(AUDIO_CACHE_DIR.glob(f"{safe_vid}_*.opus"))
    return [f for f in matches if f.is_file() and f.stat().st_size > 10240 and ".tmp." not in f.name]


def _extract_cache_bitrates(files: List[Path]) -> List[str]:
    qualities: List[str] = []
    for f in files:
        m = re.search(r"_(\d+)_(\d+k)\.opus$", f.name)
        if m:
            qualities.append(m.group(2).lower())
    return qualities


def get_track_cache_status(video_id: str, preferred_quality: Optional[str] = None) -> Dict[str, Any]:
    """
    Returns the real-time cache state of an audio track:
    - 'ready': Target audio file exists on VPS local disk (>10KB) -> 100% ready to play
    - 'downloading': Currently in the download queue or actively transcoding (with percent 0-99%)
    - 'uncached': Target quality not yet in disk cache
    """
    if is_radio_id(video_id):
        return {"status": "live", "is_cached": False, "size_bytes": 0, "filename": "", "percent": 0}
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    if not safe_vid:
        return {"status": "uncached", "is_cached": False, "size_bytes": 0, "filename": "", "percent": 0}

    valid = _list_valid_cache_files(safe_vid)
    target_quality = normalize_audio_quality(preferred_quality) if preferred_quality else None
    cached_qualities = _extract_cache_bitrates(valid)

    # 1. Check whether target quality (or any valid cache when unspecified) exists on disk (>10KB)
    if target_quality:
        target_file = AUDIO_CACHE_DIR / f"{safe_vid}_24000_{target_quality}.opus"
        legacy_ok = target_quality == "24k" and valid
        chosen = target_file if (target_file.is_file() and target_file.stat().st_size > 10240) else (valid[0] if legacy_ok else None)
        if chosen is not None:
            return {
                "status": "ready",
                "is_cached": True,
                "audio_quality": target_quality,
                "cached_qualities": cached_qualities,
                "size_bytes": sum(f.stat().st_size for f in valid),
                "filename": chosen.name,
                "profiles": [f.name for f in valid],
                "percent": 100,
            }
    elif valid:
        return {
            "status": "ready",
            "is_cached": True,
            "cached_qualities": cached_qualities,
            "size_bytes": sum(f.stat().st_size for f in valid),
            "filename": valid[0].name,
            "profiles": [f.name for f in valid],
            "percent": 100,
        }

    # 2. Check active downloads or in-memory progress
    prog = _progress_state.get(safe_vid)
    if safe_vid in _active_downloads or (prog and prog.get("status") == "downloading"):
        pct = prog.get("percent", 5) if prog else 5
        return {
            "status": "downloading",
            "is_cached": False,
            "audio_quality": target_quality or (prog.get("audio_quality") if prog else "24k"),
            "cached_qualities": cached_qualities,
            "size_bytes": 0,
            "filename": "",
            "percent": pct,
            "current_sec": prog.get("current_sec", 0.0) if prog else 0.0,
            "total_sec": prog.get("total_sec") if prog else None,
        }

    # 3. Check if queued
    if safe_vid in _queue_set:
        pct = prog.get("percent", 0) if prog else 0
        return {
            "status": "downloading",
            "is_cached": False,
            "audio_quality": target_quality or (prog.get("audio_quality") if prog else "24k"),
            "cached_qualities": cached_qualities,
            "size_bytes": 0,
            "filename": "",
            "percent": pct,
            "total_sec": prog.get("total_sec") if prog else None,
        }

    return {
        "status": "uncached",
        "is_cached": False,
        "audio_quality": target_quality or "24k",
        "cached_qualities": cached_qualities,
        "size_bytes": 0,
        "filename": "",
        "percent": 0,
    }


def delete_track_cache(video_id: str) -> int:
    """
    Deletes all cached audio files (*.opus and *.tmp.*) for the specified video_id from AUDIO_CACHE_DIR.
    Terminates active transcoding processes for this track and clears queue and progress state.
    Returns the number of deleted files.
    """
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    if not safe_vid:
        return 0

    # 1. Terminate running ffmpeg process if active
    proc = _active_processes.pop(safe_vid, None)
    if proc:
        try:
            proc.kill()
            logger.info("Terminated active transcoding process for deleted track: %s", safe_vid)
        except Exception:
            pass

    # 2. Clean in-memory tracking
    _queue_set.discard(safe_vid)
    _queued_requests.pop(safe_vid, None)
    _active_downloads.discard(safe_vid)
    _active_qualities.pop(safe_vid, None)
    _cancelled_downloads.discard(safe_vid)
    _progress_state.pop(safe_vid, None)

    # 3. Delete matching files on disk
    deleted_count = 0
    if AUDIO_CACHE_DIR.exists():
        for pattern in (f"{safe_vid}_*.opus*", f"{safe_vid}.*"):
            for f in AUDIO_CACHE_DIR.glob(pattern):
                try:
                    if f.is_file():
                        f.unlink(missing_ok=True)
                        deleted_count += 1
                        logger.info("Deleted audio cache file: %s", f.name)
                except Exception as exc:
                    logger.warning("Failed deleting cache file %s: %s", f.name, exc)

    return deleted_count


def get_all_queue_status() -> Dict[str, Any]:
    """Summary of active and queued background cache tasks."""
    return {
        "active": list(_active_downloads),
        "queued": list(_queue_set),
        "total_queued": len(_queue_set) + len(_active_downloads),
    }


def _ensure_worker_running():
    global _worker_task
    if _worker_task is None or _worker_task.done():
        try:
            loop = asyncio.get_running_loop()
            _worker_task = loop.create_task(_worker_loop(), name="audio_precache_worker")
        except RuntimeError:
            pass


async def _worker_loop():
    logger.info("Audio cache worker loop started.")
    while True:
        try:
            item = await _queue.get()
        except asyncio.CancelledError:
            break

        vid = item["video_id"]
        if vid not in _queue_set and vid not in _queued_requests:
            _queue.task_done()
            continue

        youtube_url = item["youtube_url"]
        sample_rate = item.get("sample_rate", 24000)
        bitrate = _queued_requests.pop(vid, item.get("bitrate", "24k"))
        duration_sec = item.get("duration_sec")

        _queue_set.discard(vid)
        _active_downloads.add(vid)
        _active_qualities[vid] = bitrate

        try:
            async with _cache_semaphore:
                await _execute_download_and_cache(
                    vid,
                    youtube_url,
                    sample_rate=sample_rate,
                    bitrate=bitrate,
                    duration_sec=duration_sec,
                )
        except Exception as exc:
            logger.exception("Precache task error for %s: %s", vid, exc)
        finally:
            _active_downloads.discard(vid)
            _active_qualities.pop(vid, None)
            _queue.task_done()


_FFMPEG_STALL_TIMEOUT_SEC = 45.0
_FFMPEG_MAX_RUNTIME_DEFAULT_SEC = 480.0
_FFMPEG_MAX_RUNTIME_MIN_SEC = 300.0
_FFMPEG_MAX_RUNTIME_MAX_SEC = 900.0
_FFMPEG_RW_TIMEOUT_US = "15000000"  # 15s network read/write timeout


def _compute_precache_max_runtime(duration_sec: Optional[int]) -> float:
    if duration_sec and duration_sec > 0:
        return min(
            _FFMPEG_MAX_RUNTIME_MAX_SEC,
            max(_FFMPEG_MAX_RUNTIME_MIN_SEC, float(duration_sec) * 1.5),
        )
    return _FFMPEG_MAX_RUNTIME_DEFAULT_SEC


async def _terminate_ffmpeg_process(proc: Any) -> None:
    """Safely stop an ffmpeg subprocess without leaving zombies."""
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    except Exception:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
        return
    except Exception:
        pass
    try:
        proc.kill()
    except ProcessLookupError:
        return
    except Exception:
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except Exception:
        pass


async def _read_ffmpeg_progress_with_watchdog(
    proc: Any,
    *,
    stall_timeout_sec: float,
    max_runtime_sec: float,
    on_kv,
) -> Optional[str]:
    """Read ffmpeg -progress output with stall and wall-clock timeouts. Returns error string on timeout."""
    started_at = time.monotonic()
    while True:
        elapsed = time.monotonic() - started_at
        remaining = max_runtime_sec - elapsed
        if remaining <= 0:
            await _terminate_ffmpeg_process(proc)
            return f"Transcode timeout (melebihi batas {int(max_runtime_sec)} detik)"
        try:
            line_bytes = await asyncio.wait_for(
                proc.stdout.readline(),
                timeout=min(stall_timeout_sec, remaining),
            )
        except asyncio.TimeoutError:
            await _terminate_ffmpeg_process(proc)
            if (time.monotonic() - started_at) >= max_runtime_sec:
                return f"Transcode timeout (melebihi batas {int(max_runtime_sec)} detik)"
            return f"Transcode stall (tidak ada progres selama {int(stall_timeout_sec)} detik)"
        if not line_bytes:
            return None
        line = line_bytes.decode("utf-8", errors="replace").strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        on_kv(k.strip(), v.strip())


async def _execute_download_and_cache(
    video_id: str,
    youtube_url: str,
    sample_rate: int = 24000,
    bitrate: str = "24k",
    duration_sec: Optional[int] = None,
):
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    s3_bitrate = normalize_audio_quality(bitrate)

    # Dual-Profile Target Paths for seamless support across both ESP32-C3 and ESP32-S3:
    # 1. ESP32-C3: 16kHz Mono @ 16k (Lightweight, low CPU load, stable memory)
    # 2. ESP32-S3: 24kHz Mono @ 24k (Sedang) or 48k (Tinggi / Jernih)
    target_cache_path_16k = AUDIO_CACHE_DIR / f"{safe_vid}_16000_16k.opus"
    target_cache_path_s3 = AUDIO_CACHE_DIR / f"{safe_vid}_24000_{s3_bitrate}.opus"

    has_16k = target_cache_path_16k.is_file() and target_cache_path_16k.stat().st_size > 10240
    has_s3 = target_cache_path_s3.is_file() and target_cache_path_s3.stat().st_size > 10240

    if has_16k and has_s3:
        logger.info("Precache: %s already cached for C3 (16kHz) and S3 (24kHz@%s), skipping.", safe_vid, s3_bitrate)
        _progress_state[safe_vid] = {
            "status": "ready",
            "percent": 100,
            "is_cached": True,
            "audio_quality": s3_bitrate,
            "size_bytes": target_cache_path_16k.stat().st_size + target_cache_path_s3.stat().st_size,
            "filename": target_cache_path_s3.name,
            "profiles": [target_cache_path_16k.name, target_cache_path_s3.name],
        }
        return

    _progress_state[safe_vid] = {
        "status": "downloading",
        "percent": 3,
        "audio_quality": s3_bitrate,
        "current_sec": 0.0,
        "total_sec": duration_sec,
        "updated_at": time.time(),
    }

    from xiaozhi.services.youtube_streamer import extract_audio_url

    source_url = _pop_cached_source_url(safe_vid, youtube_url)
    if source_url:
        logger.info("Precache: reusing yt-dlp audio URL for %s", video_id)
    else:
        source_url, _ = await extract_audio_url(video_id, target_url=youtube_url)
    if safe_vid in _cancelled_downloads:
        _cancelled_downloads.discard(safe_vid)
        logger.info("Precache superseded before transcode for %s (%s)", video_id, s3_bitrate)
        return
    if not source_url:
        logger.warning("Precache: failed to extract audio stream for %s (%s)", video_id, youtube_url)
        _progress_state[safe_vid] = {
            "status": "error",
            "percent": 0,
            "is_cached": False,
            "error": "Failed to extract audio stream",
        }
        return

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        logger.warning("Precache: ffmpeg not found on system, cannot transcode.")
        _progress_state[safe_vid] = {
            "status": "error",
            "percent": 0,
            "is_cached": False,
            "error": "ffmpeg not found",
        }
        return

    tmp_cache_path_16k = AUDIO_CACHE_DIR / f"{safe_vid}_16000_16k.tmp.{os.getpid()}.opus"
    tmp_cache_path_s3 = AUDIO_CACHE_DIR / f"{safe_vid}_24000_{s3_bitrate}.tmp.{os.getpid()}.opus"

    profiles_to_build = []
    if not has_16k:
        profiles_to_build.append((16000, "16k", tmp_cache_path_16k, target_cache_path_16k))
    if not has_s3:
        profiles_to_build.append((24000, s3_bitrate, tmp_cache_path_s3, target_cache_path_s3))

    cmd = [
        ffmpeg_bin,
        "-y",
        "-nostats",
        "-progress", "pipe:1",
        "-rw_timeout", _FFMPEG_RW_TIMEOUT_US,
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-headers", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)\r\n",
        "-i", source_url,
    ]
    for sr_val, br_val, tmp_out, _ in profiles_to_build:
        cmd.extend([
            "-vn",
            "-ac", "1",
            "-ar", str(sr_val),
            "-c:a", "libopus",
            "-b:a", br_val,
            "-vbr", "on",
            "-compression_level", "2",
            "-application", "audio",
            "-threads", "1",
            str(tmp_out),
        ])

    logger.info("Precache transcoding started for %s (profiles=%s)", video_id, [p[1] for p in profiles_to_build])
    _progress_state[safe_vid] = {
        "status": "downloading",
        "percent": 5,
        "audio_quality": s3_bitrate,
        "current_sec": 0.0,
        "total_sec": duration_sec,
        "updated_at": time.time(),
    }

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        _active_processes[safe_vid] = proc

        def _handle_progress_kv(k: str, v: str) -> None:
            if safe_vid in _cancelled_downloads:
                return
            if k == "out_time_us":
                try:
                    cur_us = int(v)
                    cur_sec = cur_us / 1_000_000.0
                    if duration_sec and duration_sec > 0:
                        pct = int((cur_sec / duration_sec) * 100)
                        pct = max(5, min(99, pct))
                    else:
                        pct = min(95, max(5, int(cur_sec / 3)))
                    _progress_state[safe_vid] = {
                        "status": "downloading",
                        "percent": pct,
                        "audio_quality": s3_bitrate,
                        "current_sec": round(cur_sec, 1),
                        "total_sec": duration_sec,
                        "updated_at": time.time(),
                    }
                except Exception:
                    pass
            elif k == "progress" and v == "end":
                _progress_state[safe_vid] = {
                    "status": "downloading",
                    "percent": 99,
                    "audio_quality": s3_bitrate,
                    "current_sec": duration_sec or 0,
                    "total_sec": duration_sec,
                    "updated_at": time.time(),
                }

        max_runtime = _compute_precache_max_runtime(duration_sec)
        watchdog_err = await _read_ffmpeg_progress_with_watchdog(
            proc,
            stall_timeout_sec=_FFMPEG_STALL_TIMEOUT_SEC,
            max_runtime_sec=max_runtime,
            on_kv=_handle_progress_kv,
        )
        if watchdog_err:
            for _, _, tmp_out, _ in profiles_to_build:
                if tmp_out.exists():
                    tmp_out.unlink(missing_ok=True)
            _progress_state[safe_vid] = {
                "status": "error",
                "percent": 0,
                "is_cached": False,
                "error": watchdog_err,
            }
            logger.warning("Precache ABORTED for %s: %s", video_id, watchdog_err)
            return

        await proc.wait()

        if safe_vid in _cancelled_downloads:
            _cancelled_downloads.discard(safe_vid)
            for _, _, tmp_out, _ in profiles_to_build:
                if tmp_out.exists():
                    tmp_out.unlink(missing_ok=True)
            logger.info("Precache aborted cleanly due to quality change for %s (%s)", video_id, s3_bitrate)
            return

        saved_paths = []
        for _, _, tmp_out, final_out in profiles_to_build:
            if tmp_out.exists() and tmp_out.stat().st_size > 10240:
                tmp_out.replace(final_out)
                saved_paths.append(final_out)

        existing_paths = [p for p in (target_cache_path_16k, target_cache_path_s3) if p.is_file() and p.stat().st_size > 10240]
        if proc.returncode == 0 and saved_paths:
            _progress_state[safe_vid] = {
                "status": "ready",
                "percent": 100,
                "is_cached": True,
                "audio_quality": s3_bitrate,
                "size_bytes": sum(p.stat().st_size for p in existing_paths),
                "filename": (target_cache_path_s3 if target_cache_path_s3.exists() else saved_paths[0]).name,
                "profiles": [p.name for p in existing_paths],
            }
            logger.info(
                "Precache SUCCESS: %s cached to disk (C3: %s, S3: %s)",
                video_id,
                target_cache_path_16k.name if target_cache_path_16k.exists() else "none",
                target_cache_path_s3.name if target_cache_path_s3.exists() else "none",
            )
        else:
            for _, _, tmp_out, _ in profiles_to_build:
                if tmp_out.exists():
                    tmp_out.unlink(missing_ok=True)
            _progress_state[safe_vid] = {
                "status": "error",
                "percent": 0,
                "is_cached": False,
                "error": f"Transcode failed (code {proc.returncode})",
            }
            logger.warning(
                "Precache FAILED for %s (exit code %s)",
                video_id,
                proc.returncode,
            )
    except Exception as exc:
        for _, _, tmp_out, _ in profiles_to_build:
            if tmp_out.exists():
                tmp_out.unlink(missing_ok=True)
        if safe_vid in _cancelled_downloads:
            _cancelled_downloads.discard(safe_vid)
            logger.info("Precache aborted cleanly due to quality change for %s (%s)", video_id, s3_bitrate)
            return
        _progress_state[safe_vid] = {
            "status": "error",
            "percent": 0,
            "is_cached": False,
            "error": str(exc),
        }
        logger.error("Precache subprocess error for %s: %s", video_id, exc)
    finally:
        _active_processes.pop(safe_vid, None)


async def enqueue_precache(
    video_id: str,
    youtube_url: str,
    sample_rate: int = 24000,
    bitrate: str = "24k",
    duration_sec: Optional[int] = None,
) -> bool:
    """
    Submits an audio track to the background download and transcoding queue.
    Returns True if scheduled, False if already cached or already in queue.
    """
    safe_vid = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(video_id or "").strip())
    if not safe_vid:
        return False

    target_quality = normalize_audio_quality(bitrate)
    status = get_track_cache_status(safe_vid, preferred_quality=target_quality)
    if status["is_cached"] or status["status"] == "live":
        return False

    # If still waiting in queue, update its target quality in place (or skip if unchanged).
    if safe_vid in _queue_set:
        if _queued_requests.get(safe_vid) == target_quality:
            return False
        _queued_requests[safe_vid] = target_quality
        _progress_state[safe_vid] = {
            "status": "downloading",
            "percent": 0,
            "audio_quality": target_quality,
            "current_sec": 0.0,
            "total_sec": duration_sec,
            "updated_at": time.time(),
        }
        return True

    # If actively downloading a different quality, cancel the stale transcode and queue the new one.
    if safe_vid in _active_downloads:
        running_quality = _active_qualities.get(safe_vid) or (_progress_state.get(safe_vid) or {}).get("audio_quality")
        if running_quality == target_quality:
            return False
        _cancelled_downloads.add(safe_vid)
        proc = _active_processes.get(safe_vid)
        if proc:
            try:
                proc.kill()
                logger.info("Superseding active precache %s (%s -> %s)", safe_vid, running_quality, target_quality)
            except Exception:
                pass

    _queue_set.add(safe_vid)
    _queued_requests[safe_vid] = target_quality
    _progress_state[safe_vid] = {
        "status": "downloading",
        "percent": 0,
        "audio_quality": target_quality,
        "current_sec": 0.0,
        "total_sec": duration_sec,
        "updated_at": time.time(),
    }
    await _queue.put({
        "video_id": safe_vid,
        "youtube_url": youtube_url,
        "sample_rate": sample_rate,
        "bitrate": target_quality,
        "duration_sec": duration_sec,
    })
    _ensure_worker_running()
    return True
