"""Tests for Clova ON+ SHA-256 MQTT token storage, tenant isolation, and templates."""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from xiaozhi.database.clova_tokens import hash_clova_mqtt_token
from xiaozhi.database.sqlite_store import SQLiteStore


def _make_store(tmp_path: Path) -> SQLiteStore:
    db_file = tmp_path / "test_clova.db"
    st = SQLiteStore(db_path=str(db_file))
    conn = st._get_conn()
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) VALUES (10, 'alice', 'x', 'user', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO users (id, username, password_hash, role, created_at) VALUES (20, 'bob', 'x', 'user', '2026-01-01')"
    )
    conn.commit()
    return st


def test_clova_mqtt_token_hashed_storage_and_isolation(tmp_path):
    st = _make_store(tmp_path)

    created = st.create_clova_mqtt_token(
        owner_id=10,
        label="Clova Kamar",
        mac="c0:84:7d:00:c8:20",
        cloud_base_url="https://xiaozhiscig.biz.id",
    )
    plain = created["plain_token"]
    assert plain.startswith("clv_live_")
    assert created["mqtt_url"] == f"wss://xiaozhiscig.biz.id/ws/device/clova?token={plain}"
    assert created["topic_prefix"] == "clova/10/c0847d00c820"

    # DB must store SHA-256 hash + encrypted copy only, never plaintext
    row = st._get_conn().execute(
        "SELECT token_hash, token_prefix, token_encrypted FROM clova_mqtt_tokens WHERE id = ?",
        (created["id"],),
    ).fetchone()
    assert row["token_hash"] == hash_clova_mqtt_token(plain)
    assert row["token_hash"] != plain
    assert plain not in row["token_prefix"]
    assert row["token_encrypted"]
    assert plain not in row["token_encrypted"]

    # Owner 10 sees token metadata without hash/plaintext/ciphertext; Owner 20 sees nothing
    alice_tokens = st.list_clova_mqtt_tokens(10)
    assert len(alice_tokens) == 1
    assert alice_tokens[0]["can_reveal"] is True
    assert "token_hash" not in alice_tokens[0]
    assert "token_encrypted" not in alice_tokens[0]
    assert "plain_token" not in alice_tokens[0]
    assert st.list_clova_mqtt_tokens(20) == []

    # Owner 10 can securely reveal link while active; Owner 20 (IDOR/BOLA) gets None
    revealed = st.reveal_clova_mqtt_token(10, created["id"], cloud_base_url="https://xiaozhiscig.biz.id")
    assert revealed is not None
    assert revealed["mqtt_url"] == f"wss://xiaozhiscig.biz.id/ws/device/clova?token={plain}"
    assert st.reveal_clova_mqtt_token(20, created["id"], cloud_base_url="https://xiaozhiscig.biz.id") is None

    # Verify works while active
    verified = st.verify_clova_mqtt_token(plain)
    assert verified is not None
    assert verified["owner_id"] == 10

    # Cross-owner revoke must fail
    assert st.revoke_clova_mqtt_token(20, created["id"]) is False
    assert st.verify_clova_mqtt_token(plain) is not None

    # Owner revoke succeeds, immediately invalidates verification, and wipes encrypted copy
    assert st.revoke_clova_mqtt_token(10, created["id"]) is True
    assert st.verify_clova_mqtt_token(plain) is None
    assert st.reveal_clova_mqtt_token(10, created["id"]) is None
    assert st.count_active_clova_mqtt_tokens(10) == 0

    # Rename & permanent delete with tenant isolation
    assert st.rename_clova_mqtt_token(20, created["id"], "Hijacked") is False
    assert st.rename_clova_mqtt_token(10, created["id"], "Clova Ruang Tamu") is True
    assert st.list_clova_mqtt_tokens(10)[0]["label"] == "Clova Ruang Tamu"
    assert st.delete_clova_mqtt_token(20, created["id"]) is None
    deleted = st.delete_clova_mqtt_token(10, created["id"])
    assert deleted is not None and deleted["id"] == created["id"]
    assert st.list_clova_mqtt_tokens(10) == []


