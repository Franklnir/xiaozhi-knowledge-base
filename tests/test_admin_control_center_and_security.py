"""Tests for Tahap 1-3 Admin Control Center and Admin Security Hardening."""

from pathlib import Path
from unittest.mock import Mock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from xiaozhi.routers import admin as admin_router_mod
from xiaozhi.routers import admin_chat_memory as chat_mem_mod
from xiaozhi.routers import admin_firmware_ui as fw_ui_mod
from xiaozhi.services import admin_overview_service as overview_svc


def _sample_users():
    return [
        {
            "id": 1,
            "username": "alice",
            "email": "alice@example.com",
            "device_mac": "AA:BB:CC:00:00:01",
            "device_name": "Clova 1",
            "is_playing": False,
            "mcp_status": {"connected": True},
            "activity_today": {"has_activity": True, "has_stream": False, "has_tools": True, "tools_count": 4, "youtube_count": 0},
        },
        {
            "id": 2,
            "username": "bob",
            "email": "bob@example.com",
            "device_mac": "",
            "device_name": "",
            "is_playing": True,
            "current_track": "Test Song",
            "mcp_status": {"connected": False},
            "activity_today": {"has_activity": True, "has_stream": True, "has_tools": False, "tools_count": 0, "youtube_count": 2},
        },
        {
            "id": 3,
            "username": "charlie",
            "email": "charlie@example.com",
            "device_mac": "",
            "device_name": "",
            "is_playing": False,
            "mcp_status": {"connected": False},
            "activity_today": {"has_activity": False, "has_stream": False, "has_tools": False, "tools_count": 0, "youtube_count": 0},
        },
    ]


def test_paginate_admin_users_filter_search_sort_and_bounds():
    users = _sample_users()

    # Default priority: playing (bob) -> active (alice) -> idle (charlie)
    res = overview_svc.paginate_admin_users(users, page=1, per_page=25)
    assert [u["username"] for u in res["items"]] == ["bob", "alice", "charlie"]
    assert res["total"] == 3
    assert res["total_pages"] == 1

    # Filter mac_saved
    mac_res = overview_svc.paginate_admin_users(users, filter_mode="mac_saved")
    assert [u["username"] for u in mac_res["items"]] == ["alice"]

    # Filter stream_youtube
    yt_res = overview_svc.paginate_admin_users(users, filter_mode="stream_youtube")
    assert [u["username"] for u in yt_res["items"]] == ["bob"]

    # Search by email
    search_res = overview_svc.paginate_admin_users(users, q="charlie@")
    assert [u["username"] for u in search_res["items"]] == ["charlie"]

    # Clamped per_page (min 10, max 100) and clamped page
    clamped = overview_svc.paginate_admin_users(users, page=99, per_page=1)
    assert clamped["per_page"] == 10
    assert clamped["page"] == 1


def test_get_admin_overview_metrics_caches_and_builds_alerts(monkeypatch):
    overview_svc.invalidate_admin_overview_cache()
    sys_calls = []

    def fake_sys():
        sys_calls.append(1)
        return {
            "cpu_pct": 12.0,
            "ram_used_mb": 880.0,
            "ram_total_mb": 967.0,
            "ram_pct": 91.0,
            "disk_used_gb": 18.0,
            "disk_total_gb": 20.0,
            "disk_pct": 90.0,
        }

    def fake_db(_store):
        return (
            {
                "latency_ms": 2.5,
                "mqtt_events_rows": 250000,
                "mqtt_events_size": "80 MB",
                "chat_history_rows": 1000,
                "chat_history_size": "5 MB",
                "audio_queue_rows": 100,
            },
            [{"date": "2026-12-26", "label": "26/12", "tool_calls": 10, "failed_calls": 2, "youtube_streams": 3}],
            [{"tool_name": "scrape_webpage", "total": 10, "failed": 6, "fail_pct": 60.0}],
        )

    monkeypatch.setattr(overview_svc, "_collect_system_metrics", fake_sys)
    monkeypatch.setattr(overview_svc, "_collect_db_metrics", fake_db)

    first = overview_svc.get_admin_overview_metrics(Mock(), totals={"users": 10})
    second = overview_svc.get_admin_overview_metrics(Mock(), totals={"users": 11})
    assert len(sys_calls) == 1
    assert second["totals"]["users"] == 11
    assert len(first["alerts"]) >= 4

    third = overview_svc.get_admin_overview_metrics(Mock(), totals={"users": 12}, force=True)
    assert len(sys_calls) == 2
    assert third["totals"]["users"] == 12


def test_admin_overview_console_users_page_auth_and_happy_path(monkeypatch):
    app = FastAPI()
    app.include_router(admin_router_mod.router)
    client = TestClient(app)

    # Non-admin denied
    def deny(_req):
        raise HTTPException(status_code=403, detail="Forbidden")

    monkeypatch.setattr(admin_router_mod, "require_admin", deny)
    assert client.get("/admin/overview").status_code == 403
    assert client.get("/admin/console").status_code == 403
    assert client.get("/admin/api/overview-metrics").status_code == 403
    assert client.get("/admin/api/users-page").status_code == 403

    # Admin allowed
    admin_user = {"id": 1, "username": "root", "role": "admin"}
    monkeypatch.setattr(admin_router_mod, "require_admin", lambda _req: admin_user)
    monkeypatch.setattr(admin_router_mod, "make_csrf_token", lambda _u: "tok")
    monkeypatch.setattr(admin_router_mod, "get_store", lambda: Mock())
    monkeypatch.setattr(
        admin_router_mod,
        "get_admin_dashboard_snapshot",
        lambda force=False: {"users": _sample_users(), "totals": {"users": 3}},
    )
    monkeypatch.setattr(
        admin_router_mod,
        "get_admin_overview_metrics",
        lambda store, totals=None, force=False: {"totals": totals or {}, "alerts": []},
    )

    page_res = client.get("/admin/api/users-page?page=1&per_page=10&filter=mac_saved")
    assert page_res.status_code == 200
    body = page_res.json()
    assert body["success"] is True
    assert [u["username"] for u in body["items"]] == ["alice"]

    ov_res = client.get("/admin/api/overview-metrics")
    assert ov_res.status_code == 200
    assert ov_res.json()["data"]["totals"]["users"] == 3


