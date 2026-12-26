"""Tests for centralized yt-dlp configuration and extract_audio_url TTL cache."""

from __future__ import annotations

import asyncio
import threading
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


def test_apply_ytdlp_options_sets_persistent_cachedir(tmp_path, monkeypatch):
    monkeypatch.delenv("YTDLP_CACHE_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    merged = ytdlp_config.apply_ytdlp_options({"quiet": True})
    expected = tmp_path / "yt-dlp"
    assert merged["cachedir"] == str(expected)
    assert expected.is_dir()


def test_schedule_pre_resolve_and_single_flight_dedup(monkeypatch):
    youtube_streamer._EXTRACT_CACHE.clear()
    youtube_streamer._INFLIGHT_RESOLVES.clear()
    youtube_streamer._ACTIVE_PRERESOLVES = 0
    monkeypatch.delenv("YTDLP_COOKIES_FILE", raising=False)
    monkeypatch.delenv("YTDLP_PROXY", raising=False)

    started = threading.Event()
    release = threading.Event()

    fake_ydl = MagicMock()
    fake_ydl.__enter__.return_value = fake_ydl

    def _slow_extract(query, download=False):
        started.set()
        release.wait(timeout=5)
        return {
            "url": "https://rr2---sn-example.googlevideo.com/videoplayback?id=99",
            "title": "Pre-Resolved Song",
        }

    fake_ydl.extract_info.side_effect = _slow_extract

    async def _run():
        with patch.object(youtube_streamer.yt_dlp, "YoutubeDL", return_value=fake_ydl) as ydl_cls:
            assert youtube_streamer.schedule_pre_resolve(
                "abc12345678",
                target_url="https://www.youtube.com/watch?v=abc12345678",
            ) is True
            assert started.wait(timeout=3)
            # Duplicate pre-resolve for same video is skipped
            assert youtube_streamer.schedule_pre_resolve("abc12345678") is False
            # Second distinct video is skipped while cap=1 pre-resolve is busy
            assert youtube_streamer.schedule_pre_resolve("zzz99999999") is False

            # Live caller joins the in-flight pre-resolve (no second yt-dlp invocation)
            live_task = asyncio.create_task(youtube_streamer.extract_audio_url("abc12345678"))
            await asyncio.sleep(0.05)
            release.set()
            url, title = await live_task

            assert url == "https://rr2---sn-example.googlevideo.com/videoplayback?id=99"
            assert title == "Pre-Resolved Song"
            assert ydl_cls.call_count == 1

    asyncio.run(_run())
