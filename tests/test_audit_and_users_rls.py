import os
import unittest
import uuid
import psycopg
from psycopg import sql

from xiaozhi.database.postgres_store import PostgresStore


class TestAuditAndUsersRLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.getenv(
            "DATABASE_URL",
            "postgresql://xiaozhi_app:xiaozhi_secret@127.0.0.1:5432/xiaozhi?sslmode=disable",
        )
        try:
            cls.store = PostgresStore(dsn=cls.dsn, min_pool_size=1, max_pool_size=5)
        except Exception as e:
            raise unittest.SkipTest(f"Local PostgreSQL not available: {e}")

        # Create unique test users for User A, User B, and Admin
        suffix = uuid.uuid4().hex[:8]
        cls.username_a = f"alice_{suffix}"
        cls.username_b = f"bob_{suffix}"
        cls.username_admin = f"admin_{suffix}"

        cls.user_a = cls.store.create_user(cls.username_a, "PasswordAlice123!")
        cls.user_b = cls.store.create_user(cls.username_b, "PasswordBob123!")
        cls.admin_user = cls.store.create_user(cls.username_admin, "PasswordAdmin123!")

        # Set private emails for User A and User B
        cls.email_a = f"alice_{suffix}@private-corp.com"
        cls.email_b = f"bob_{suffix}@secret-dept.com"

        with cls.store._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET google_email = %s, role = 'user' WHERE id = %s",
                    (cls.email_a, int(cls.user_a["id"])),
                )
                cur.execute(
                    "UPDATE users SET google_email = %s, role = 'user' WHERE id = %s",
                    (cls.email_b, int(cls.user_b["id"])),
                )
                cur.execute(
                    "UPDATE users SET role = 'admin' WHERE id = %s",
                    (int(cls.admin_user["id"]),),
                )
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "store"):
            try:
                with cls.store._get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "DELETE FROM users WHERE id IN (%s, %s, %s)",
                            (int(cls.user_a["id"]), int(cls.user_b["id"]), int(cls.admin_user["id"])),
                        )
                    conn.commit()
            except Exception:
                pass
            cls.store.close()

    # ── 1. AUDIT_LOGS TESTS ──────────────────────────────────────────────────

    def test_01_service_can_record_audit_log(self):
        """Layanan tetap bisa mencatat aktivitas pengguna."""
        user_a_id = int(self.user_a["id"])
        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO audit_logs (
                        actor_user_id, actor_role, action, entity_type, reason
                    ) VALUES (%s, 'user', 'PROFILE_VIEW', 'user', 'User viewed settings')
                    RETURNING id;
                """, (user_a_id,))
                row = cur.fetchone()
                self.assertIsNotNone(row)
            conn.commit()

    def test_02_user_cannot_update_audit_logs(self):
        """Pengguna biasa tidak bisa mengedit atau memodifikasi riwayat audit (izin dicabut / immutable)."""
        user_a_id = int(self.user_a["id"])
        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                # Upaya update riwayat audit harus gagal dicegah izin / trigger
                with self.assertRaises(psycopg.Error) as ctx:
                    cur.execute(
                        "UPDATE audit_logs SET reason = 'Tampered record' WHERE actor_user_id = %s",
                        (user_a_id,),
                    )
                err_msg = str(ctx.exception).lower()
                self.assertTrue(
                    "permission denied" in err_msg or "catatan audit bersifat permanen" in err_msg,
                    f"Unexpected error: {err_msg}",
                )
            conn.rollback()

    def test_03_user_cannot_delete_audit_logs(self):
        """Pengguna biasa tidak bisa menghapus riwayat audit (izin DELETE dicabut)."""
        user_a_id = int(self.user_a["id"])
        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                # Upaya delete riwayat audit harus gagal dicegah izin REVOKE DELETE
                with self.assertRaises(psycopg.Error) as ctx:
                    cur.execute(
                        "DELETE FROM audit_logs WHERE actor_user_id = %s",
                        (user_a_id,),
                    )
                self.assertIn("permission denied for table audit_logs", str(ctx.exception).lower())
            conn.rollback()

    def test_04_user_cannot_read_other_users_audit_logs_but_admin_can_read_all(self):
        """Pengguna hanya bisa membaca audit miliknya, admin bisa membaca semua."""
        user_a_id = int(self.user_a["id"])
        user_b_id = int(self.user_b["id"])
        admin_id = int(self.admin_user["id"])

        # Insert audit log untuk User B via koneksi User B
        with self.store._get_resource_conn(user_b_id, role="user") as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO audit_logs (
                        actor_user_id, actor_role, action, entity_type, reason
                    ) VALUES (%s, 'user', 'PASSWORD_CHANGE', 'user', 'Bob changed security key')
                """, (user_b_id,))
            conn.commit()

        # User A mencoba membaca audit logs
        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT actor_user_id, reason FROM audit_logs WHERE actor_user_id = %s", (user_b_id,))
                rows = cur.fetchall()
                # User A TIDAK DAPAT melihat log User B sama sekali!
                self.assertEqual(len(rows), 0)

        # Admin membaca audit logs
        with self.store._get_resource_conn(admin_id, role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT actor_user_id, reason FROM audit_logs WHERE actor_user_id = %s", (user_b_id,))
                rows = cur.fetchall()
                # Admin DAPAT melihat log User B
                self.assertGreaterEqual(len(rows), 1)

    # ── 2. USERS ISOLATION TESTS (USER A & USER B) ───────────────────────────

    def test_05_user_a_can_login_and_read_own_profile(self):
        """User A tetap bisa login dan membaca profil miliknya sendiri."""
        # 1. Login check (mengambil user via username)
        user_found = self.store.get_user_by_username(self.username_a)
        self.assertIsNotNone(user_found)
        self.assertEqual(user_found["username"], self.username_a)

        # 2. Baca profil sendiri dengan context RLS User A
        user_a_id = int(self.user_a["id"])
        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, username, google_email, role FROM users WHERE id = %s", (user_a_id,))
                row = cur.fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["google_email"], self.email_a)
                self.assertEqual(row["username"], self.username_a)

    def test_06_user_a_cannot_read_private_email_of_user_b(self):
        """User A tidak bisa membaca email privat User B."""
        user_a_id = int(self.user_a["id"])
        user_b_id = int(self.user_b["id"])

        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                # Query spesifik mencari data User B
                cur.execute("SELECT id, username, google_email FROM users WHERE id = %s", (user_b_id,))
                row = cur.fetchone()
                # RLS memastikan row User B invisible (None) untuk User A
                self.assertIsNone(row)

                # Query scan tabel users secara umum
                cur.execute("SELECT id, username, google_email FROM users")
                all_visible = cur.fetchall()
                # Hanya baris User A yang tampak, tidak ada baris User B
                visible_ids = [r["id"] for r in all_visible]
                self.assertIn(user_a_id, visible_ids)
                self.assertNotIn(user_b_id, visible_ids)

    def test_07_user_a_can_edit_own_profile(self):
        """User A bisa mengedit profil miliknya sendiri (misal tema atau email sendiri)."""
        user_a_id = int(self.user_a["id"])
        new_theme = "matrix_emerald"

        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET ui_theme = %s WHERE id = %s RETURNING ui_theme",
                    (new_theme, user_a_id),
                )
                row = cur.fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["ui_theme"], new_theme)
            conn.commit()

    def test_08_user_a_cannot_modify_profile_of_user_b(self):
        """User A tidak bisa mengubah profil User B."""
        user_a_id = int(self.user_a["id"])
        user_b_id = int(self.user_b["id"])

        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                # User A mencoba mengubah tema atau email User B
                cur.execute(
                    "UPDATE users SET ui_theme = 'hacked_theme', google_email = 'hacked@evil.com' WHERE id = %s",
                    (user_b_id,),
                )
                # 0 rows affected karena RLS membatasi baris yang bisa dilihat/diubah
                self.assertEqual(cur.rowcount, 0)
            conn.commit()

        # Verifikasi bahwa data User B tetap utuh tidak berubah
        with self.store._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT google_email, ui_theme FROM users WHERE id = %s", (user_b_id,))
                row = cur.fetchone()
                self.assertEqual(row["google_email"], self.email_b)
                self.assertNotEqual(row["ui_theme"], "hacked_theme")

    def test_09_user_a_cannot_elevate_self_to_admin(self):
        """User A tidak bisa menjadikan dirinya sendiri sebagai admin."""
        user_a_id = int(self.user_a["id"])

        with self.store._get_resource_conn(user_a_id, role="user") as conn:
            with conn.cursor() as cur:
                # Upaya menaikkan role sendiri menjadi admin harus digagalkan trigger
                with self.assertRaises(psycopg.Error) as ctx:
                    cur.execute(
                        "UPDATE users SET role = 'admin' WHERE id = %s",
                        (user_a_id,),
                    )
                self.assertIn("Hanya admin yang dapat mengubah role pengguna", str(ctx.exception))
            conn.rollback()

        # Verifikasi role User A tetap 'user'
        with self.store._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT role FROM users WHERE id = %s", (user_a_id,))
                row = cur.fetchone()
                self.assertEqual(row["role"], "user")

    def test_10_admin_can_read_and_manage_all_users(self):
        """Admin tetap bisa membaca semua pengguna dan mengelola peran."""
        admin_id = int(self.admin_user["id"])
        user_a_id = int(self.user_a["id"])
        user_b_id = int(self.user_b["id"])

        with self.store._get_resource_conn(admin_id, role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, username, google_email, role FROM users WHERE id IN (%s, %s)", (user_a_id, user_b_id))
                rows = cur.fetchall()
                # Admin dapat melihat kedua user
                found_ids = [r["id"] for r in rows]
                self.assertIn(user_a_id, found_ids)
                self.assertIn(user_b_id, found_ids)

    def test_11_application_login_and_dashboard_isolation_between_two_accounts(self):
        """Uji level aplikasi: User A dan User B login lewat HTTP form, terisolasi sempurna."""
        import re
        from fastapi.testclient import TestClient
        from xiaozhi.main import app
        from xiaozhi import dependencies

        dependencies._store = self.store

        # 1. User A login via TestClient
        client_a = TestClient(app, follow_redirects=False)
        login_page_a = client_a.get("/login")
        self.assertEqual(login_page_a.status_code, 200)
        csrf_match_a = re.search(r'name="csrf_token" value="([^"]+)"', login_page_a.text)
        csrf_a = csrf_match_a.group(1) if csrf_match_a else ""

        resp_a = client_a.post("/login", data={
            "username": self.username_a,
            "password": "PasswordAlice123!",
            "csrf_token": csrf_a,
        })
        # 303 Redirect to /dashboard
        self.assertEqual(resp_a.status_code, 303)
        self.assertEqual(resp_a.headers["location"], "/dashboard")

        # 2. User B login via separate TestClient
        client_b = TestClient(app, follow_redirects=False)
        login_page_b = client_b.get("/login")
        csrf_match_b = re.search(r'name="csrf_token" value="([^"]+)"', login_page_b.text)
        csrf_b = csrf_match_b.group(1) if csrf_match_b else ""

        resp_b = client_b.post("/login", data={
            "username": self.username_b,
            "password": "PasswordBob123!",
            "csrf_token": csrf_b,
        })
        self.assertEqual(resp_b.status_code, 303)
        self.assertEqual(resp_b.headers["location"], "/dashboard")

        # 3. User A membuka dashboard: Username A muncul, tapi data User B tidak bocor
        dash_a = client_a.get("/dashboard")
        self.assertEqual(dash_a.status_code, 200)
        self.assertIn(self.username_a, dash_a.text)
        self.assertNotIn(self.email_b, dash_a.text)

        # 4. User B membuka dashboard: Username B muncul, email User A tidak bocor
        dash_b = client_b.get("/dashboard")
        self.assertEqual(dash_b.status_code, 200)
        self.assertIn(self.username_b, dash_b.text)
        self.assertNotIn(self.email_a, dash_b.text)


if __name__ == "__main__":
    unittest.main()