def test_clova_templates_and_sidebar_device_position():
    tpl_dir = Path(__file__).resolve().parent.parent / "templates"
    env = Environment(loader=FileSystemLoader(str(tpl_dir)))
    env.parse((tpl_dir / "base.html").read_text(encoding="utf-8"))
    env.parse((tpl_dir / "clova.html").read_text(encoding="utf-8"))

    base_html = (tpl_dir / "base.html").read_text(encoding="utf-8")
    profil_idx = base_html.index("Profil Saya")
    device_idx = base_html.index('<div class="app-sidebar-section">Device</div>')
    clova_idx = base_html.index('href="/clova"')
    mobile_idx = base_html.index('<div class="app-sidebar-section">Aplikasi Mobile</div>')
    assert profil_idx < device_idx < clova_idx < mobile_idx


def test_clova_active_mcp_mac_sync_ignores_disconnected_history(monkeypatch):
    from xiaozhi.routers import clova as clova_router

    # 1. Disconnected slot with DIFFERENT MAC must be IGNORED (not treated as mismatch)
    monkeypatch.setattr(
        clova_router,
        "mcp_slots_payload",
        lambda owner_id, st: {
            "slots": [
                {"slot": 1, "label": "Old Slot", "connected": False, "board_mac": "AA:BB:CC:DD:EE:FF"},
            ]
        },
    )
    res_hist = clova_router._compute_mcp_mac_sync(10, [{"mac": "C0:84:7D:00:C8:20"}], store=object())
    assert res_hist["status"] == "no_active_mcp"
    assert res_hist["warning"] == ""

    # 2. Active CONNECTED slot with DIFFERENT MAC must trigger mismatch warning
    monkeypatch.setattr(
        clova_router,
        "mcp_slots_payload",
        lambda owner_id, st: {
            "slots": [
                {"slot": 1, "label": "Other Board", "connected": True, "board_mac": "AA:BB:CC:DD:EE:FF"},
            ]
        },
    )
    res_mis = clova_router._compute_mcp_mac_sync(10, [{"mac": "C0:84:7D:00:C8:20"}], store=object())
    assert res_mis["status"] == "mismatch"
    assert "berbeda dengan MCP" in res_mis["warning"]

    # 3. Active CONNECTED slot with MATCHING MAC -> synced
    monkeypatch.setattr(
        clova_router,
        "mcp_slots_payload",
        lambda owner_id, st: {
            "slots": [
                {"slot": 1, "label": "Clova Board", "connected": True, "board_mac": "C0:84:7D:00:C8:20"},
            ]
        },
    )
    res_ok = clova_router._compute_mcp_mac_sync(10, [{"mac": "c0:84:7d:00:c8:20"}], store=object())
    assert res_ok["status"] == "synced"
    assert res_ok["warning"] == ""


def test_clova_direct_playlist_repeat_clamp_and_filter():
    from xiaozhi.routers import clova as clova_router

    assert clova_router._clamp_clova_repeat(0) == 1
    assert clova_router._clamp_clova_repeat(-5) == 1
    assert clova_router._clamp_clova_repeat(3) == 3
    assert clova_router._clamp_clova_repeat(99) == 10

    class DummyStore:
        def get_user_playlist(self, owner_id):
            return [
                {"id": 1, "track_number": 1, "video_id": "abc12345678", "title": "Lagu A", "is_active": True},
                {"id": 2, "track_number": 2, "video_id": "radio:prambors", "title": "Radio", "is_active": True},
                {"id": 3, "track_number": 3, "video_id": "xyz98765432", "title": "Nonaktif", "is_active": False},
            ]

    tracks = clova_router._load_clova_direct_playlist_tracks(10, store=DummyStore())
    assert len(tracks) == 1
    assert tracks[0]["video_id"] == "abc12345678"


