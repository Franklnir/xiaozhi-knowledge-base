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

    # DB must store SHA-256 hash only, never plaintext
    row = st._get_conn().execute(
        "SELECT token_hash, token_prefix FROM clova_mqtt_tokens WHERE id = ?",
        (created["id"],),
    ).fetchone()
    assert row["token_hash"] == hash_clova_mqtt_token(plain)
    assert row["token_hash"] != plain
    assert plain not in row["token_prefix"]

    # Owner 10 sees token metadata without hash/plaintext; Owner 20 sees nothing
    alice_tokens = st.list_clova_mqtt_tokens(10)
    assert len(alice_tokens) == 1
    assert "token_hash" not in alice_tokens[0]
    assert "plain_token" not in alice_tokens[0]
    assert st.list_clova_mqtt_tokens(20) == []

    # Verify works while active
    verified = st.verify_clova_mqtt_token(plain)
    assert verified is not None
    assert verified["owner_id"] == 10

    # Cross-owner revoke must fail
    assert st.revoke_clova_mqtt_token(20, created["id"]) is False
    assert st.verify_clova_mqtt_token(plain) is not None

    # Owner revoke succeeds and immediately invalidates verification
    assert st.revoke_clova_mqtt_token(10, created["id"]) is True
    assert st.verify_clova_mqtt_token(plain) is None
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
