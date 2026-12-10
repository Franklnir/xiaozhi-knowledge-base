"""Account persistence for SQLiteStore."""

import secrets
import sqlite3
from typing import Any, Dict, List, Optional

from xiaozhi.config import DEFAULT_UI_THEME, UI_THEMES
from xiaozhi.core.security import (
    hash_password,
    normalize_registration_username,
    normalize_username,
    normalize_username_prefix,
    verify_password,
)
from xiaozhi.core.utils import utc_now


class SQLiteAccountMixin:
    def create_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        password_hash = hash_password(password)
        conn = self._get_conn()
        try:
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, role, created_at, ui_theme) VALUES (?, ?, 'user', ?, ?)",
                (username, password_hash, utc_now(), DEFAULT_UI_THEME)
            )
            conn.commit()
            user_id = cursor.lastrowid
            self._seed_default_categories(user_id)
            return {"id": user_id, "username": username, "role": "user", "session_version": 1, "ui_theme": DEFAULT_UI_THEME, "registered_with_google": False}
        except sqlite3.IntegrityError:
            raise ValueError("Username sudah digunakan.")

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        keys = row.keys()
        return {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "session_version": row["session_version"],
            "ui_theme": row["ui_theme"],
            "google_id": row["google_id"] if "google_id" in keys else None,
            "google_email": row["google_email"] if "google_email" in keys else None,
            "registered_with_google": bool(row["registered_with_google"]) if "registered_with_google" in keys else False,
            "firebase_uid": row["firebase_uid"] if "firebase_uid" in keys else None,
            "firebase_email": row["firebase_email"] if "firebase_email" in keys else None,
            "created_at": row["created_at"] if "created_at" in keys else None,
        }

    get_user_by_id = get_user

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        username = normalize_username(username)
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None

    def get_user_by_google_id(self, google_id: str) -> Optional[Dict[str, Any]]:
        if not google_id:
            return None
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE google_id = ?", (str(google_id),)).fetchone()
        return dict(row) if row else None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        if not email:
            return None
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE LOWER(google_email) = LOWER(?)", (email.strip(),)).fetchone()
        return dict(row) if row else None

    def link_google_account(self, user_id: int, google_id: str, google_email: str) -> None:
        conn = self._get_conn()
        existing = conn.execute(
            "SELECT id FROM users WHERE google_id = ? AND id != ?",
            (str(google_id), user_id)
        ).fetchone()
        if existing:
            raise ValueError("Akun Google ini sudah tertaut dengan akun lain.")
        conn.execute(
            "UPDATE users SET google_id = ?, google_email = ?, updated_at = ? WHERE id = ?",
            (str(google_id), str(google_email).strip().lower(), utc_now(), user_id)
        )
        conn.commit()

    def unlink_google_account(self, user_id: int) -> None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise ValueError("Pengguna tidak ditemukan.")
        keys = row.keys()
        if "registered_with_google" in keys and row["registered_with_google"]:
            raise ValueError("Akun ini didaftarkan menggunakan Google sehingga tautan Google bersifat permanen dan tidak dapat dilepas.")
        conn.execute(
            "UPDATE users SET google_id = NULL, google_email = NULL, updated_at = ? WHERE id = ?",
            (utc_now(), user_id)
        )
        conn.commit()

    def link_firebase_account(self, user_id: int, firebase_uid: str, firebase_email: Optional[str] = None) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE users SET firebase_uid = ?, firebase_email = ?, updated_at = ? WHERE id = ?",
            (str(firebase_uid), str(firebase_email) if firebase_email else None, utc_now(), user_id)
        )
        conn.commit()

    def create_google_user(self, username: str, google_id: str, google_email: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        random_pwd = secrets.token_urlsafe(32)
        password_hash = hash_password(random_pwd)
        conn = self._get_conn()
        try:
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, role, google_id, google_email, registered_with_google, created_at, ui_theme) VALUES (?, ?, 'user', ?, ?, 1, ?, ?)",
                (username, password_hash, str(google_id), str(google_email).strip().lower(), utc_now(), DEFAULT_UI_THEME)
            )
            conn.commit()
            user_id = cursor.lastrowid
            self._seed_default_categories(user_id)
            return {
                "id": user_id,
                "username": username,
                "role": "user",
                "session_version": 1,
                "ui_theme": DEFAULT_UI_THEME,
                "google_id": str(google_id),
                "google_email": str(google_email).strip().lower(),
                "registered_with_google": True,
                "created_at": utc_now(),
            }
        except sqlite3.IntegrityError as e:
            if "google_id" in str(e):
                raise ValueError("Akun Google ini sudah terdaftar.")
            raise ValueError("Username sudah digunakan.")

    def search_users_by_prefix(self, prefix: str, limit: int = 8) -> List[Dict[str, str]]:
        prefix = normalize_username_prefix(prefix)
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT username FROM users WHERE username LIKE ? ORDER BY username LIMIT ?",
            (f"{prefix}%", limit)
        ).fetchall()
        return [{"username": row["username"]} for row in rows]

    def has_admin_user(self) -> bool:
        conn = self._get_conn()
        row = conn.execute("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        return row is not None

    def ensure_admin_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_username(username)
        conn = self._get_conn()
        existing = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            # Never elevate an existing account. If the configured admin username is
            # already owned by a non-admin, reusing it here would hand that person
            # full admin rights.
            if existing["role"] != "admin":
                raise ValueError(
                    f"Akun '{username}' sudah terdaftar sebagai user biasa. "
                    "Gunakan ADMIN_USERNAME lain untuk provisioning admin."
                )
            if password and not verify_password(password, existing["password_hash"] or ""):
                conn.execute(
                    "UPDATE users SET password_hash = ?, session_version = session_version + 1, updated_at = ? WHERE id = ?",
                    (hash_password(password), utc_now(), existing["id"])
                )
                conn.commit()
            return self.get_user(existing["id"])
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at, ui_theme) VALUES (?, ?, 'admin', ?, ?)",
            (username, hash_password(password), utc_now(), DEFAULT_UI_THEME)
        )
        conn.commit()
        return {"id": cursor.lastrowid, "username": username, "role": "admin", "session_version": 1, "ui_theme": DEFAULT_UI_THEME}

    def restore_regular_user_account(self, username: str, password: str, **kwargs) -> Dict[str, Any]:
        username = normalize_username(username)
        conn = self._get_conn()
        existing = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            if existing["role"] != "user" or not verify_password(password, existing["password_hash"]):
                conn.execute(
                    "UPDATE users SET role='user', password_hash=?, session_version=session_version+1, updated_at=? WHERE id=?",
                    (hash_password(password), utc_now(), existing["id"])
                )
                conn.commit()
            return self.get_user(existing["id"])
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at, ui_theme) VALUES (?, ?, 'user', ?, ?)",
            (username, hash_password(password), utc_now(), DEFAULT_UI_THEME)
        )
        conn.commit()
        user_id = cursor.lastrowid
        self._seed_default_categories(user_id)
        return {"id": user_id, "username": username, "role": "user", "session_version": 1, "ui_theme": DEFAULT_UI_THEME}

    def rotate_user_session(self, user_id: int) -> None:
        conn = self._get_conn()
        conn.execute("UPDATE users SET session_version = session_version + 1, updated_at = ? WHERE id = ?", (utc_now(), user_id))
        conn.commit()

    def set_user_theme(self, user_id: int, theme: str) -> Dict[str, Any]:
        theme = str(theme or "default").strip().lower()
        if theme not in UI_THEMES:
            raise ValueError("Tema tidak valid.")
        conn = self._get_conn()
        conn.execute("UPDATE users SET ui_theme = ?, updated_at = ? WHERE id = ?", (theme, utc_now(), user_id))
        conn.commit()
        return self.get_user(user_id)
