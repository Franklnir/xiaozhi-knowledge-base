import os
import unittest
import uuid
import pytest
from xiaozhi.database.sqlite_store import SQLiteStore
from xiaozhi.services.preset_approval_service import generate_claim_code, redeem_claim_code


def test_youtube_trial_full_workflow(tmp_path, monkeypatch):
    """
    Test 6-step workflow for Trial YouTube Music:
    1. Generator: generate trial code with quota 3
    2. Claim: redeem code on test user, verify is_trial=True, max=3, used=0, youtube_music=True
    3. Playback 1 & 2: play 2 times, counter reaches 2/3
    4. Playback 3 & 4 (Exhaustion):
       - 3rd play reaches 3/3 and auto-disables youtube_music_enabled = False
       - 4th play is rejected with trial expired message
    5. Admin Unlock: unlock trial user -> permanently active regular user
    """
    db_file = tmp_path / "test_trial.db"
    store = SQLiteStore(str(db_file))

    # Monkeypatch get_store to return our test store
    monkeypatch.setattr("xiaozhi.dependencies.get_store", lambda: store)

    # Setup test users
    admin_user = store.create_user("admin_trial", "AdminPass123!")
    test_user = store.create_user("user_trial_test", "UserPass123!")
    user_id = test_user["id"]

    # ── STEP 1: Uji Generator ───────────────────────────────────────────
    code_rec = generate_claim_code(
        preset_id="trial_youtube",
        note="Order #TrialTest",
        admin_user=admin_user,
        license_type="trial_youtube",
        trial_plays_max=3,
    )
    assert code_rec is not None
    assert code_rec["code"].startswith("XZ-TRIAL-")
    assert code_rec["license_type"] == "trial_youtube"
    assert code_rec["trial_plays_max"] == 3
    assert code_rec["is_used"] is False

    # ── STEP 2: Uji Klaim ───────────────────────────────────────────────
    claim_res = redeem_claim_code(code_rec["code"], test_user, request_id="req_test_claim_01")
    assert claim_res["success"] is True
    assert claim_res["license_type"] == "trial_youtube"
    assert claim_res["trial_plays_max"] == 3

    # Verify database feature settings
    features = store.get_user_features(user_id)
    assert features["is_trial"] is True
    assert features["trial_plays_max"] == 3
    assert features["trial_plays_used"] == 0
    assert features["youtube_music"] is True

    # Attempt to reclaim same code must be rejected
    second_claim = redeem_claim_code(code_rec["code"], test_user, request_id="req_test_claim_02")
    assert second_claim["success"] is False
    assert second_claim["error_code"] == "CODE_ALREADY_USED"

    # ── STEP 3: Uji Pemutaran 1 & 2 ─────────────────────────────────────
    play_1 = store.consume_trial_playback(user_id)
    assert play_1["allowed"] is True
    assert play_1["is_trial"] is True
    assert play_1["used"] == 1
    assert play_1["max"] == 3
    assert store.get_user_features(user_id)["youtube_music"] is True

    play_2 = store.consume_trial_playback(user_id)
    assert play_2["allowed"] is True
    assert play_2["is_trial"] is True
    assert play_2["used"] == 2
    assert play_2["max"] == 3
    assert store.get_user_features(user_id)["youtube_music"] is True

    # ── STEP 4: Uji Batas Habis (Lagu 3 & 4) ─────────────────────────────
    # Lagu ke-3 diputar -> counter 3/3, auto-disables youtube_music
    play_3 = store.consume_trial_playback(user_id)
    assert play_3["allowed"] is True
    assert play_3["used"] == 3
    assert play_3["exhausted"] is True

    # Check that database has youtube_music_enabled = False
    features_after_3 = store.get_user_features(user_id)
    assert features_after_3["youtube_music"] is False
    assert features_after_3["trial_plays_used"] == 3

    # Lagu ke-4 diputar -> langsung ditolak
    play_4 = store.consume_trial_playback(user_id)
    assert play_4["allowed"] is False
    assert play_4["is_trial"] is True
    assert play_4["reason"] == "trial_expired"
    assert "hubungi admin" in play_4["message"].lower()

    # ── STEP 5: Uji Tombol Admin Buka Trial ─────────────────────────────
    # Regular non-trial user check
    regular_user = store.create_user("regular_user", "RegularPass123!")
    reg_features = store.get_user_features(regular_user["id"])
    assert reg_features["is_trial"] is False

    # Unlock trial for our trial user
    unlocked = store.unlock_trial_user(user_id, admin_id=admin_user["id"])
    assert unlocked is True

    # Verify user is now regular and youtube is permanently enabled
    features_unlocked = store.get_user_features(user_id)
    assert features_unlocked["is_trial"] is False
    assert features_unlocked["youtube_music"] is True

    # Playback should now succeed freely without trial restrictions
    play_unlocked = store.consume_trial_playback(user_id)
    assert play_unlocked["allowed"] is True
    assert play_unlocked["is_trial"] is False


