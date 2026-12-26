"""Centralized yt-dlp runtime configuration (cookies, proxy, optional client overrides)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

DEFAULT_YTDLP_COOKIES_FILE = "/app/data/youtube_cookies.txt"


def get_ytdlp_cookies_file() -> Optional[str]:
    """Return path to an existing, non-empty Netscape cookies.txt file if configured."""
    raw = os.environ.get("YTDLP_COOKIES_FILE", DEFAULT_YTDLP_COOKIES_FILE).strip()
    if not raw:
        return None
    path = Path(raw)
    try:
        if path.is_file() and path.stat().st_size > 0:
            return str(path)
    except OSError:
        return None
    return None


def get_ytdlp_proxy() -> Optional[str]:
    """Return optional proxy URL for yt-dlp (e.g. socks5h://... or http://...)."""
    raw = os.environ.get("YTDLP_PROXY", "").strip()
    return raw or None


def get_ytdlp_player_clients() -> list[str]:
    """Return optional comma-separated YouTube player_client overrides from YTDLP_PLAYER_CLIENT."""
    raw = os.environ.get("YTDLP_PLAYER_CLIENT", "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def get_ytdlp_cache_dir() -> Optional[str]:
    """Return persistent yt-dlp cache dir when YTDLP_CACHE_DIR or XDG_CACHE_HOME is set."""
    explicit = os.environ.get("YTDLP_CACHE_DIR", "").strip()
    if explicit:
        cache_path = Path(explicit)
    else:
        xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
        if not xdg:
            return None
        cache_path = Path(xdg) / "yt-dlp"
    try:
        cache_path.mkdir(parents=True, exist_ok=True)
        return str(cache_path)
    except OSError:
        return None


def apply_ytdlp_options(
    opts: dict[str, Any],
    *,
    include_cookies: bool = True,
    include_proxy: bool = True,
) -> dict[str, Any]:
    """Return a shallow copy of yt-dlp options enriched with cookies, proxy, cache, and client args."""
    merged = dict(opts)

    if include_cookies and "cookiefile" not in merged:
        cookies_path = get_ytdlp_cookies_file()
        if cookies_path:
            merged["cookiefile"] = cookies_path

    if include_proxy and "proxy" not in merged:
        proxy_url = get_ytdlp_proxy()
        if proxy_url:
            merged["proxy"] = proxy_url

    if "cachedir" not in merged:
        cache_dir = get_ytdlp_cache_dir()
        if cache_dir:
            merged["cachedir"] = cache_dir

    clients = get_ytdlp_player_clients()
    if clients:
        extractor_args = dict(merged.get("extractor_args") or {})
        youtube_args = dict(extractor_args.get("youtube") or {})
        if "player_client" not in youtube_args:
            youtube_args["player_client"] = clients
            extractor_args["youtube"] = youtube_args
            merged["extractor_args"] = extractor_args

    return merged
