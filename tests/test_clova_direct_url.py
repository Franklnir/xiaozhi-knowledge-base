"""Tests for /api/clova/direct-url/{video_id} server-assisted Clova Direct playback."""

from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaozhi.routers import clova as clova_mod


def _make_client(monkeypatch):
    app = FastAPI()
    app.include_router(clova_mod.router)
    clova_mod._DIRECT_URL_REFRESH_COOLDOWN.clear()
    return TestClient(app)


def test_direct_url_requires_auth(monkeypatch):
    client = _make_client(monkeypatch)
    monkeypatch.setattr("xiaozhi.dependencies.get_current_user", lambda _r: None)
    store = Mock()
    store.verify_clova_mqtt_token.return_value = None
    monkeypatch.setattr(clova_mod, "get_store", lambda: store)

    assert client.get("/api/clova/direct-url/LlN8MPS7KQs").status_code == 401
    assert client.get("/api/clova/direct-url/LlN8MPS7KQs", headers={"Authorization": "Bearer bad"}).status_code == 401


def test_direct_url_valid_device_token_returns_googlevideo_opus(monkeypatch):
    client = _make_client(monkeypatch)
    store = Mock()
    store.verify_clova_mqtt_token.return_value = {"owner_id": 7, "mac": "CLOVA-7"}
    monkeypatch.setattr(clova_mod, "get_store", lambda: store)

    async def fake_extract(vid, target_url=None, force_refresh=False):
        assert vid == "LlN8MPS7KQs"
        return (
            "https://rr1---sn-test.googlevideo.com/videoplayback?itag=251&mime=audio%2Fwebm&clen=2183759&ipbypass=yes",
            "snowfall",
        )

    monkeypatch.setattr("xiaozhi.services.youtube_streamer.extract_audio_url", fake_extract)

    res = client.get(
        "/api/clova/direct-url/LlN8MPS7KQs",
        headers={"Authorization": "Bearer clv_live_valid_token_123456"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["success"] is True
    assert body["mime"] == "audio/webm"
    assert body["itag"] == 251
    assert body["content_length"] == 2183759
    assert body["url"].startswith("https://rr1---sn-test.googlevideo.com/")
    assert "cookie" not in res.text.lower()


def test_direct_url_rejects_bad_id_non_googlevideo_and_non_webm(monkeypatch):
    client = _make_client(monkeypatch)
    store = Mock()
    store.verify_clova_mqtt_token.return_value = {"owner_id": 7}
    monkeypatch.setattr(clova_mod, "get_store", lambda: store)
    hdr = {"Authorization": "Bearer clv_live_valid_token_123456"}

    assert client.get("/api/clova/direct-url/bad!", headers=hdr).status_code == 400

    async def fake_evil(_vid, target_url=None, force_refresh=False):
        return ("http://127.0.0.1:8080/internal", "evil")

    monkeypatch.setattr("xiaozhi.services.youtube_streamer.extract_audio_url", fake_evil)
    assert client.get("/api/clova/direct-url/LlN8MPS7KQs", headers=hdr).status_code == 502

    async def fake_mp4(_vid, target_url=None, force_refresh=False):
        return ("https://rr1---sn-test.googlevideo.com/videoplayback?itag=140&mime=audio%2Fmp4", "song")

    monkeypatch.setattr("xiaozhi.services.youtube_streamer.extract_audio_url", fake_mp4)
    assert client.get("/api/clova/direct-url/LlN8MPS7KQs", headers=hdr).status_code == 422


def test_direct_url_force_refresh_respects_cooldown(monkeypatch):
    client = _make_client(monkeypatch)
    store = Mock()
    store.verify_clova_mqtt_token.return_value = {"owner_id": 7}
    monkeypatch.setattr(clova_mod, "get_store", lambda: store)
    hdr = {"Authorization": "Bearer clv_live_valid_token_123456"}
    seen = []

    async def fake_extract(_vid, target_url=None, force_refresh=False):
        seen.append(force_refresh)
        return ("https://rr1---sn-test.googlevideo.com/videoplayback?itag=251&mime=audio%2Fwebm", "song")

    monkeypatch.setattr("xiaozhi.services.youtube_streamer.extract_audio_url", fake_extract)
    assert client.get("/api/clova/direct-url/LlN8MPS7KQs?force_refresh=1", headers=hdr).status_code == 200
    assert client.get("/api/clova/direct-url/LlN8MPS7KQs?force_refresh=1", headers=hdr).status_code == 200
    assert seen == [True, False]