def test_mutating_admin_endpoints_enforce_csrf(monkeypatch):
    app = FastAPI()
    app.include_router(admin_router_mod.router)
    app.include_router(fw_ui_mod.router)
    client = TestClient(app, follow_redirects=False)

    admin_user = {"id": 1, "username": "root", "role": "admin"}
    monkeypatch.setattr(admin_router_mod, "require_admin", lambda _req: admin_user)
    monkeypatch.setattr(chat_mem_mod, "require_admin", lambda _req: admin_user)
    monkeypatch.setattr(fw_ui_mod, "require_admin", lambda _req: admin_user)

    def reject_csrf(_req, _tok, _user):
        raise HTTPException(status_code=403, detail="CSRF invalid")

    monkeypatch.setattr(admin_router_mod, "validate_csrf", reject_csrf)
    monkeypatch.setattr(chat_mem_mod, "validate_csrf", reject_csrf)
    monkeypatch.setattr(fw_ui_mod, "validate_csrf", reject_csrf)

    # Chat memory compact rejects missing/invalid CSRF
    assert client.post("/admin/api/chat-memory/compact?days=7").status_code == 403

    # Manual MQTT prune rejects invalid CSRF
    assert client.post("/admin/api/maintenance/prune-mqtt", data={"csrf_token": "bad"}).status_code == 403

    # All 6 previously unprotected firmware admin POST endpoints reject missing CSRF (422) or bad CSRF (403)
    assert client.post("/admin/firmware/preset-approvals/grant", data={"username": "a"}).status_code == 422
    assert client.post("/admin/firmware/preset-approvals/grant", data={"username": "a", "csrf_token": "bad"}).status_code == 403
    assert client.post("/admin/firmware/preset-approvals/revoke", data={"username": "a", "csrf_token": "bad"}).status_code == 403
    assert client.post("/admin/firmware/presets/save", data={"title": "x", "csrf_token": "bad"}).status_code == 403
    assert client.post("/admin/firmware/presets/p1/set-active-version", data={"version": "v1", "csrf_token": "bad"}).status_code == 403
    assert client.post("/admin/firmware/claim-codes/generate", data={"preset_id": "esp32s3_cam", "csrf_token": "bad"}).status_code == 403
    assert client.post("/admin/firmware/claim-codes/c1/delete", data={"csrf_token": "bad"}).status_code == 403


def test_admin_websocket_rejects_cross_origin(monkeypatch):
    app = FastAPI()
    app.include_router(admin_router_mod.router)
    client = TestClient(app)

    monkeypatch.setattr(admin_router_mod, "get_current_user", lambda _ws: {"id": 1, "role": "admin"})
    monkeypatch.setattr(
        admin_router_mod,
        "get_admin_dashboard_snapshot",
        lambda force=False: {"users": [], "active_streams": [], "total_active_streams": 0, "totals": {}},
    )

    try:
        with client.websocket_connect("/ws/admin/users", headers={"origin": "https://evil.example"}):
            raise AssertionError("Cross-origin WebSocket should have been rejected")
    except Exception:
        pass


def test_admin_frontend_security_and_nav_wiring():
    admin_html = Path("templates/admin.html").read_text(encoding="utf-8")
    assert 'href="/admin/console"' in admin_html
    assert 'id="adminLiveConsole"' not in admin_html
    assert "title.innerHTML = `Audit Riwayat:" not in admin_html
    assert "admin/_nav.html" not in admin_html

    base_html = Path("templates/base.html").read_text(encoding="utf-8")
    for href in (
        "/admin/overview",
        "/admin",
        "/admin/access-plus",
        "/admin/activity-monitor",
        "/admin/console",
        "/admin/mcp-monitor",
        "/admin/firmware/approvals",
        "/admin/announcement",
    ):
        assert f'href="{href}"' in base_html
    assert "admin-sidebar-group" in base_html

    admin_js = Path("xiaozhi/static/js/admin.js").read_text(encoding="utf-8")
    assert "CSRF_TOKEN" not in admin_js
    assert "safeHttpUrl" in admin_js
    assert "escapeHtml(userSetting.blocked_reason" in admin_js
    assert "escapeHtml(u.device_mac)" in admin_js
    assert "escapeHtml(s.title" in admin_js
    assert "initAdminSSE();\n        }, 150);" not in admin_js

    for tmpl in (
        "templates/admin/overview.html",
        "templates/admin/console.html",
        "templates/admin/activity_monitor.html",
        "templates/admin/access_plus.html",
        "templates/admin_mcp.html",
        "templates/admin/firmware_approvals.html",
    ):
        assert "admin/_nav.html" not in Path(tmpl).read_text(encoding="utf-8")

    ov_html = Path("templates/admin/overview.html").read_text(encoding="utf-8")
    assert "/static/css/admin_nav.css" in ov_html

    ov_js = Path("xiaozhi/static/js/admin_overview.js").read_text(encoding="utf-8")
    con_js = Path("xiaozhi/static/js/admin_console.js").read_text(encoding="utf-8")
    assert "esc(" in ov_js
    assert "esc(" in con_js