def test_clova_alarm_presets_synthesis_and_mp3(monkeypatch):
    import shutil
    import subprocess
    from xiaozhi.services import clova_alarm_service as svc

    assert len(svc.CLOVA_ALARM_PRESETS) == 6
    expected_ids = [
        "classic_bell",
        "digital_beep",
        "morning_chime",
        "siren_alert",
        "doorbell_dingdong",
        "mosque_chime",
    ]
    assert [p["id"] for p in svc.CLOVA_ALARM_PRESETS] == expected_ids

    for pid in expected_ids:
        meta = svc.get_clova_alarm_preset(pid)
        assert meta is not None
        pcm = svc.synthesize_alarm_pcm(pid, sample_rate=8000)
        assert len(pcm) > 0

    svc._ALARM_MP3_CACHE.clear()
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)

    def _fake_run(cmd, input=None, capture_output=False, check=False, timeout=None):
        assert "-f" in cmd and "mp3" in cmd
        assert input and len(input) > 100
        return subprocess.CompletedProcess(cmd, 0, stdout=b"ID3\x03\x00fake-mp3-data", stderr=b"")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    mp3 = svc.get_clova_alarm_mp3("classic_bell")
    assert mp3.startswith(b"ID3")
    # Cached hit on second call
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should use cache")))
    assert svc.get_clova_alarm_mp3("classic_bell") == mp3
    svc._ALARM_MP3_CACHE.clear()


def test_clova_alarm_routes_and_direct_default_ui(monkeypatch):
    import asyncio
    import json
    from starlette.requests import Request
    from xiaozhi.routers import clova as clova_router
    from xiaozhi.services import clova_alarm_service as svc
    from xiaozhi.mcp import clova_tools

    # 1. Alarm MP3 route: 404 for unknown, 200 audio/mpeg for valid
    req = Request({"type": "http", "method": "GET", "path": "/api/clova/alarm/nope.mp3", "headers": []})
    resp_404 = asyncio.run(clova_router.api_clova_alarm_mp3("nope", req))
    assert resp_404.status_code == 404

    monkeypatch.setattr(svc, "get_clova_alarm_mp3", lambda pid: b"ID3fake")
    monkeypatch.setattr(clova_router, "get_clova_alarm_mp3", lambda pid: b"ID3fake")
    req_ok = Request({"type": "http", "method": "GET", "path": "/api/clova/alarm/classic_bell.mp3", "headers": []})
    resp_ok = asyncio.run(clova_router.api_clova_alarm_mp3("classic_bell", req_ok))
    assert resp_ok.status_code == 200
    assert resp_ok.media_type == "audio/mpeg"
    assert resp_ok.body == b"ID3fake"

    # 2. Alarm play route: validates preset & dispatches alarm_play
    async def _make_post_request(body_dict):
        raw = json.dumps(body_dict).encode("utf-8")
        sent = False

        async def _recv():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return Request({"type": "http", "method": "POST", "path": "/api/clova/alarm/play", "headers": []}, _recv)

    monkeypatch.setattr(clova_router, "require_user", lambda r: {"id": 10, "username": "alice"})
    dispatched = []
    monkeypatch.setattr(
        clova_router,
        "_gateway_send_clova_payload",
        lambda owner_id, payload, request_id="": (
            dispatched.append((owner_id, payload)) or {"success": True, "mac": "C0:84:7D:00:C8:20", "transport": "wss"}
        ),
    )

    bad_req = asyncio.run(_make_post_request({"preset": "nonexistent"}))
    bad_resp = asyncio.run(clova_router.api_clova_alarm_play(bad_req))
    assert bad_resp.status_code == 400

    good_req = asyncio.run(_make_post_request({"preset": "morning_chime"}))
    good_resp = asyncio.run(clova_router.api_clova_alarm_play(good_req))
    assert good_resp.status_code == 200
    assert len(dispatched) == 1
    assert dispatched[0][0] == 10
    assert dispatched[0][1]["action"] == "alarm_play"
    assert dispatched[0][1]["preset"] == "morning_chime"

    # 3. MCP _handle_info_clova defaults audio_mode to 'clova' and reads firmware_version + log evidence
    monkeypatch.setattr(
        clova_tools,
        "_gateway_get_clova_status",
        lambda owner_id: {
            "count": 1,
            "devices": [{"mac": "C0:84:7D:00:C8:20", "online": True, "audio_mode": "", "fw_version": "1.6.6"}],
        },
    )
    monkeypatch.setattr(
        clova_tools,
        "_gateway_get_clova_logs",
        lambda owner_id, mac="": {
            "device_logs": [{"message": "[VERSION-VERIFY] clova-agent v1.6.6 aktif (bin=/usr/local/bin/clova-agent)"}],
            "control_logs": [],
        },
    )
    info_res = clova_tools._handle_info_clova(10, lambda *a, **kw: None)
    assert info_res["success"] is True
    assert info_res["audio_mode"] == "clova"
    assert info_res["playback_source"] == "clova_direct"
    assert info_res["firmware_version"] == "1.6.6"
    assert "v1.6.6" in info_res["firmware_log_evidence"]
    assert "v1.6.6" in info_res["message"]

    # 4. Template defaults to Via Clova (Direct) and renders all 6 alarm presets
    env = Environment(loader=FileSystemLoader(str(Path("templates"))))
    env.policies["json.dumps_kwargs"] = {"default": str}
    rendered = env.get_template("clova.html").render(
        user={"username": "alice", "role": "user"},
        page="clova",
        active_page="clova",
        title="Clova ON+",
        request_id="req-test",
        csrf_token="test-csrf",
        sse_stream_token="",
        cloud_server_url="https://xiaozhiscig.biz.id",
        clova_devices=[],
        clova_unclaimed=[],
        clova_playlist_states={},
        clova_mcp_sync={},
        clova_mqtt_tokens=[],
        clova_max_tokens=3,
        clova_alarm_presets=list(svc.CLOVA_ALARM_PRESETS),
        gateway_error="",
    )
    assert "MODE: VIA CLOVA" in rendered
    assert "Mode: Clova (Direct)" in rendered
    assert "clovaAlarmOverlay" in rendered
    assert "openClovaAlarmOverlay()" in rendered
    assert "clovaAlarmCard" in rendered
    assert "clova-card-alarm" in rendered
    assert "clovaAlarmSlotsGrid" in rendered
    assert "alarmEditDuration" in rendered
    for p in svc.CLOVA_ALARM_PRESETS:
        assert f"selectAlarmEditorPreset('{p['id']}')" in rendered


