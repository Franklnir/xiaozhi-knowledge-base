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


