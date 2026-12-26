"""Lightweight cached metrics & server-side pagination helpers for the Admin Control Center."""

from datetime import datetime, timedelta, timezone
import threading
import time
from typing import Any

import psutil

_WIB = timezone(timedelta(hours=7))
_OVERVIEW_CACHE_TTL_SEC = 60.0
_overview_lock = threading.Lock()
_overview_cache: dict[str, Any] = {"ts": 0.0, "data": None}


def invalidate_admin_overview_cache() -> None:
    with _overview_lock:
        _overview_cache["ts"] = 0.0
        _overview_cache["data"] = None


def _collect_system_metrics() -> dict[str, Any]:
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    cpu_pct = psutil.cpu_percent(interval=None)
    return {
        "cpu_pct": round(float(cpu_pct), 1),
        "ram_used_mb": round(mem.used / (1024 * 1024), 1),
        "ram_total_mb": round(mem.total / (1024 * 1024), 1),
        "ram_pct": round(float(mem.percent), 1),
        "disk_used_gb": round(disk.used / (1024 ** 3), 2),
        "disk_total_gb": round(disk.total / (1024 ** 3), 2),
        "disk_pct": round(float(disk.percent), 1),
    }


def _collect_db_metrics(store) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    db_info: dict[str, Any] = {
        "latency_ms": 0.0,
        "mqtt_events_rows": 0,
        "mqtt_events_size": "-",
        "chat_history_rows": 0,
        "chat_history_size": "-",
        "audio_queue_rows": 0,
    }
    daily_series: list[dict[str, Any]] = []
    top_tools: list[dict[str, Any]] = []

    if not hasattr(store, "_get_resource_conn"):
        return db_info, daily_series, top_tools

    now_wib = datetime.now(_WIB)
    end_wib = (now_wib.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    start_wib = end_wib - timedelta(days=7)
    start_utc = start_wib.astimezone(timezone.utc)
    end_utc = end_wib.astimezone(timezone.utc)

    day_map: dict[str, dict[str, Any]] = {}
    for offset in range(7):
        d = (start_wib + timedelta(days=offset)).strftime("%Y-%m-%d")
        day_map[d] = {
            "date": d,
            "label": (start_wib + timedelta(days=offset)).strftime("%d/%m"),
            "tool_calls": 0,
            "failed_calls": 0,
            "youtube_streams": 0,
        }

    t0 = time.perf_counter()
    with store._get_resource_conn(role="admin") as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            db_info["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)

            cur.execute(
                """
                SELECT
                    relname,
                    COALESCE(n_live_tup, 0) AS est_rows,
                    pg_size_pretty(pg_total_relation_size(relid)) AS total_size
                FROM pg_stat_user_tables
                WHERE relname IN ('mqtt_gateway_events', 'chat_history', 'audio_queue')
                """
            )
            for row in cur.fetchall():
                name = row.get("relname")
                if name == "mqtt_gateway_events":
                    db_info["mqtt_events_rows"] = int(row.get("est_rows") or 0)
                    db_info["mqtt_events_size"] = str(row.get("total_size") or "-")
                elif name == "chat_history":
                    db_info["chat_history_rows"] = int(row.get("est_rows") or 0)
                    db_info["chat_history_size"] = str(row.get("total_size") or "-")
                elif name == "audio_queue":
                    db_info["audio_queue_rows"] = int(row.get("est_rows") or 0)

            cur.execute(
                """
                SELECT
                    TO_CHAR(created_at AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM-DD') AS day_key,
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE response_payload->>'success' = 'false') AS failed
                FROM chat_history
                WHERE created_at >= %s AND created_at < %s
                  AND source = 'mcp_tool'
                GROUP BY day_key
                """,
                (start_utc, end_utc),
            )
            for row in cur.fetchall():
                bucket = day_map.get(str(row.get("day_key") or ""))
                if bucket:
                    bucket["tool_calls"] = int(row.get("total") or 0)
                    bucket["failed_calls"] = int(row.get("failed") or 0)

            cur.execute(
                """
                SELECT
                    TO_CHAR(created_at AT TIME ZONE 'Asia/Jakarta', 'YYYY-MM-DD') AS day_key,
                    COUNT(*) AS total
                FROM audio_queue
                WHERE created_at >= %s AND created_at < %s
                GROUP BY day_key
                """,
                (start_utc, end_utc),
            )
            for row in cur.fetchall():
                bucket = day_map.get(str(row.get("day_key") or ""))
                if bucket:
                    bucket["youtube_streams"] = int(row.get("total") or 0)

            cur.execute(
                """
                SELECT
                    tool_name,
                    COUNT(*) AS total,
                    COUNT(*) FILTER (WHERE response_payload->>'success' = 'false') AS failed
                FROM chat_history
                WHERE created_at >= %s AND created_at < %s
                  AND source = 'mcp_tool'
                  AND NULLIF(BTRIM(COALESCE(tool_name, '')), '') IS NOT NULL
                GROUP BY tool_name
                ORDER BY total DESC
                LIMIT 8
                """,
                (start_utc, end_utc),
            )
            for row in cur.fetchall():
                total = int(row.get("total") or 0)
                failed = int(row.get("failed") or 0)
                top_tools.append({
                    "tool_name": str(row.get("tool_name") or ""),
                    "total": total,
                    "failed": failed,
                    "fail_pct": round((100.0 * failed / total), 1) if total > 0 else 0.0,
                })

    daily_series = list(day_map.values())
    return db_info, daily_series, top_tools


def _build_alerts(sys_m: dict[str, Any], db_m: dict[str, Any], top_tools: list[dict[str, Any]]) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []
    if sys_m["disk_pct"] >= 75:
        alerts.append({
            "level": "danger" if sys_m["disk_pct"] >= 88 else "warn",
            "title": f"Disk VPS terpakai {sys_m['disk_pct']}%",
            "detail": f"{sys_m['disk_used_gb']} GB dari {sys_m['disk_total_gb']} GB digunakan.",
        })
    if sys_m["ram_pct"] >= 82:
        alerts.append({
            "level": "danger" if sys_m["ram_pct"] >= 92 else "warn",
            "title": f"RAM VPS tinggi ({sys_m['ram_pct']}%)",
            "detail": f"{sys_m['ram_used_mb']} MB dari {sys_m['ram_total_mb']} MB digunakan.",
        })
    if db_m["mqtt_events_rows"] >= 200_000:
        alerts.append({
            "level": "warn",
            "title": "Tabel mqtt_gateway_events masih besar",
            "detail": f"Estimasi {db_m['mqtt_events_rows']:,} baris ({db_m['mqtt_events_size']}). Pertimbangkan prune manual.",
        })
    for t in top_tools:
        if t["total"] >= 5 and t["fail_pct"] >= 50.0:
            alerts.append({
                "level": "warn",
                "title": f"Tool {t['tool_name']} sering gagal ({t['fail_pct']}%)",
                "detail": f"{t['failed']} dari {t['total']} panggilan dalam 7 hari terakhir gagal.",
            })
    return alerts[:8]


def get_admin_overview_metrics(
    store,
    *,
    totals: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Return cached (60s) lightweight metrics payload for the mini-Grafana Admin Overview."""
    now = time.monotonic()
    if not force:
        with _overview_lock:
            cached = _overview_cache.get("data")
            if cached is not None and (now - float(_overview_cache.get("ts") or 0.0)) < _OVERVIEW_CACHE_TTL_SEC:
                result = dict(cached)
                if totals is not None:
                    result["totals"] = totals
                return result

    sys_m = _collect_system_metrics()
    db_m, daily_series, top_tools = _collect_db_metrics(store)
    alerts = _build_alerts(sys_m, db_m, top_tools)
    payload = {
        "generated_at": datetime.now(_WIB).strftime("%Y-%m-%d %H:%M:%S WIB"),
        "cache_ttl_sec": int(_OVERVIEW_CACHE_TTL_SEC),
        "totals": totals or {},
        "system": sys_m,
        "database": db_m,
        "daily_series": daily_series,
        "top_tools": top_tools,
        "alerts": alerts,
    }
    with _overview_lock:
        _overview_cache["ts"] = time.monotonic()
        _overview_cache["data"] = payload
    return payload


def paginate_admin_users(
    users: list[dict[str, Any]],
    *,
    page: int = 1,
    per_page: int = 25,
    q: str = "",
    filter_mode: str = "all",
) -> dict[str, Any]:
    """Filter, sort, and paginate managed admin users safely on the server."""
    safe_per_page = max(10, min(int(per_page or 25), 100))
    needle = (q or "").strip().lower()
    mode = (filter_mode or "all").strip().lower()

    matched: list[dict[str, Any]] = []
    for u in users:
        act = u.get("activity_today") or {}
        mcp = u.get("mcp_status") or {}
        is_playing = bool(u.get("is_playing") or u.get("youtube_stream"))
        is_mcp = bool(mcp.get("connected"))
        has_mac = bool(u.get("device_mac"))
        has_act = bool(act.get("has_activity") or is_playing)
        has_stream = bool(act.get("has_stream") or is_playing)
        has_tools = bool(act.get("has_tools"))

        if mode == "active_today" and not has_act:
            continue
        if mode == "stream_youtube" and not has_stream:
            continue
        if mode == "tools_today" and not has_tools:
            continue
        if mode == "mac_saved" and not has_mac:
            continue
        if mode == "mcp_connected" and not is_mcp:
            continue
        if mode == "mcp_disconnected" and is_mcp:
            continue

        if needle:
            hay = f"{u.get('username', '')} {u.get('email', '')} {u.get('id', '')} {u.get('device_mac', '')}".lower()
            if needle not in hay:
                continue
        matched.append(u)

    if mode == "oldest":
        matched.sort(key=lambda u: int(u.get("id") or 0))
    elif mode == "newest":
        matched.sort(key=lambda u: int(u.get("id") or 0), reverse=True)
    else:
        matched.sort(
            key=lambda u: (
                0 if (u.get("is_playing") or u.get("youtube_stream")) else 1,
                0 if (u.get("activity_today") or {}).get("has_activity") else 1,
                0 if (u.get("mcp_status") or {}).get("connected") else 1,
                -int(u.get("id") or 0),
            )
        )

    total = len(matched)
    total_pages = max(1, (total + safe_per_page - 1) // safe_per_page)
    safe_page = max(1, min(int(page or 1), total_pages))
    start = (safe_page - 1) * safe_per_page
    end = start + safe_per_page

    items = []
    for u in matched[start:end]:
        act = u.get("activity_today") or {}
        mcp = u.get("mcp_status") or {}
        items.append({
            "id": u.get("id"),
            "username": u.get("username") or "",
            "email": u.get("email") or "",
            "device_mac": u.get("device_mac") or "",
            "device_name": u.get("device_name") or "",
            "is_playing": bool(u.get("is_playing") or u.get("youtube_stream")),
            "current_track": u.get("current_track") or "",
            "mcp_connected": bool(mcp.get("connected")),
            "usage": u.get("usage") or {},
            "limits": u.get("limits") or {},
            "features": u.get("features") or {},
            "activity_today": {
                "has_activity": bool(act.get("has_activity")),
                "tools_count": int(act.get("tools_count") or 0),
                "youtube_count": int(act.get("youtube_count") or 0),
                "last_activity_time": act.get("last_activity_time") or "",
            },
        })

    return {
        "items": items,
        "page": safe_page,
        "per_page": safe_per_page,
        "total": total,
        "total_pages": total_pages,
    }
