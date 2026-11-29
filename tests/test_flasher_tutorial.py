"""Web Flasher tutorial URL validation, persistence, and admin update safety."""

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from xiaozhi.database.sqlite_store import SQLiteStore
from xiaozhi.database.store import HFJsonStore
from xiaozhi.routers import admin_firmware_ui
from xiaozhi.services.flasher_tutorial import (
    DEFAULT_TUTORIAL_VIDEO_ID,
    get_tutorial_video_id,
    parse_tutorial_video_url,
)


ADMIN = {"id": 1, "username": "admin", "role": "admin"}
USER = {"id": 2, "username": "user", "role": "user"}


def test_tutorial_accepts_only_individual_https_youtube_videos():
    assert parse_tutorial_video_url("https://youtu.be/30IZmERCWH8?si=hBaVmlSsHORrVpcS") == DEFAULT_TUTORIAL_VIDEO_ID
    assert parse_tutorial_video_url("https://www.youtube.com/watch?v=30IZmERCWH8") == DEFAULT_TUTORIAL_VIDEO_ID
    assert parse_tutorial_video_url("") == ""
    for url in (
        "https://youtu.be.evil.example/30IZmERCWH8",
        "http://youtu.be/30IZmERCWH8",
        "https://youtube.com/playlist?list=30IZmERCWH8",
        "https://youtu.be/30IZmERCWH8/another",
        "javascript:alert(1)",
    ):
        with pytest.raises(ValueError):
            parse_tutorial_video_url(url)


def test_sqlite_tutorial_setting_persists_and_requires_admin(tmp_path):
    db_path = str(tmp_path / "site.db")
    store = SQLiteStore(db_path=db_path)
    assert store.get_flasher_tutorial_video_id() == DEFAULT_TUTORIAL_VIDEO_ID
    with pytest.raises(PermissionError):
        store.set_flasher_tutorial_video_id("ABCDEFGHIJK", USER)
    store.set_flasher_tutorial_video_id("ABCDEFGHIJK", ADMIN)
    assert SQLiteStore(db_path=db_path).get_flasher_tutorial_video_id() == "ABCDEFGHIJK"
    store.set_flasher_tutorial_video_id("", ADMIN)
    assert get_tutorial_video_id(store) == ""


def test_json_tutorial_setting_persists_and_requires_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_DB_LOCAL_ONLY", "true")
    monkeypatch.setenv("HF_DB_CACHE_DIR", str(tmp_path))
    store = HFJsonStore()
    assert store.get_flasher_tutorial_video_id() == DEFAULT_TUTORIAL_VIDEO_ID
    with pytest.raises(PermissionError):
        store.set_flasher_tutorial_video_id("ABCDEFGHIJK", USER)
    store.set_flasher_tutorial_video_id("ABCDEFGHIJK", ADMIN)
    assert HFJsonStore().get_flasher_tutorial_video_id() == "ABCDEFGHIJK"


def test_admin_update_checks_csrf_and_rejects_bad_url(monkeypatch):
    class RecordingStore:
        saved = None

        def set_flasher_tutorial_video_id(self, video_id, admin):
            self.saved = video_id

    store = RecordingStore()
    monkeypatch.setattr(admin_firmware_ui, "get_store", lambda: store)
    monkeypatch.setattr(admin_firmware_ui, "require_admin", lambda request: ADMIN)

    def check_csrf(request, token, admin):
        if token != "valid":
            raise HTTPException(status_code=403)

    monkeypatch.setattr(admin_firmware_ui, "validate_csrf", check_csrf)
    app = FastAPI()
    app.include_router(admin_firmware_ui.router)
    client = TestClient(app)
    path = "/admin/firmware/tutorial-video"

    bad_csrf = client.post(path, data={"video_url": "https://youtu.be/30IZmERCWH8", "csrf_token": "bad"})
    assert bad_csrf.status_code == 403
    assert store.saved is None

    bad_url = client.post(path, data={"video_url": "https://youtu.be.evil.example/30IZmERCWH8", "csrf_token": "valid"}, follow_redirects=False)
    assert bad_url.status_code == 303
    assert store.saved is None

    valid = client.post(path, data={"video_url": "https://youtu.be/30IZmERCWH8?si=abc", "csrf_token": "valid"}, follow_redirects=False)
    assert valid.status_code == 303
    assert store.saved == DEFAULT_TUTORIAL_VIDEO_ID