def test_clova_hybrid_alarm_6_slots_conflict_and_routes(tmp_path, monkeypatch):
    import asyncio
    import json
    import pytest
    from starlette.requests import Request
    from xiaozhi.database.clova_alarms import ClovaAlarmConflictError
    from xiaozhi.routers import clova as clova_router

    st = _make_store(tmp_path)

    # 1. Fresh user gets 6 default disabled slots
    alice_slots = st.list_clova_alarm_schedules(10)
    assert len(alice_slots) == 6
    assert all(not s["enabled"] for s in alice_slots)

    # 2. Save active Slot 1 on Monday & Tuesday 07:05 (duration 180s)
    saved = st.save_clova_alarm_slot(
        10,
        1,
        {
            "enabled": True,
            "label": "Bangun Pagi",
            "days": ["mon", "tue"],
            "time_hhmm": "07:05",
            "preset_id": "morning_chime",
            "duration_sec": 180,
        },
    )
    assert saved[0]["enabled"] is True
    assert saved[0]["time_hhmm"] == "07:05"
    assert saved[0]["days"] == ["mon", "tue"]
    assert saved[0]["duration_sec"] == 180

    # 3. Conflict ONLY when day AND exact time_hhmm overlap; different time on same day MUST succeed!
    with pytest.raises(ClovaAlarmConflictError):
        st.save_clova_alarm_slot(
            10,
            2,
            {
                "enabled": True,
                "label": "Bentrok Persis",
                "days": ["tue", "wed"],
                "time_hhmm": "07:05",
                "preset_id": "classic_bell",
                "duration_sec": 60,
            },
        )

    # 4. Same overlapping days ('mon', 'tue') at a DIFFERENT time ('08:00') MUST succeed!
    st.save_clova_alarm_slot(
        10,
        2,
        {
            "enabled": True,
            "label": "Selasa Siang",
            "days": ["mon", "tue", "wed", "fri"],
            "time_hhmm": "08:00",
            "preset_id": "digital_beep",
            "duration_sec": 300,
        },
    )

    # 5. Reject invalid duration > 300s (max 5 minutes) and invalid time
    with pytest.raises(ValueError):
        st.save_clova_alarm_slot(
            10,
            3,
            {"enabled": True, "days": ["thu"], "time_hhmm": "07:00", "preset_id": "classic_bell", "duration_sec": 301},
        )
    with pytest.raises(ValueError):
        st.save_clova_alarm_slot(
            10,
            3,
            {"enabled": True, "days": ["thu"], "time_hhmm": "25:99", "preset_id": "classic_bell", "duration_sec": 60},
        )

    # 6. Tenant isolation: Bob (20) can still activate Monday on Slot 1 independently
    bob_slots = st.save_clova_alarm_slot(
        20,
        1,
        {"enabled": True, "days": ["mon"], "time_hhmm": "09:00", "preset_id": "siren_alert", "duration_sec": 45},
    )
    assert bob_slots[0]["enabled"] is True
    assert st.list_clova_alarm_schedules(10)[0]["time_hhmm"] == "07:05"

    # 7. Router API GET /api/clova/alarms & PUT /api/clova/alarms/{slot_no} (409 & 200 + WSS sync)
    monkeypatch.setattr(clova_router, "get_store", lambda: st)
    monkeypatch.setattr(clova_router, "require_user", lambda r: {"id": 10, "username": "alice"})
    synced_calls = []
    monkeypatch.setattr(
        clova_router,
        "_gateway_sync_clova_alarms",
        lambda oid, alarms, mac="", request_id="": (
            synced_calls.append((oid, len(alarms), mac)) or {"success": True, "synced_devices": 1}
        ),
    )

    list_req = Request({"type": "http", "method": "GET", "path": "/api/clova/alarms", "query_string": b"", "headers": []})
    list_resp = asyncio.run(clova_router.api_clova_alarms_list(list_req))
    assert list_resp.status_code == 200
    list_data = json.loads(list_resp.body)
    assert list_data["max_slots"] == 6
    assert list_data["max_duration_sec"] == 300
    assert len(list_data["alarms"]) == 6

    async def _make_put_req(body_dict):
        raw = json.dumps(body_dict).encode("utf-8")
        sent = False

        async def _recv():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return Request({"type": "http", "method": "PUT", "path": "/api/clova/alarms/4", "headers": []}, _recv)

    # Conflict PUT -> 409 (exact same day + time_hhmm as Slot 1)
    put_conflict = asyncio.run(
        clova_router.api_clova_alarm_save(
            4,
            asyncio.run(_make_put_req({
                "enabled": True,
                "label": "Overlap",
                "days": ["mon"],
                "time_hhmm": "07:05",
                "preset_id": "classic_bell",
                "duration_sec": 60,
            })),
        )
    )
    assert put_conflict.status_code == 409

    # Valid PUT -> 200 on overlapping day ('mon') with different time ('10:00') and calls gateway sync
    put_ok = asyncio.run(
        clova_router.api_clova_alarm_save(
            4,
            asyncio.run(_make_put_req({
                "enabled": True,
                "label": "Senin Pagi Siang",
                "days": ["mon", "sat"],
                "time_hhmm": "10:00",
                "preset_id": "mosque_chime",
                "duration_sec": 120,
            })),
        )
    )
    assert put_ok.status_code == 200
    put_data = json.loads(put_ok.body)
    assert put_data["synced"] is True
    assert len(synced_calls) == 1
    assert synced_calls[0] == (10, 6, "")