def test_admin_router_endpoints_secrets_integration(tmp_path, monkeypatch):
    """
    Verify that admin routers (claim code generation & unlock trial) do not crash
    with NameError: name 'secrets' is not defined.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from xiaozhi.routers.admin_firmware_ui import router as admin_firmware_router
    from xiaozhi.routers.admin import router as admin_router
    import xiaozhi.dependencies as deps

    db_file = tmp_path / "test_admin_router.db"
    store = SQLiteStore(str(db_file))
    admin_user = store.create_user("admin_test", "AdminPass123!")
    admin_user["role"] = "admin"
    trial_user = store.create_user("trial_target", "TargetPass123!")
    store.set_trial_settings(trial_user["id"], 5)

    monkeypatch.setattr(deps, "get_store", lambda: store)
    monkeypatch.setattr("xiaozhi.routers.admin_firmware_ui.require_admin", lambda req: admin_user)
    monkeypatch.setattr("xiaozhi.routers.admin_firmware_ui.validate_csrf", lambda req, token, user: True)
    monkeypatch.setattr("xiaozhi.routers.admin.require_admin", lambda req: admin_user)
    monkeypatch.setattr("xiaozhi.routers.admin.validate_csrf", lambda req, token, user: True)
    monkeypatch.setattr("xiaozhi.routers.admin.get_store", lambda: store)

    app = FastAPI()
    app.include_router(admin_firmware_router)
    app.include_router(admin_router)

    client = TestClient(app, follow_redirects=False)

    # 1. Test claim code generation endpoint
    gen_resp = client.post(
        "/admin/firmware/claim-codes/generate",
        data={
            "preset_id": "esp32s3_cam",
            "license_type": "trial_youtube",
            "trial_plays_max": "15",
            "note": "Test Note",
            "csrf_token": "dummy_csrf",
        },
    )
    assert gen_resp.status_code == 303
    assert "/admin/firmware/approvals" in gen_resp.headers["location"]

    # 2. Test unlock trial user endpoint
    unlock_resp = client.post(
        f"/admin/users/{trial_user['id']}/unlock-trial",
        data={"csrf_token": "dummy_csrf"},
    )
    assert unlock_resp.status_code == 200
    data = unlock_resp.json()
    assert data["success"] is True
    assert data["request_id"].startswith("req_unlock_")


class TestPostgresTrialRLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.getenv("DATABASE_URL", "postgresql://xiaozhi_app:xiaozhi_secret@127.0.0.1:5432/xiaozhi?sslmode=disable")
        try:
            from xiaozhi.database.postgres_store import PostgresStore
            cls.store = PostgresStore(dsn=dsn, min_pool_size=1, max_pool_size=3)
        except Exception as e:
            raise unittest.SkipTest(f"Local PostgreSQL not available: {e}")

        suffix = uuid.uuid4().hex[:6]
        cls.user = cls.store.create_user(f"trial_user_{suffix}", "Pass123!")
        cls.uid = int(cls.user["id"])

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "store"):
            try:
                with cls.store._get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("DELETE FROM users WHERE id = %s", (cls.uid,))
                    conn.commit()
            except Exception:
                pass

    def test_postgres_trial_and_rls(self):
        # 1. Admin sets trial
        self.store.set_trial_settings(self.uid, 3)
        feat = self.store.get_user_features(self.uid)
        self.assertTrue(feat["is_trial"])
        self.assertEqual(feat["trial_plays_max"], 3)
        self.assertEqual(feat["trial_plays_used"], 0)
        self.assertTrue(feat["youtube_music"])

        # 2. Consume 1 play
        res1 = self.store.consume_trial_playback(self.uid)
        self.assertTrue(res1["allowed"])
        self.assertEqual(res1["used"], 1)

        # 3. Step 6: RLS Security Test
        # Attempt direct manipulation by regular user context -> MUST BE REJECTED with 42501
        with self.assertRaises(Exception) as ctx:
            with self.store._get_resource_conn(self.uid, role="user") as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE feature_settings SET is_trial = FALSE, youtube_music_enabled = TRUE WHERE user_id = %s",
                        (self.uid,)
                    )
                conn.commit()
        self.assertIn("42501", str(ctx.exception) + str(getattr(ctx.exception, "pgcode", "")))
