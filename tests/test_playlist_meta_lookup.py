from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaozhi.routers import playlist as playlist_router
from xiaozhi.services import media_meta_service as meta


def _make_json_resp(payload: dict, status: int = 200):
    import json

    raw = json.dumps(payload).encode("utf-8")

    class _Resp:
        def __init__(self):
            self.status = status
            self._buf = BytesIO(raw)

        def read(self, n: int = -1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return _Resp()


def test_rejects_ssrf_and_arbitrary_urls():
    meta.clear_meta_cache()
    for bad in [
        "http://127.0.0.1:8000/admin",
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example.com/tiktok.com/video/123",
        "file:///etc/passwd",
    ]:
        res = meta.lookup_media_metadata(bad)
        assert res["success"] is False
        assert res["found"] is False


def test_thumbnail_allowlist_and_clean_text():
    assert meta._is_safe_thumb_url("http://img.youtube.com/vi/abc/0.jpg") == ""
    assert meta._is_safe_thumb_url("https://evil.example/a.jpg") == ""
    assert meta._is_safe_thumb_url("https://i.ytimg.com/vi/abc/hqdefault.jpg").startswith("https://")
    assert meta._is_safe_thumb_url("https://p16-sign-sg.tiktokcdn.com/abc.jpeg").startswith("https://")
    assert meta._clean_text("  Lagu   Bagus\n\tBanget  ", 50) == "Lagu Bagus Banget"
    assert len(meta._clean_text("a" * 300, 120)) == 120


def test_youtube_oembed_lookup_and_cache():
    meta.clear_meta_cache()
    calls = []

    def fake_open(req, timeout=4.0):
        calls.append(req.full_url)
        return _make_json_resp({
            "title": "Rungkad Official MV",
            "author_name": "Happy Asmara",
            "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
        })

    with patch.object(meta._NO_REDIRECT_OPENER, "open", side_effect=fake_open):
        first = meta.lookup_media_metadata("https://youtu.be/dQw4w9WgXcQ")
        second = meta.lookup_media_metadata("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    assert first["success"] is True
    assert first["found"] is True
    assert first["platform"] == "youtube"
    assert first["title"] == "Rungkad Official MV"
    assert first["artist"] == "Happy Asmara"
    assert second["cached"] is True
    assert len(calls) == 1


def test_tiktok_shortlink_safe_redirect_and_oembed():
    meta.clear_meta_cache()

    def fake_open(req, timeout=5.0):
        if "vt.tiktok.com/ZSt8S1nVh/" in req.full_url:
            raise HTTPError(
                req.full_url,
                302,
                "Found",
                {"Location": "https://www.tiktok.com/@penyanyi/video/7400000000000000001?is_from_webapp=1"},
                None,
            )
        if "tiktok.com/oembed" in req.full_url:
            assert "7400000000000000001" in req.full_url
            return _make_json_resp({
                "title": "DJ Santai Viral TikTok",
                "author_name": "DJ Nusantara",
                "thumbnail_url": "https://p16-sign-sg.tiktokcdn.com/cover.jpeg",
            })
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    with patch.object(meta._NO_REDIRECT_OPENER, "open", side_effect=fake_open):
        res = meta.lookup_media_metadata("https://vt.tiktok.com/ZSt8S1nVh/")

    assert res["success"] is True
    assert res["found"] is True
    assert res["platform"] == "tiktok"
    assert res["video_id"] == "tt_7400000000000000001"
    assert res["title"] == "DJ Santai Viral TikTok"
    assert res["artist"] == "DJ Nusantara"
    assert res["source"] == "oembed"


def test_tiktok_shortlink_blocks_evil_redirect():
    meta.clear_meta_cache()

    def fake_open(req, timeout=5.0):
        if "vt.tiktok.com/" in req.full_url:
            raise HTTPError(
                req.full_url,
                302,
                "Found",
                {"Location": "http://127.0.0.1:9000/internal"},
                None,
            )
        if "tiktok.com/oembed" in req.full_url:
            return _make_json_resp({}, status=404)
        raise AssertionError(f"SSRF redirect was followed: {req.full_url}")

    with (
        patch.object(meta._NO_REDIRECT_OPENER, "open", side_effect=fake_open),
        patch.object(meta, "_fetch_tiktok_ytdlp_fallback", return_value=None),
    ):
        res = meta.lookup_media_metadata("https://vt.tiktok.com/BADCODE/")

    assert res["success"] is True
    assert res["found"] is False


def test_tiktok_ytdlp_fallback_when_oembed_empty():
    meta.clear_meta_cache()
    with (
        patch.object(meta, "_fetch_tiktok_oembed", return_value=None),
        patch.object(
            meta,
            "_fetch_tiktok_ytdlp_fallback",
            return_value={
                "title": "Lagu Fallback",
                "artist": "Kreator TT",
                "thumbnail_url": "https://p16-sign-sg.tiktokcdn.com/fb.jpg",
            },
        ),
    ):
        res = meta.lookup_media_metadata("https://www.tiktok.com/@kreator/video/7400000000000000002")

    assert res["found"] is True
    assert res["source"] == "ytdlp"
    assert res["title"] == "Lagu Fallback"
    assert res["artist"] == "Kreator TT"


def test_radio_lookup_is_instant():
    meta.clear_meta_cache()
    fake_station = SimpleNamespace(
        video_id="radio_live_demo",
        title="Prambors FM",
        page_url="https://open.noice.id/catalog/11111111-1111-1111-1111-111111111111",
    )
    with patch.object(meta, "find_radio_station", return_value=fake_station):
        res = meta.lookup_media_metadata(fake_station.page_url)
    assert res["success"] is True
    assert res["found"] is True
    assert res["platform"] == "radio"
    assert res["title"] == "Prambors FM"
    assert res["source"] == "registry"


def test_lookup_endpoint_auth_and_rate_limit():
    meta.clear_meta_cache()
    app = FastAPI()
    app.include_router(playlist_router.router)
    client = TestClient(app)

    # Unauthenticated -> 401
    unauth = client.get("/api/v1/playlist/lookup-meta?url=https://youtu.be/dQw4w9WgXcQ")
    assert unauth.status_code in (401, 403)

    # Authenticated + rate limited after 20 requests
    with (
        patch.object(playlist_router, "require_user", return_value={"id": 42, "username": "tester"}),
        patch.object(
            playlist_router,
            "lookup_media_metadata",
            return_value={"success": True, "found": True, "title": "Test", "artist": "Artist"},
        ),
    ):
        for _ in range(20):
            r = client.get("/api/v1/playlist/lookup-meta?url=https://youtu.be/dQw4w9WgXcQ")
            assert r.status_code == 200
            assert r.headers.get("cache-control") == "no-store"
        r_limited = client.get("/api/v1/playlist/lookup-meta?url=https://youtu.be/dQw4w9WgXcQ")
        assert r_limited.status_code == 429


def test_playlist_template_wires_autofill_safely():
    html = Path("templates/playlist.html").read_text(encoding="utf-8")
    assert "/api/v1/playlist/lookup-meta?url=" in html
    assert "dataset.autofilled" in html
    assert "addMetaStatus" in html
    assert "idEl.textContent = data.artist ?" in html