def test_clova_voice_alarm_strict_per_device_and_slot_isolation(tmp_path, monkeypatch):
    from xiaozhi.mcp import clova_tools
    from xiaozhi.mcp.context import mcp_active_mac_ctx, mcp_active_slot_ctx

    st = _make_store(tmp_path)
    clova_a = "C0:84:7D:00:C8:20"
    clova_b = "C0:84:7D:00:C8:21"
    esp32_mac = "C4:9E:7E:3A:30:B4"

    # Two Clova devices under same owner_id=10 have completely isolated 6-slot schedules
    st.save_clova_alarm_slot(
        10,
        1,
        {"enabled": True, "label": "Kamar A", "days": ["mon"], "time_hhmm": "07:00", "preset_id": "classic_bell", "duration_sec": 60},
        mac=clova_a,
    )
    # Clova B CAN use the exact same Slot 1 Monday 07:00 independently
    b_slots = st.save_clova_alarm_slot(
        10,
        1,
        {"enabled": True, "label": "Kamar B", "days": ["mon"], "time_hhmm": "07:00", "preset_id": "siren_alert", "duration_sec": 90},
        mac=clova_b,
    )
    assert b_slots[0]["label"] == "Kamar B"
    assert st.list_clova_alarm_schedules(10, mac=clova_a)[0]["label"] == "Kamar A"

    monkeypatch.setattr(
        clova_tools,
        "_gateway_get_clova_status",
        lambda owner_id: {
            "count": 2,
            "devices": [
                {"mac": clova_a, "online": True},
                {"mac": clova_b, "online": True},
            ],
        },
    )
    synced = []
    monkeypatch.setattr(
        clova_tools,
        "_gateway_sync_clova_alarms",
        lambda oid, alarms, mac="", request_id="": (synced.append((oid, mac, len(alarms))) or {"success": True, "synced_devices": 1}),
    )

    # 1. Unbound slot (empty MAC) -> DENIED
    t_slot = mcp_active_slot_ctx.set(2)
    t_mac = mcp_active_mac_ctx.set("")
    try:
        res_unbound = clova_tools._handle_clova_alarm_mcp(10, st, "set", "slot=1, time=05:00, days=tiap hari", lambda *a, **kw: None)
        assert res_unbound["success"] is False and res_unbound["denied"] is True
    finally:
        mcp_active_mac_ctx.reset(t_mac)
        mcp_active_slot_ctx.reset(t_slot)

    # 2. ESP32 slot (MAC C4:9E:7E:3A:30:B4) -> DENIED from modifying any Clova alarm
    t_slot = mcp_active_slot_ctx.set(2)
    t_mac = mcp_active_mac_ctx.set(esp32_mac)
    try:
        res_esp = clova_tools._handle_clova_alarm_mcp(10, st, "set", "slot=2, time=05:00", lambda *a, **kw: None)
        assert res_esp["success"] is False and res_esp["denied"] is True
    finally:
        mcp_active_mac_ctx.reset(t_mac)
        mcp_active_slot_ctx.reset(t_slot)

    # 3. Clova A (Slot 1, MAC clova_a) sets Slot 2 via voice -> ONLY modifies & syncs clova_a (even if opts tries mac=clova_b!)
    t_slot = mcp_active_slot_ctx.set(1)
    t_mac = mcp_active_mac_ctx.set(clova_a)
    try:
        res_a = clova_tools._handle_clova_alarm_mcp(
            10,
            st,
            "set",
            f"slot=2, time=05:00, days=tiap hari, preset=melodi pagi, mac={clova_b}",
            lambda *a, **kw: None,
        )
        assert res_a["success"] is True
        assert res_a["mac"] == clova_a
        assert res_a["slot"]["time_hhmm"] == "05:00"
        assert res_a["slot"]["preset_id"] == "morning_chime"
        assert len(res_a["slot"]["days"]) == 7
        assert synced == [(10, clova_a, 6)]
        # Clova B's Slot 2 must remain untouched (OFF)
        assert st.list_clova_alarm_schedules(10, mac=clova_b)[1]["enabled"] is False
    finally:
        mcp_active_mac_ctx.reset(t_mac)
        mcp_active_slot_ctx.reset(t_slot)





