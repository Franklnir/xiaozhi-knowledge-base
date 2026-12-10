"""Account persistence for PostgresStore."""

import secrets
from typing import Any, Dict, List, Optional

import psycopg

from xiaozhi.config import DEFAULT_UI_THEME, UI_THEMES
from xiaozhi.core.security import (
    hash_password,
    normalize_registration_username,
    normalize_username,
    normalize_username_prefix,
    verify_password,
)
from xiaozhi.core.utils import utc_now
from xiaozhi.database.postgres_relay import _format_ts


class PostgresAccountMixin:
    def create_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        password_hash = hash_password(password)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        """
                        INSERT INTO users (username, password_hash, role, created_at, ui_theme)
                        VALUES (%s, %s, 'user', %s, %s)
                        RETURNING id, username, role, session_version, ui_theme, registered_with_google
                        """,
                        (username, password_hash, utc_now(), DEFAULT_UI_THEME),
                    )
                    user = cur.fetchone()
                    conn.commit()
                    self._seed_default_categories(user["id"])
                    return user
                except psycopg.errors.UniqueViolation:
                    conn.rollback()
                    raise ValueError("Username sudah digunakan.")

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id = %s", (int(user_id),))
                row = cur.fetchone()
                if not row:
                    return None
                return {
                    "id": row["id"],
                    "username": row["username"],
                    "role": row["role"],
                    "session_version": row["session_version"],
                    "ui_theme": row["ui_theme"],
                    "google_id": row.get("google_id"),
                    "google_email": row.get("google_email"),
                    "registered_with_google": bool(row.get("registered_with_google")),
                    "created_at": _format_ts(row.get("created_at")),
                }

    get_user_by_id = get_user

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        username = normalize_username(username)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE username = %s", (username,))
                return cur.fetchone()

    def get_user_by_google_id(self, google_id: str) -> Optional[Dict[str, Any]]:
        if not google_id:
            return None
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE google_id = %s", (str(google_id),))
                return cur.fetchone()

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        if not email:
            return None
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE LOWER(google_email) = LOWER(%s)", (email.strip(),))
                return cur.fetchone()

    def link_google_account(self, user_id: int, google_id: str, google_email: str) -> None:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM users WHERE google_id = %s AND id != %s",
                    (str(google_id), int(user_id)),
                )
                if cur.fetchone():
                    raise ValueError("Akun Google ini sudah tertaut dengan akun lain.")
                cur.execute(
                    "UPDATE users SET google_id = %s, google_email = %s, updated_at = %s WHERE id = %s",
                    (str(google_id), str(google_email).strip().lower(), utc_now(), int(user_id)),
                )
            conn.commit()

    def unlink_google_account(self, user_id: int) -> None:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT registered_with_google FROM users WHERE id = %s", (int(user_id),))
                row = cur.fetchone()
                if not row:
                    raise ValueError("Pengguna tidak ditemukan.")
                if row.get("registered_with_google"):
                    raise ValueError("Akun ini didaftarkan menggunakan Google sehingga tautan bersifat permanen.")
                cur.execute(
                    "UPDATE users SET google_id = NULL, google_email = NULL, updated_at = %s WHERE id = %s",
                    (utc_now(), int(user_id)),
                )
            conn.commit()

    def link_firebase_account(self, user_id: int, firebase_uid: str, firebase_email: Optional[str] = None) -> None:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET firebase_uid = %s, firebase_email = %s, updated_at = %s WHERE id = %s",
                    (str(firebase_uid), str(firebase_email) if firebase_email else None, utc_now(), int(user_id)),
                )
            conn.commit()

    def create_google_user(self, username: str, google_id: str, google_email: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        random_pwd = secrets.token_urlsafe(32)
        password_hash = hash_password(random_pwd)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        """
                        INSERT INTO users (username, password_hash, role, google_id, google_email, registered_with_google, created_at, ui_theme)
                        VALUES (%s, %s, 'user', %s, %s, TRUE, %s, %s)
                        RETURNING id, username, role, session_version, ui_theme, google_id, google_email, registered_with_google
                        """,
                        (username, password_hash, str(google_id), str(google_email).strip().lower(), utc_now(), DEFAULT_UI_THEME),
                    )
                    user = cur.fetchone()
                    conn.commit()
                    self._seed_default_categories(user["id"])
                    return user
                except psycopg.errors.UniqueViolation:
                    conn.rollback()
                    raise ValueError("Username sudah digunakan.")

    def search_users_by_prefix(self, prefix: str, limit: int = 8) -> List[Dict[str, str]]:
        prefix = normalize_username_prefix(prefix)
        if not prefix:
            return []
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT username FROM users WHERE username ILIKE %s ORDER BY username ASC LIMIT %s",
                    (f"{prefix}%", limit),
                )
                return cur.fetchall()

    def has_admin_user(self) -> bool:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1")
                return cur.fetchone() is not None

    def ensure_admin_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_username(username)
        admin = self.get_user_by_username(username)
        if admin:
            # Never elevate an existing account. If the configured admin username is
            # already owned by a non-admin (e.g. someone self-registered it before the
            # deployment), reusing it here would hand that person full admin rights.
            if admin.get("role") != "admin":
                raise ValueError(
                    f"Akun '{username}' sudah terdaftar sebagai user biasa. "
                    "Gunakan ADMIN_USERNAME lain untuk provisioning admin."
                )
            if password and not verify_password(password, admin.get("password_hash") or ""):
                password_hash = hash_password(password)
                with self._get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE users SET password_hash = %s, session_version = session_version + 1, "
                            "updated_at = %s WHERE id = %s",
                            (password_hash, utc_now(), admin["id"]),
                        )
                    conn.commit()
            return admin
        password_hash = hash_password(password)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (username, password_hash, role, created_at, ui_theme)
                    VALUES (%s, %s, 'admin', %s, %s)
                    RETURNING id, username, role, session_version, ui_theme
                    """,
                    (username, password_hash, utc_now(), DEFAULT_UI_THEME),
                )
                admin = cur.fetchone()
            conn.commit()
        self._seed_default_categories(admin["id"])
        return admin

    def restore_regular_user_account(self, username: str, password: str, **kwargs) -> Dict[str, Any]:
        username = normalize_username(username)
        existing = self.get_user_by_username(username)
        pwd_hash = hash_password(password)
        now = utc_now()
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                if existing:
                    cur.execute(
                        "UPDATE users SET password_hash = %s, role = 'user', updated_at = %s WHERE id = %s RETURNING id, username, role",
                        (pwd_hash, now, existing["id"]),
                    )
                    user = cur.fetchone()
                else:
                    cur.execute(
                        "INSERT INTO users (username, password_hash, role, created_at, ui_theme) VALUES (%s, %s, 'user', %s, %s) RETURNING id, username, role",
                        (username, pwd_hash, now, DEFAULT_UI_THEME),
                    )
                    user = cur.fetchone()
            conn.commit()
        self._seed_default_categories(user["id"])
        return user

    def rotate_user_session(self, user_id: int) -> None:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET session_version = session_version + 1, updated_at = %s WHERE id = %s",
                    (utc_now(), int(user_id)),
                )
            conn.commit()

    def set_user_theme(self, user_id: int, theme: str) -> Dict[str, Any]:
        theme = theme.strip().lower()
        if theme not in UI_THEMES:
            raise ValueError(f"Tema '{theme}' tidak valid.")
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET ui_theme = %s, updated_at = %s WHERE id = %s RETURNING ui_theme",
                    (theme, utc_now(), int(user_id)),
                )
                res = cur.fetchone()
            conn.commit()
        return res or {"ui_theme": theme}
