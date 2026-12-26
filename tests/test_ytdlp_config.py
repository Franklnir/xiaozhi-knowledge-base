"""Tests for centralized yt-dlp configuration and extract_audio_url TTL cache."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

from xiaozhi.services import youtube_streamer, ytdlp_config


def test_apply_ytdlp_options_adds_cookies_proxy_and_clients(tmp_path, monkeypatch):
    cookie_file = tmp_path / "youtube_cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n", encoding="utf-8")

    monkeypatch.setenv("YTDLP_COOKIES_FILE", str(cookie_file))
    monkeypatch.setenv("YTDLP_PROXY", "socks5h://127.0.0.1:1080")
    monkeypatch.setenv("YTDLP_PLAYER_CLIENT", "web, mweb")

    base = {"quiet": True}
    merged = ytdlp_config.apply_ytdlp_options(base)

    assert base == {"quiet": True}
    assert merged["cookiefile"] == str(cookie_file)
    assert merged["proxy"] == "socks5h://127.0.0.1:1080"
    assert merged["extractor_args"]["youtube"]["player_client"] == ["web", "mweb"]


def test_apply_ytdlp_options_skips_missing_or_empty_cookies(tmp_path, monkeypatch):
    empty_cookie = tmp_path / "empty.txt"
    empty_cookie.write_text("", encoding="utf-8")

    monkeypatch.setenv("YTDLP_COOKIES_FILE", str(empty_cookie))
    monkeypatch.delenv("YTDLP_PROXY", raising=False)
    monkeypatch.delenv("YTDLP_PLAYER_CLIENT", raising=False)

    merged = ytdlp_config.apply_ytdlp_options({"quiet": True})
    assert "cookiefile" not in merged
    assert "proxy" not in merged
    assert "extractor_args" not in merged


def test_extract_audio_url_caches_resolved_stream(monkeypatch):
    youtube_streamer._EXTRACT_CACHE.clear()
    monkeypatch.delenv("YTDLP_COOKIES_FILE", raising=False)
    monkeypatch.delenv("YTDLP_PROXY", raising=False)

    fake_ydl = MagicMock()
    fake_ydl.__enter__.return_value = fake_ydl
    fake_ydl.extract_info.return_value = {
        "url": "https://rr1---sn-example.googlevideo.com/videoplayback?id=1",
        "title": "Test Song",
    }

    with patch.object(youtube_streamer.yt_dlp, "YoutubeDL", return_value=fake_ydl) as ydl_cls:
        url1, title1 = asyncio.run(youtube_streamer.extract_audio_url("dQw4w9WgXcQ"))
        url2, title2 = asyncio.run(youtube_streamer.extract_audio_url("dQw4w9WgXcQ"))
        url3, title3 = asyncio.run(youtube_streamer.extract_audio_url("dQw4w9WgXcQ", force_refresh=True))

    assert url1 == url2 == url3 == "https://rr1---sn-example.googlevideo.com/videoplayback?id=1"
    assert title1 == title2 == title3 == "Test Song"
    assert ydl_cls.call_count == 2
