import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaozhi.services import clova_yt_profiles as svc


def test_clova_yt_profiles_default_and_save_reload(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "CLOVA_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(svc, "_get_s3_client", lambda: (None, ""))
    svc.invalidate_yt_profiles_cache()

    default_cfg = svc.get_clova_yt_profiles()
    assert default_cfg["schema"] == 1
    assert default_cfg["storage_backend"] == "builtin_default"
    assert default_cfg["profiles"][0]["name"] == "VISIONOS"
    assert default_cfg["etag"].startswith('"')

    custom = {
        "profiles": [
            {
                "name": "CUSTOM_VR",
                "client_id": "28",
                "version": "1.99.0",
                "user_agent": "TestUA/1.0",
                "client_obj": {"clientName": "ANDROID_VR", "clientVersion": "1.99.0", "hl": "en"},
            }
        ]
    }
    saved = svc.save_clova_yt_profiles(json.dumps(custom), admin_user={"username": "admin"}, request_id="req_test_1")
    assert saved["profiles"][0]["name"] == "CUSTOM_VR"
    assert saved["etag"] != default_cfg["etag"]

    # Force reload from disk cache
    svc.invalidate_yt_profiles_cache()
    reloaded = svc.get_clova_yt_profiles()
    assert reloaded["profiles"][0]["name"] == "CUSTOM_VR"
    assert reloaded["etag"] == saved["etag"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        "{invalid json",
        {"profiles": []},
        {"profiles": [{"name": "NO_UA", "client_id": "1", "version": "1.0", "client_obj": {"clientName": "X", "clientVersion": "1"}}]},
        {"profiles": [{"name": "NO_CLIENT_NAME", "client_id": "1", "version": "1.0", "user_agent": "UA", "client_obj": {}}]},
    ],
)
def test_clova_yt_profiles_validation_rejects_bad_input(bad_payload):
    with pytest.raises(ValueError):
        svc.validate_yt_profiles_payload(bad_payload)


def test_clova_yt_profiles_http_endpoint_etag_304(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "CLOVA_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(svc, "_get_s3_client", lambda: (None, ""))
    svc.invalidate_yt_profiles_cache()

    from xiaozhi.routers.clova import router as clova_router

    app = FastAPI()
    app.include_router(clova_router)
    client = TestClient(app)

    r1 = client.get("/api/clova/yt-profiles")
    assert r1.status_code == 200
    assert r1.headers.get("etag")
    assert r1.headers.get("x-request-id")
    body = r1.json()
    assert body["profiles"][0]["name"] == "VISIONOS"
    assert body["request_id"]

    # Conditional GET with matching ETag -> 304 Not Modified
    r2 = client.get("/api/clova/yt-profiles", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304
    assert r2.content == b""


def test_clova_yt_profiles_auto_sync_from_ytdlp_and_admin_override(tmp_path, monkeypatch):
    import sys
    import types

    monkeypatch.setattr(svc, "CLOVA_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(svc, "_get_s3_client", lambda: (None, ""))
    svc.invalidate_yt_profiles_cache()

    fake_clients = {
        "visionos": {
            "INNERTUBE_CONTEXT": {
                "client": {
                    "clientName": "VISIONOS",
                    "clientVersion": "1.02",
                    "userAgent": svc.DEFAULT_YT_PROFILES[0]["user_agent"],
                    "osVersion": "26.5.23O471",
                }
            }
        },
        "android": {
            "INNERTUBE_CONTEXT": {
                "client": {
                    "clientName": "ANDROID",
                    "clientVersion": "21.99.999",
                    "androidSdkVersion": 34,
                    "osVersion": "14",
                    "userAgent": "com.google.android.youtube/21.99.999 (Linux; U; Android 14) gzip",
                }
            }
        },
        "ios": {
            "INNERTUBE_CONTEXT": {
                "client": {
                    "clientName": "IOS",
                    "clientVersion": "21.88.8",
                    "osVersion": "18.4.0",
                    "userAgent": "com.google.ios.youtube/21.88.8 (iPhone16,2; U; CPU iOS 18_4_0 like Mac OS X;)",
                }
            }
        },
    }
    fake_base_mod = types.ModuleType("yt_dlp.extractor.youtube._base")
    fake_base_mod.INNERTUBE_CLIENTS = fake_clients
    monkeypatch.setitem(sys.modules, "yt_dlp.extractor.youtube._base", fake_base_mod)

    # 1. Auto-sync upgrades ANDROID & IOS from builtin_default
    res1 = svc.sync_clova_yt_profiles_from_ytdlp()
    assert res1["changed"] is True
    assert any("ANDROID:21.99.999" in x for x in res1["updated"])
    assert any("IOS:21.88.8" in x for x in res1["updated"])

    # 2. Second run is a zero-write no-op
    res2 = svc.sync_clova_yt_profiles_from_ytdlp()
    assert res2["changed"] is False
    assert res2["reason"] == "up_to_date"

    # 3. Manual Admin override is respected and never overwritten by auto-sync
    svc.save_clova_yt_profiles(
        [
            {
                "name": "ANDROID",
                "client_id": "3",
                "version": "19.99.0",
                "user_agent": "ManualAdminUA/1.0",
                "client_obj": {"clientName": "ANDROID", "clientVersion": "19.99.0", "hl": "en"},
            }
        ],
        admin_user={"username": "frank_admin"},
        request_id="manual-test",
    )
    res3 = svc.sync_clova_yt_profiles_from_ytdlp()
    assert res3["changed"] is False
    assert res3["reason"].startswith("manual_override:")
    assert svc.get_clova_yt_profiles()["profiles"][0]["version"] == "19.99.0"
