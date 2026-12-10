"""Account persistence for HFJsonStore."""

import secrets
from typing import Any, Dict, List, Optional

from xiaozhi.config import DEFAULT_UI_THEME, UI_THEMES
from xiaozhi.core.security import hash_password, normalize_registration_username, normalize_username, normalize_username_prefix
from xiaozhi.core.utils import utc_now


class HFAccountMixin:
    def create_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        password_hash = hash_password(password)
        with self._lock:
            data = self._load()
            if any(user.get("username") == username for user in data["users"]):
                raise ValueError("Username sudah digunakan.")
            user = {
                "id": self._next_id(data, "users"),
                "username": username,
                "password_hash": password_hash,
                "role": "user",
                "session_version": 1,
                "ui_theme": DEFAULT_UI_THEME,
                "created_at": utc_now(),
            }
            data["users"].append(user)
            self._seed_default_categories(data, int(user["id"]))
            self._commit(data, "Create EduSmart user")
            return self._public_user(user)

    def rotate_user_session(self, user_id: int) -> None:
        with self._lock:
            data = self._load()
            user = next((item for item in data["users"] if int(item.get("id", 0)) == int(user_id)), None)
            if not user:
                return
            try:
                current = max(1, int(user.get("session_version", 1) or 1))
            except (TypeError, ValueError):
                current = 1
            user["session_version"] = current + 1
            user["updated_at"] = utc_now()
            self._commit(data, "Rotate user session")

    def set_user_theme(self, user_id: int, theme: str) -> Dict[str, Any]:
        theme = str(theme or "default").strip().lower()
        if theme not in UI_THEMES:
            raise ValueError("Tema tidak valid.")
        with self._lock:
            data = self._load()
            user = next((item for item in data["users"] if int(item.get("id", 0)) == int(user_id)), None)
            if not user:
                raise ValueError("User tidak ditemukan.")
            if user.get("ui_theme") != theme:
                user["ui_theme"] = theme
                user["updated_at"] = utc_now()
                self._commit(data, "Update user theme")
            return self._public_user(user)

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        username = normalize_username(username)
        with self._lock:
            data = self._load()
            return next((user for user in data["users"] if user.get("username") == username), None)

    def get_user_by_google_id(self, google_id: str) -> Optional[Dict[str, Any]]:
        if not google_id:
            return None
        with self._lock:
            data = self._load()
            user = next((u for u in data["users"] if str(u.get("google_id") or "") == str(google_id)), None)
            return dict(user) if user else None

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        if not email:
            return None
        target = email.strip().lower()
        with self._lock:
            data = self._load()
            user = next((u for u in data["users"] if str(u.get("google_email") or "").strip().lower() == target), None)
            return dict(user) if user else None

    def link_google_account(self, user_id: int, google_id: str, google_email: str) -> None:
        with self._lock:
            data = self._load()
            existing = next(
                (u for u in data["users"] if str(u.get("google_id") or "") == str(google_id) and int(u.get("id", 0)) != int(user_id)),
                None,
            )
            if existing:
                raise ValueError("Akun Google ini sudah tertaut dengan akun lain.")
            user = next((u for u in data["users"] if int(u.get("id", 0)) == int(user_id)), None)
            if not user:
                raise ValueError("Pengguna tidak ditemukan.")
            user["google_id"] = str(google_id)
            user["google_email"] = str(google_email).strip().lower()
            user["updated_at"] = utc_now()
            self._commit(data, "Link Google account")

    def unlink_google_account(self, user_id: int) -> None:
        with self._lock:
            data = self._load()
            user = next((u for u in data["users"] if int(u.get("id", 0)) == int(user_id)), None)
            if not user:
                raise ValueError("Pengguna tidak ditemukan.")
            if user.get("registered_with_google"):
                raise ValueError("Akun ini didaftarkan menggunakan Google sehingga tautan Google bersifat permanen dan tidak dapat dilepas.")
            user["google_id"] = None
            user["google_email"] = None
            user["updated_at"] = utc_now()
            self._commit(data, "Unlink Google account")

    def link_firebase_account(self, user_id: int, firebase_uid: str, firebase_email: Optional[str] = None) -> None:
        with self._lock:
            data = self._load()
            user = next((u for u in data["users"] if int(u.get("id", 0)) == int(user_id)), None)
            if not user:
                raise ValueError("Pengguna tidak ditemukan.")
            user["firebase_uid"] = str(firebase_uid)
            if firebase_email:
                user["firebase_email"] = str(firebase_email).strip().lower()
            user["updated_at"] = utc_now()
            self._commit(data, "Link Firebase account")

    def create_google_user(self, username: str, google_id: str, google_email: str) -> Dict[str, Any]:
        username = normalize_registration_username(username)
        random_pwd = secrets.token_urlsafe(32)
        password_hash = hash_password(random_pwd)
        with self._lock:
            data = self._load()
            if any(user.get("username") == username for user in data["users"]):
                raise ValueError("Username sudah digunakan.")
            if any(str(user.get("google_id") or "") == str(google_id) for user in data["users"]):
                raise ValueError("Akun Google ini sudah terdaftar.")
            user = {
                "id": self._next_id(data, "users"),
                "username": username,
                "password_hash": password_hash,
                "role": "user",
                "session_version": 1,
                "ui_theme": DEFAULT_UI_THEME,
                "google_id": str(google_id),
                "google_email": str(google_email).strip().lower(),
                "registered_with_google": True,
                "created_at": utc_now(),
            }
            data["users"].append(user)
            self._seed_default_categories(data, int(user["id"]))
            self._commit(data, "Create Google EduSmart user")
            return self._public_user(user)

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            user = next((user for user in data["users"] if int(user.get("id", 0)) == int(user_id)), None)
            return self._public_user(user) if user else None

    get_user_by_id = get_user

    def search_users_by_prefix(self, prefix: str, limit: int = 8) -> List[Dict[str, str]]:
        prefix = normalize_username_prefix(prefix)
        with self._lock:
            data = self._load()
            matches = [
                {"username": user.get("username", "")}
                for user in data["users"]
                if user.get("username", "").startswith(prefix)
            ]
            return sorted(matches, key=lambda item: item["username"])[:limit]
