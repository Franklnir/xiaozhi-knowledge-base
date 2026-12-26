"""
Lightweight, free, SSRF-safe media metadata lookup service for playlist auto-fill.

Supports:
- Radio stations (instant lookup from registered stations, 0 network calls)
- YouTube (public oEmbed API: title, author_name, thumbnail_url)
- TikTok / vt.tiktok.com / vm.tiktok.com (safe redirect resolve + public oEmbed API,
  with optional lightweight yt-dlp fallback if oEmbed is empty)

Strictly bounded in-memory TTL cache and per-user rate limiter to stay light on RAM/CPU.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request as UrlRequest, build_opener

from xiaozhi.core.utils import extract_youtube_video_id
from xiaozhi.services.radio_service import find_radio_station, is_noice_station_url

logger = logging.getLogger("xiaozhi.media_meta")

_MAX_CACHE_ENTRIES = 256
_HIT_TTL_SEC = 30 * 60       # 30 min cache for valid metadata
_MISS_TTL_SEC = 2 * 60       # 2 min cache for misses/failures
_MAX_RESPONSE_BYTES = 65536  # 64 KB cap for oEmbed JSON
_MAX_REDIRECTS = 4
_RATE_LIMIT_MAX = 20
_RATE_LIMIT_WINDOW_SEC = 60.0
_MAX_RATE_USERS = 512

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_YOUTUBE_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
})

_TIKTOK_HOSTS = frozenset({
    "tiktok.com",
    "www.tiktok.com",
    "m.tiktok.com",
    "vt.tiktok.com",
    "vm.tiktok.com",
})

_TIKTOK_SHORT_HOSTS = frozenset({"vt.tiktok.com", "vm.tiktok.com"})

_ALLOWED_THUMB_EXACT = frozenset({"i.ytimg.com", "img.youtube.com", "i9.ytimg.com"})
_ALLOWED_THUMB_SUFFIXES = (
    ".ytimg.com",
    ".tiktokcdn.com",
    ".tiktokcdn-us.com",
    ".tiktokcdn-eu.com",
    ".muscdn.com",
    ".ibyteimg.com",
)

_cache_lock = threading.Lock()
_meta_cache: "OrderedDict[str, Tuple[Dict[str, Any], float]]" = OrderedDict()

_rate_lock = threading.Lock()
_rate_buckets: "OrderedDict[str, deque[float]]" = OrderedDict()


def _clean_text(value: Any, max_len: int) -> str:
    if not value:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def _is_safe_thumb_url(raw_url: Any) -> str:
    if not raw_url:
        return ""
    url = str(raw_url).strip()
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    if parsed.scheme != "https":
        return ""
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if host in _ALLOWED_THUMB_EXACT or any(host.endswith(suf) for suf in _ALLOWED_THUMB_SUFFIXES):
        return url
    return ""


def _read_json_capped(opener_fn: Callable[..., Any], req: UrlRequest, timeout: float) -> Optional[Dict[str, Any]]:
    with opener_fn(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        if status != 200:
            return None
        raw = resp.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            return None
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler())


def _is_allowed_host(host: str, allowlist: frozenset[str]) -> bool:
    return host.lower() in allowlist


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _cache_lock:
        entry = _meta_cache.get(key)
        if not entry:
            return None
        payload, exp = entry
        if now >= exp:
            _meta_cache.pop(key, None)
            return None
        _meta_cache.move_to_end(key)
        return dict(payload)


def _cache_set(key: str, payload: Dict[str, Any], ttl: float) -> None:
    exp = time.monotonic() + ttl
    with _cache_lock:
        _meta_cache[key] = (dict(payload), exp)
        _meta_cache.move_to_end(key)
        while len(_meta_cache) > _MAX_CACHE_ENTRIES:
            _meta_cache.popitem(last=False)


def clear_meta_cache() -> None:
    """Clear cache & rate-limit state (useful in unit tests)."""
    with _cache_lock:
        _meta_cache.clear()
    with _rate_lock:
        _rate_buckets.clear()


def check_lookup_rate_limit(user_key: str) -> bool:
    """Return True if request is allowed, False if user exceeded lookup quota."""
    now = time.monotonic()
    cutoff = now - _RATE_LIMIT_WINDOW_SEC
    with _rate_lock:
        bucket = _rate_buckets.get(user_key)
        if bucket is None:
            bucket = deque()
            _rate_buckets[user_key] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT_MAX:
            return False
        bucket.append(now)
        _rate_buckets.move_to_end(user_key)
        while len(_rate_buckets) > _MAX_RATE_USERS:
            _rate_buckets.popitem(last=False)
        return True


def _resolve_tiktok_shortlink_safe(raw_url: str, timeout: float = 4.0) -> str:
    """
    Follow redirects for vt.tiktok.com / vm.tiktok.com ONLY within _TIKTOK_HOSTS over HTTPS.
    Never connects to private/internal hosts or non-TikTok domains.
    """
    current = raw_url.strip()
    if current.startswith("http://"):
        current = "https://" + current[len("http://") :]

    for _ in range(_MAX_REDIRECTS):
        parsed = urlparse(current)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not _is_allowed_host(host, _TIKTOK_HOSTS):
            break
        if host not in _TIKTOK_SHORT_HOSTS:
            # Already on canonical TikTok host
            break

        req = UrlRequest(current, headers={"User-Agent": _USER_AGENT}, method="GET")
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=timeout):
                # No redirect returned
                break
        except HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                loc = (exc.headers.get("Location") or "").strip()
                if not loc:
                    break
                next_url = loc
                if next_url.startswith("/"):
                    next_url = f"https://{host}{next_url}"
                next_parsed = urlparse(next_url)
                next_host = (next_parsed.hostname or "").lower()
                if next_parsed.scheme != "https" or not _is_allowed_host(next_host, _TIKTOK_HOSTS):
                    break
                current = next_url
                continue
            break
        except (URLError, TimeoutError, OSError):
            break

    # Clean canonical TikTok video URL (strip tracking params for clean oEmbed lookup)
    m_vid = re.search(r"/(?:video|photo|v)/(\d{15,25})", current)
    if m_vid:
        parsed_c = urlparse(current)
        clean_path = re.sub(r"/(?:photo|v)/(\d+)", r"/video/\1", parsed_c.path)
        clean_host = (parsed_c.hostname or "www.tiktok.com").lower()
        if not _is_allowed_host(clean_host, _TIKTOK_HOSTS):
            clean_host = "www.tiktok.com"
        return f"https://{clean_host}{clean_path}"
    return current


def _fetch_youtube_oembed(canonical_url: str, timeout: float = 4.0) -> Optional[Dict[str, str]]:
    parsed = urlparse(canonical_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not _is_allowed_host(host, _YOUTUBE_HOSTS):
        return None
    oembed_url = f"https://www.youtube.com/oembed?url={quote(canonical_url, safe='')}&format=json"
    req = UrlRequest(oembed_url, headers={"User-Agent": _USER_AGENT})
    try:
        data = _read_json_capped(_NO_REDIRECT_OPENER.open, req, timeout=timeout)
        if not data:
            return None
        title = _clean_text(data.get("title"), 200)
        artist = _clean_text(data.get("author_name"), 120)
        thumb = _is_safe_thumb_url(data.get("thumbnail_url"))
        if not title and not artist:
            return None
        return {"title": title, "artist": artist, "thumbnail_url": thumb}
    except Exception as exc:
        logger.debug("YouTube oEmbed lookup failed for %s: %s", canonical_url, exc)
        return None


def _fetch_tiktok_oembed(clean_tiktok_url: str, timeout: float = 5.0) -> Optional[Dict[str, str]]:
    parsed = urlparse(clean_tiktok_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not _is_allowed_host(host, _TIKTOK_HOSTS):
        return None
    oembed_url = f"https://www.tiktok.com/oembed?url={quote(clean_tiktok_url, safe='')}"
    req = UrlRequest(oembed_url, headers={"User-Agent": _USER_AGENT})
    try:
        data = _read_json_capped(_NO_REDIRECT_OPENER.open, req, timeout=timeout)
        if not data:
            return None
        title = _clean_text(data.get("title"), 200)
        artist = _clean_text(data.get("author_name"), 120)
        thumb = _is_safe_thumb_url(data.get("thumbnail_url"))
        if not title and not artist:
            return None
        return {"title": title, "artist": artist, "thumbnail_url": thumb}
    except Exception as exc:
        logger.debug("TikTok oEmbed lookup failed for %s: %s", clean_tiktok_url, exc)
        return None


def _fetch_tiktok_ytdlp_fallback(clean_tiktok_url: str, timeout: int = 5) -> Optional[Dict[str, str]]:
    """Lightweight yt-dlp metadata-only fallback (no cookies, no download)."""
    parsed = urlparse(clean_tiktok_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not _is_allowed_host(host, _TIKTOK_HOSTS):
        return None
    try:
        import yt_dlp
    except ImportError:
        return None
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": timeout,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(clean_tiktok_url, download=False)
            if not info:
                return None
            title = _clean_text(info.get("title") or info.get("description"), 200)
            artist = _clean_text(
                info.get("uploader") or info.get("creator") or info.get("channel"),
                120,
            )
            thumb = _is_safe_thumb_url(info.get("thumbnail"))
            if not title and not artist:
                return None
            return {"title": title, "artist": artist, "thumbnail_url": thumb}
    except Exception as exc:
        logger.debug("TikTok yt-dlp fallback failed for %s: %s", clean_tiktok_url, exc)
        return None


def lookup_youtube_oembed_meta(video_url: str) -> Tuple[str, str]:
    """Convenience helper returning (title, artist) via YouTube oEmbed."""
    yt_id = extract_youtube_video_id((video_url or "").strip())
    if not yt_id:
        return "", ""
    canonical = f"https://www.youtube.com/watch?v={yt_id}"
    meta = _fetch_youtube_oembed(canonical)
    if not meta:
        return "", ""
    return meta.get("title", ""), meta.get("artist", "")


def lookup_media_metadata(raw_url: str) -> Dict[str, Any]:
    """
    Synchronously resolve metadata (title, artist, thumbnail_url, platform, video_id)
    for a YouTube, TikTok, or registered Radio URL using only free, SSRF-safe lookups.
    """
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return {"success": False, "found": False, "error": "URL kosong."}
    if len(cleaned) > 1024:
        return {"success": False, "found": False, "error": "URL terlalu panjang."}

    # 1. Registered Radio (instant, 0 network calls)
    station = find_radio_station(cleaned)
    if station:
        return {
            "success": True,
            "found": True,
            "platform": "radio",
            "video_id": station.video_id,
            "canonical_url": station.page_url,
            "title": _clean_text(station.title, 200),
            "artist": "Radio Live",
            "thumbnail_url": "",
            "source": "registry",
        }
    if is_noice_station_url(cleaned):
        return {
            "success": False,
            "found": False,
            "platform": "radio",
            "error": "Stasiun radio Noice belum terdaftar.",
        }

    # 2. YouTube (check ID/URL directly without hitting network first)
    yt_id = extract_youtube_video_id(cleaned)
    if yt_id:
        cache_key = f"yt:{yt_id}"
        cached = _cache_get(cache_key)
        if cached is not None:
            return {**cached, "cached": True}

        canonical = f"https://www.youtube.com/watch?v={yt_id}"
        meta = _fetch_youtube_oembed(canonical)
        thumb_default = f"https://img.youtube.com/vi/{yt_id}/mqdefault.jpg"
        if meta and (meta.get("title") or meta.get("artist")):
            result = {
                "success": True,
                "found": True,
                "platform": "youtube",
                "video_id": yt_id,
                "canonical_url": canonical,
                "title": meta.get("title", ""),
                "artist": meta.get("artist", ""),
                "thumbnail_url": meta.get("thumbnail_url") or thumb_default,
                "source": "oembed",
            }
            _cache_set(cache_key, result, _HIT_TTL_SEC)
            return result

        miss = {
            "success": True,
            "found": False,
            "platform": "youtube",
            "video_id": yt_id,
            "canonical_url": canonical,
            "title": "",
            "artist": "",
            "thumbnail_url": thumb_default,
            "source": "none",
        }
        _cache_set(cache_key, miss, _MISS_TTL_SEC)
        return miss

    # 3. TikTok (strict host allowlist; zero SSRF)
    candidate = cleaned
    if not candidate.startswith(("https://", "http://")):
        if re.match(r"^(?:www\.|m\.|vt\.|vm\.)?tiktok\.com/", candidate, re.IGNORECASE):
            candidate = "https://" + candidate
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if parsed.scheme in ("https", "http") and _is_allowed_host(host, _TIKTOK_HOSTS):
        if parsed.scheme == "http":
            candidate = "https://" + candidate[len("http://") :]

        # Cache key based on normalized initial URL (so repeat shortlink pastes hit cache immediately)
        init_key = f"tt_raw:{candidate.split('?', 1)[0]}"
        cached = _cache_get(init_key)
        if cached is not None:
            return {**cached, "cached": True}

        resolved = _resolve_tiktok_shortlink_safe(candidate)
        m_vid = re.search(r"/(?:video|photo|v)/(\d{15,25})", resolved)
        vid_id = f"tt_{m_vid.group(1)}" if m_vid else ""

        if vid_id:
            cached_vid = _cache_get(f"tt:{vid_id}")
            if cached_vid is not None:
                _cache_set(init_key, cached_vid, _HIT_TTL_SEC if cached_vid.get("found") else _MISS_TTL_SEC)
                return {**cached_vid, "cached": True}

        meta = _fetch_tiktok_oembed(resolved)
        source = "oembed"
        if not meta or not meta.get("title"):
            fb = _fetch_tiktok_ytdlp_fallback(resolved)
            if fb:
                meta = {
                    "title": fb.get("title") or (meta.get("title") if meta else ""),
                    "artist": fb.get("artist") or (meta.get("artist") if meta else ""),
                    "thumbnail_url": fb.get("thumbnail_url") or (meta.get("thumbnail_url") if meta else ""),
                }
                source = "ytdlp"

        if meta and (meta.get("title") or meta.get("artist")):
            result = {
                "success": True,
                "found": True,
                "platform": "tiktok",
                "video_id": vid_id or "tt_link",
                "canonical_url": resolved,
                "title": meta.get("title", ""),
                "artist": meta.get("artist", ""),
                "thumbnail_url": meta.get("thumbnail_url", ""),
                "source": source,
            }
            _cache_set(init_key, result, _HIT_TTL_SEC)
            if vid_id:
                _cache_set(f"tt:{vid_id}", result, _HIT_TTL_SEC)
            return result

        miss = {
            "success": True,
            "found": False,
            "platform": "tiktok",
            "video_id": vid_id or "tt_link",
            "canonical_url": resolved,
            "title": "",
            "artist": "",
            "thumbnail_url": "",
            "source": "none",
        }
        _cache_set(init_key, miss, _MISS_TTL_SEC)
        if vid_id:
            _cache_set(f"tt:{vid_id}", miss, _MISS_TTL_SEC)
        return miss

    return {
        "success": False,
        "found": False,
        "error": "Hanya mendukung link YouTube, TikTok, atau stasiun radio terdaftar.",
    }
