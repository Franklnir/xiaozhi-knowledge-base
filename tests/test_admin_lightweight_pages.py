from pathlib import Path

from xiaozhi.routers.admin import _compact_activity_monitor_data, _filter_sort_slice_users


def test_filter_sort_slice_users_keeps_totals_and_caps_page():
    users = [
        {
            "id": i,
            "username": f"user_{i}",
            "email": f"u{i}@example.com",
            "device_mac": "AA:BB:CC:DD:EE:01" if i % 5 == 0 else "",
            "is_playing": i == 42,
            "mcp_status": {"connected": i % 3 == 0},
            "activity_today": {"has_activity": i % 2 == 0, "tools_count": i},
            "slots": [],
        }
        for i in range(1, 61)
    ]

    p1 = _filter_sort_slice_users(users, page=1, per_page=25, q="", filter_mode="all")
    assert p1["total"] == 60
    assert p1["total_pages"] == 3
    assert len(p1["items"]) == 25
    assert p1["start_idx"] == 1
    assert p1["end_idx"] == 25
    # Playing user stays on top
    assert p1["items"][0]["id"] == 42

    p3 = _filter_sort_slice_users(users, page=3, per_page=25, q="", filter_mode="all")
    assert len(p3["items"]) == 10
    assert p3["start_idx"] == 51
    assert p3["end_idx"] == 60

    mac_only = _filter_sort_slice_users(users, page=1, per_page=25, q="", filter_mode="mac_saved")
    assert mac_only["total"] == 12


def test_compact_activity_monitor_preserves_counts_and_caps_rows():
    raw = {
        "totals": {
            "total_music": 80,
            "total_tools": 120,
            "total_success": 190,
            "total_failed": 10,
            "active_users": 35,
            "weekly_total_tool_calls": 450,
        },
        "timeline": [
            {
                "id": f"tool_{i}",
                "category": "tool",
                "user_message": "x" * 500,
                "xiaozhi_answer": "y" * 500,
            }
            for i in range(200)
        ],
        "user_summaries": [{"owner_id": i, "username": f"u{i}"} for i in range(35)],
        "weekly_tools_ranking": [{"tool_name": "search_web", "total_calls": 100}],
    }
    compacted = _compact_activity_monitor_data(raw, display_limit=50, summary_limit=20)
    # Exact counts preserved
    assert compacted["totals"]["total_music"] == 80
    assert compacted["totals"]["total_tools"] == 120
    assert compacted["totals"]["total_activities"] == 200
    assert compacted["totals"]["displayed_activities"] == 50
    assert compacted["totals"]["timeline_truncated"] is True
    assert compacted["totals"]["user_summaries_total"] == 35
    assert compacted["totals"]["displayed_user_summaries"] == 20
    # Payload strictly capped & long previews truncated
    assert len(compacted["timeline"]) == 50
    assert len(compacted["user_summaries"]) == 20
    assert len(compacted["timeline"][0]["user_message"]) <= 281
    assert len(compacted["timeline"][0]["xiaozhi_answer"]) <= 281


def test_admin_sidebar_matches_regular_menu_font_size():
    base_html = Path("templates/base.html").read_text(encoding="utf-8")
    assert "padding: 10px 12px; font-size: 13px; font-weight: 650; text-transform: none;" in base_html
    assert ".admin-sidebar-sublink { padding: 9px 12px !important; font-size: 13px !important; font-weight: 650; }" in base_html


def test_admin_templates_default_lightweight():
    am_html = Path("templates/admin/activity_monitor.html").read_text(encoding="utf-8")
    assert 'id="autoRefreshToggle" checked' not in am_html
    assert "stopActivityPolling" in am_html
    assert 'id="limitInput"' in am_html

    admin_html = Path("templates/admin.html").read_text(encoding="utf-8")
    assert 'data-server-paged="1"' in admin_html
    assert "serverPaged: true" in admin_html

    ap_html = Path("templates/admin/access_plus.html").read_text(encoding="utf-8")
    assert "applyAccessFilter" in ap_html

    mcp_html = Path("templates/admin_mcp.html").read_text(encoding="utf-8")
    assert "setTimeout(() => location.reload(), 10000)" not in mcp_html
    assert "mcpAutoRefreshToggle" in mcp_html
    assert "_stopMcpRefresh" in mcp_html


def test_filter_paginate_mcp_connections_default_15():
    from xiaozhi.routers.admin import _filter_paginate_mcp_connections

    conns = [
        {
            "user_id": i,
            "username": f"u{i:02d}",
            "connected": i <= 5,
            "bridge_running": i == 6,
            "mcp_blocked": i % 4 == 0,
            "message": "Error timeout" if i in (7, 8) else ("OK" if i <= 5 else "Tidak aktif"),
            "request_id": f"req-{i}",
        }
        for i in range(1, 36)
    ]
    p1 = _filter_paginate_mcp_connections(conns, page=1, per_page=15, q="", status="all")
    assert p1["total"] == 35
    assert p1["total_pages"] == 3
    assert len(p1["items"]) == 15
    assert p1["start_idx"] == 1
    assert p1["end_idx"] == 15

    p3 = _filter_paginate_mcp_connections(conns, page=3, per_page=15, q="", status="all")
    assert len(p3["items"]) == 5

    err_only = _filter_paginate_mcp_connections(conns, page=1, per_page=15, q="", status="error")
    assert err_only["total"] == 2
    assert all("error" in c["message"].lower() for c in err_only["items"])

    blk_only = _filter_paginate_mcp_connections(conns, page=1, per_page=15, q="", status="blocked")
    assert blk_only["total"] == 8

