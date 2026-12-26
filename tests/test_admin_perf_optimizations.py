from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

from xiaozhi.routers.admin import build_compact_admin_payload
from xiaozhi.services.db_maintenance import prune_old_mqtt_events


def test_build_compact_admin_payload_keeps_only_active_and_connected_users():
    snapshot = {
        "totals": {"users": 3, "mac_saved": 2, "youtube_active": 1},
        "active_streams": [{"session_id": "s1", "user_id": 1, "title": "Song"}],
        "total_active_streams": 1,
        "users": [
            {
                "id": 1,
                "username": "playing_user",
                "email": "p@example.com",
                "device_mac": "AA:BB",
                "is_playing": True,
                "current_track": "Song",
                "mcp_status": {"connected": False},
                "activity_today": {"has_activity": True, "has_stream": True, "tools_count": 0},
                "extra_heavy_field": "x" * 500,
            },
            {
                "id": 2,
                "username": "connected_user",
                "device_mac": "CC:DD",
                "is_playing": False,
                "mcp_status": {"connected": True},
                "activity_today": {"has_activity": False},
            },
            {
                "id": 3,
                "username": "idle_user",
                "device_mac": "",
                "is_playing": False,
                "mcp_status": {"connected": False},
                "activity_today": {"has_activity": False},
            },
        ],
    }
    compact = build_compact_admin_payload(snapshot)
    assert compact["compact"] is True
    assert compact["totals"]["mac_saved"] == 2
    assert [u["id"] for u in compact["users"]] == [1, 2]
    assert "extra_heavy_field" not in compact["users"][0]


def test_prune_old_mqtt_events_batches_and_stops_when_drained():
    rowcounts = iter([5000, 1200])
    cur = Mock()
    conn = Mock()

    def execute(sql, params):
        assert "mqtt_gateway_events" in sql
        assert params[0] == 7
        assert params[1] == 5000
        cur.rowcount = next(rowcounts)

    cur.execute.side_effect = execute

    @contextmanager
    def cur_ctx():
        yield cur

    conn.cursor.side_effect = cur_ctx

    @contextmanager
    def conn_ctx(role="admin"):
        yield conn

    store = Mock()
    store._get_resource_conn.side_effect = conn_ctx
    deleted = prune_old_mqtt_events(store, retention_days=7, batch_size=5000, max_batches=5)
    assert deleted == 6200
    assert cur.execute.call_count == 2
    assert conn.commit.call_count == 2


def test_admin_static_extraction_and_listen_loop_fixes():
    admin_html = Path("templates/admin.html").read_text(encoding="utf-8")
    assert "/static/css/admin.css" in admin_html
    assert "/static/js/admin.js" in admin_html
    assert "backdrop-filter" not in admin_html

    admin_js = Path("xiaozhi/static/js/admin.js").read_text(encoding="utf-8")
    assert "/admin/api/users-data?compact=1" in admin_js
    assert "totals.mac_saved" in admin_js

    css = Path("xiaozhi/static/css/admin.css").read_text(encoding="utf-8")
    assert ".admin-user-table" in css

    pg_conv = Path("xiaozhi/database/postgres_conversation.py").read_text(encoding="utf-8")
    assert "WHERE created_at >= %s AND created_at < %s" in pg_conv
    assert "DATE(aq.created_at AT TIME ZONE" not in pg_conv
    assert "DATE(ch.created_at AT TIME ZONE" not in pg_conv

    from xiaozhi.database.postgres_conversation import _wib_date_bounds_utc
    start_utc, end_utc = _wib_date_bounds_utc("2026-12-26", days=1)
    assert start_utc.isoformat() == "2026-12-25T17:00:00+00:00"
    assert end_utc.isoformat() == "2026-12-26T17:00:00+00:00"

    admin_py = Path("xiaozhi/routers/admin.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(\n        store.get_daily_activity_monitor" in admin_py
    assert "await asyncio.to_thread(store.list_access_plus_overview)" in admin_py

    chat_svc = Path("xiaozhi/services/community_chat_service.py").read_text(encoding="utf-8")
    assert "conn.notifies(timeout=30)" in chat_svc
    assert "while True:\n                        for notify in conn.notifies(timeout=30):" in chat_svc

    mig = Path("migrations/versions/0025_admin_perf_indexes.py").read_text(encoding="utf-8")
    assert 'down_revision = "0024_clova_alarm_per_device_mac"' in mig
    assert "idx_chat_history_created_at" in mig
    assert "idx_audio_queue_created_at" in mig
