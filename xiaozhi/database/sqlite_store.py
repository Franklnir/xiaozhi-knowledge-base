"""
SQLite-based store for Xiaozhi Indonesia.
Optimized for VPS deployment with efficient queries and proper indexing.
"""
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from xiaozhi.config import (
    DEFAULT_CATEGORIES,
    DEFAULT_UI_THEME,
    LIVE_API_CATEGORY,
    LIVE_API_SOURCE_TYPE,
    UI_THEMES,
    USER_LIMIT_DEFAULTS,
)
from xiaozhi.core.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    mask_secret,
    normalize_token_hash,
    normalize_username,
    normalize_username_prefix,
    verify_password,
    xiaozhi_token_hash,
)
from xiaozhi.core.utils import (
    clean_text,
    compact_text,
    count_text_words,
    is_live_api_category,
    normalize_mac_address,
    parse_int_range,
    parse_limit_value,
    utc_now,
)
from xiaozhi.database.helpers import empty_database
from xiaozhi.database.dashboard_materials import PAGE_SIZE, clamp_page, material_page_queries, summary_query
from xiaozhi.database.research_store import RESEARCH_RETRY_INDEX, RESEARCH_SCHEMA

logger = logging.getLogger("xiaozhi.sqlite")

PROTECTED_DEVICE_MACS = {"E8:3D:C1:9B:B5:14"}


class SQLiteStore:
    """SQLite-backed store with efficient indexing for production use."""

    def __init__(self, db_path: str = None) -> None:
        self.db_path = db_path or os.getenv("SQLITE_DB_PATH", "data/xiaozhi.db")
        self._local = threading.local()
        self._init_db()
        conn = self._get_conn()
        conn.executescript(RESEARCH_SCHEMA)
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if not any(column["name"] == "retry_of" for column in conn.execute("PRAGMA table_info(research_runs)")):
                conn.execute("ALTER TABLE research_runs ADD COLUMN retry_of INTEGER")
            conn.execute(RESEARCH_RETRY_INDEX)

    def _get_research_conn(self, owner_id: int):
        return self._get_conn()

    def _get_conn(self) -> sqlite3.Connection:
        """Get thread-local connection."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            self._local.conn = sqlite3.connect(self.db_path, timeout=30.0)
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA journal_mode=WAL")
            self._local.conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn.execute("PRAGMA busy_timeout=30000")
            self._local.conn.execute("PRAGMA cache_size=-64000")  # 64MB cache
            self._local.conn.execute("PRAGMA foreign_keys=ON")
        return self._local.conn

    def _init_db(self) -> None:
        """Initialize database schema with proper indexes."""
        conn = self._get_conn()
        conn.executescript("""
            -- Users table
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                session_version INTEGER NOT NULL DEFAULT 1,
                ui_theme TEXT NOT NULL DEFAULT 'neo',
                created_at TEXT NOT NULL,
                updated_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
            CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);

            -- Categories table
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_categories_owner ON categories(owner_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_categories_owner_name ON categories(owner_id, name);

            -- Materials table
            CREATE TABLE IF NOT EXISTS materials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                keywords TEXT,
                source_type TEXT,
                source_hash TEXT,
                source_key TEXT,
                api_url_ciphertext TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_materials_owner ON materials(owner_id);
            CREATE INDEX IF NOT EXISTS idx_materials_category ON materials(owner_id, category);
            CREATE INDEX IF NOT EXISTS idx_materials_source ON materials(source_hash, source_key);
            CREATE INDEX IF NOT EXISTS idx_materials_created ON materials(owner_id, created_at DESC);

            -- Full-text search for materials
            CREATE VIRTUAL TABLE IF NOT EXISTS materials_fts USING fts5(
                title, content, keywords, category,
                content='materials',
                content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS materials_ai AFTER INSERT ON materials BEGIN
                INSERT INTO materials_fts(rowid, title, content, keywords, category)
                VALUES (new.id, new.title, new.content, new.keywords, new.category);
            END;
            CREATE TRIGGER IF NOT EXISTS materials_ad AFTER DELETE ON materials BEGIN
                INSERT INTO materials_fts(materials_fts, rowid, title, content, keywords, category)
                VALUES('delete', old.id, old.title, old.content, old.keywords, old.category);
            END;
            CREATE TRIGGER IF NOT EXISTS materials_au AFTER UPDATE ON materials BEGIN
                INSERT INTO materials_fts(materials_fts, rowid, title, content, keywords, category)
                VALUES('delete', old.id, old.title, old.content, old.keywords, old.category);
                INSERT INTO materials_fts(rowid, title, content, keywords, category)
                VALUES (new.id, new.title, new.content, new.keywords, new.category);
            END;

            -- XiaoZhi tokens (MCP endpoints, up to 3 slots)
            CREATE TABLE IF NOT EXISTS xiaozhi_tokens (
                user_id INTEGER NOT NULL,
                slot_number INTEGER NOT NULL DEFAULT 1,
                device_label TEXT NOT NULL DEFAULT 'XiaoZhi 1',
                board_mac TEXT NOT NULL DEFAULT '',
                token_ciphertext TEXT NOT NULL,
                token_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                PRIMARY KEY (user_id, slot_number),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_tokens_hash ON xiaozhi_tokens(token_hash);

            -- Chat history
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                token_hash TEXT,
                source TEXT NOT NULL DEFAULT 'mcp_tool',
                tool_name TEXT NOT NULL,
                slot_number INTEGER NOT NULL DEFAULT 1,
                device_mac TEXT NOT NULL DEFAULT '',
                request_id TEXT NOT NULL DEFAULT '',
                user_message TEXT,
                xiaozhi_answer TEXT,
                request_payload TEXT,
                response_payload TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_chat_owner ON chat_history(owner_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chat_token ON chat_history(token_hash);
            CREATE INDEX IF NOT EXISTS idx_chat_tool ON chat_history(tool_name);

            -- Relay rooms (physical ESP32 relays)
            CREATE TABLE IF NOT EXISTS relay_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                nama_tempat TEXT NOT NULL,
                api_slug TEXT NOT NULL,
                api_token TEXT,
                api_client_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_relay_owner ON relay_rooms(owner_id);
            CREATE INDEX IF NOT EXISTS idx_relay_slug ON relay_rooms(api_slug);

            -- Relay devices (individual relays in rooms)
            CREATE TABLE IF NOT EXISTS relay_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                relay_number INTEGER NOT NULL,
                nama_relay TEXT,
                voice_command_on TEXT,
                voice_command_off TEXT,
                status TEXT NOT NULL DEFAULT 'OFF',
                FOREIGN KEY (room_id) REFERENCES relay_rooms(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_relay_device_room ON relay_devices(room_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_relay_room_num ON relay_devices(room_id, relay_number);

            -- MQTT gateway's latest connection state and a bounded diagnostic history.
            CREATE TABLE IF NOT EXISTS mqtt_gateway_status (
                service TEXT PRIMARY KEY,
                connected INTEGER NOT NULL DEFAULT 0,
                broker_url TEXT NOT NULL DEFAULT '',
                last_event_type TEXT NOT NULL DEFAULT '',
                last_detail TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mqtt_gateway_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                service TEXT NOT NULL DEFAULT 'relay-gateway',
                event_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                connected INTEGER NOT NULL DEFAULT 0,
                broker_url TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                slug TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '',
                cmd_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_mqtt_gateway_events_created
                ON mqtt_gateway_events(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mqtt_gateway_events_type_created
                ON mqtt_gateway_events(event_type, created_at DESC);

            -- Audio queue
            CREATE TABLE IF NOT EXISTS audio_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                title TEXT,
                stream_url TEXT NOT NULL,
                video_url TEXT,
                duration TEXT,
                video_id TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_audio_owner ON audio_queue(owner_id, status);

            -- Registered devices
            CREATE TABLE IF NOT EXISTS registered_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER,
                device_id TEXT NOT NULL,
                device_name TEXT,
                device_type TEXT,
                is_protected INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                last_active_at TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_device_owner ON registered_devices(owner_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_device_id ON registered_devices(device_id);

            -- Board binding history
            CREATE TABLE IF NOT EXISTS board_binding_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_mac TEXT NOT NULL,
                user_id INTEGER,
                username TEXT,
                device_name TEXT,
                device_type TEXT,
                slot_number INTEGER NOT NULL DEFAULT 1,
                request_id TEXT,
                action TEXT NOT NULL DEFAULT 'bind',
                linked_at TEXT NOT NULL,
                last_active_at TEXT NOT NULL,
                unlinked_at TEXT,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                notes TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_board_hist_mac ON board_binding_history(device_mac);
            CREATE INDEX IF NOT EXISTS idx_board_hist_user ON board_binding_history(user_id);

            -- User Playlists
            CREATE TABLE IF NOT EXISTS user_playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                track_number INTEGER NOT NULL DEFAULT 1,
                title TEXT NOT NULL,
                youtube_url TEXT NOT NULL,
                video_id TEXT NOT NULL,
                artist TEXT DEFAULT '',
                duration TEXT DEFAULT '',
                play_count INTEGER NOT NULL DEFAULT 0,
                last_played_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_user_playlists_owner ON user_playlists(owner_id, track_number);
            CREATE INDEX IF NOT EXISTS idx_user_playlists_video ON user_playlists(video_id);
            CREATE INDEX IF NOT EXISTS idx_user_playlists_top ON user_playlists(owner_id, play_count DESC);

            -- Feature settings per user
            CREATE TABLE IF NOT EXISTS feature_settings (
                user_id INTEGER PRIMARY KEY,
                virtual_smarthome_enabled INTEGER NOT NULL DEFAULT 1,
                youtube_music_enabled INTEGER NOT NULL DEFAULT 1,
                is_trial INTEGER NOT NULL DEFAULT 0,
                trial_plays_max INTEGER NOT NULL DEFAULT 0,
                trial_plays_used INTEGER NOT NULL DEFAULT 0,
                trial_unlocked_at TEXT,
                updated_at TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            -- User limits
            CREATE TABLE IF NOT EXISTS user_limits (
                user_id INTEGER PRIMARY KEY,
                max_materials INTEGER NOT NULL DEFAULT 3,
                max_words_per_material INTEGER NOT NULL DEFAULT 6000,
                max_live_apis INTEGER NOT NULL DEFAULT 2,
                max_relay_rooms INTEGER NOT NULL DEFAULT 7,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            -- Reminders
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                sent_at TEXT,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_reminders_owner ON reminders(owner_id, status);
            CREATE INDEX IF NOT EXISTS idx_reminders_scheduled ON reminders(scheduled_at, status);

            -- MCP User Settings (block status and tool toggles)
            CREATE TABLE IF NOT EXISTS mcp_user_settings (
                user_id INTEGER PRIMARY KEY,
                mcp_blocked INTEGER NOT NULL DEFAULT 0,
                blocked_at TEXT,
                blocked_reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            -- MCP Tool Toggles per user
            CREATE TABLE IF NOT EXISTS mcp_tool_toggles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(user_id, tool_name)
            );
            CREATE INDEX IF NOT EXISTS idx_mcp_toggles_user ON mcp_tool_toggles(user_id);

            -- User Persona (Long-Term Preferences & Memory Profiling)
            CREATE TABLE IF NOT EXISTS user_persona (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                category TEXT NOT NULL DEFAULT 'informasi_pribadi',
                preference_key TEXT NOT NULL,
                preference_value TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(owner_id, preference_key)
            );
            CREATE INDEX IF NOT EXISTS idx_persona_owner ON user_persona(owner_id);
            CREATE INDEX IF NOT EXISTS idx_persona_owner_cat ON user_persona(owner_id, category);

            -- Community Chats (Interactive Chat Room with voice notes and replies)
            CREATE TABLE IF NOT EXISTS community_chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                content TEXT,
                msg_type TEXT NOT NULL DEFAULT 'text',
                voice_filename TEXT,
                voice_duration INTEGER DEFAULT 0,
                reply_to_id INTEGER,
                created_at TEXT NOT NULL,
                created_date TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (reply_to_id) REFERENCES community_chats(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_community_chats_created ON community_chats(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_community_chats_date ON community_chats(created_date);
            CREATE INDEX IF NOT EXISTS idx_community_chats_user ON community_chats(user_id);
            CREATE INDEX IF NOT EXISTS idx_community_chats_reply ON community_chats(reply_to_id);

            -- User chat read state (tracking last read message per user for notification badges)
            CREATE TABLE IF NOT EXISTS user_chat_read_state (
                user_id INTEGER PRIMARY KEY,
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
        """)

        # Migration check: Ensure google_id, google_email, and registered_with_google exist in users table
        user_cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "google_id" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN google_id TEXT")
        if "google_email" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN google_email TEXT")
        if "registered_with_google" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN registered_with_google INTEGER NOT NULL DEFAULT 0")
        if "firebase_uid" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN firebase_uid TEXT")
        if "firebase_email" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN firebase_email TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_id ON users(google_id) WHERE google_id IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_users_firebase_uid ON users(firebase_uid)")

        # Migration check: Pastikan xiaozhi_tokens mendukung multi-slot dan board_mac
        try:
            token_cols = [r["name"] for r in conn.execute("PRAGMA table_info(xiaozhi_tokens)").fetchall()]
            if token_cols and "slot_number" not in token_cols:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS xiaozhi_tokens_v2 (
                        user_id INTEGER NOT NULL,
                        slot_number INTEGER NOT NULL DEFAULT 1,
                        device_label TEXT NOT NULL DEFAULT 'XiaoZhi 1',
                        board_mac TEXT NOT NULL DEFAULT '',
                        token_ciphertext TEXT NOT NULL,
                        token_hash TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT,
                        PRIMARY KEY (user_id, slot_number),
                        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                    );
                """)
                conn.execute("""
                    INSERT OR IGNORE INTO xiaozhi_tokens_v2 (user_id, slot_number, device_label, board_mac, token_ciphertext, token_hash, created_at, updated_at)
                    SELECT user_id, 1, 'XiaoZhi 1', '', token_ciphertext, token_hash, created_at, updated_at FROM xiaozhi_tokens;
                """)
                conn.execute("DROP TABLE xiaozhi_tokens;")
                conn.execute("ALTER TABLE xiaozhi_tokens_v2 RENAME TO xiaozhi_tokens;")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tokens_hash ON xiaozhi_tokens(token_hash);")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tokens_user_slot ON xiaozhi_tokens(user_id, slot_number);")
            elif token_cols and "board_mac" not in token_cols:
                conn.execute("ALTER TABLE xiaozhi_tokens ADD COLUMN board_mac TEXT NOT NULL DEFAULT '';")

            # Migration check chat_history
            chat_cols = [r["name"] for r in conn.execute("PRAGMA table_info(chat_history)").fetchall()]
            if chat_cols:
                if "slot_number" not in chat_cols:
                    conn.execute("ALTER TABLE chat_history ADD COLUMN slot_number INTEGER NOT NULL DEFAULT 1;")
                if "device_mac" not in chat_cols:
                    conn.execute("ALTER TABLE chat_history ADD COLUMN device_mac TEXT NOT NULL DEFAULT '';")
                if "request_id" not in chat_cols:
                    conn.execute("ALTER TABLE chat_history ADD COLUMN request_id TEXT NOT NULL DEFAULT '';")

            # Migration check board_binding_history
            bbh_cols = [r["name"] for r in conn.execute("PRAGMA table_info(board_binding_history)").fetchall()]
            if bbh_cols:
                if "slot_number" not in bbh_cols:
                    conn.execute("ALTER TABLE board_binding_history ADD COLUMN slot_number INTEGER NOT NULL DEFAULT 1;")
                if "request_id" not in bbh_cols:
                    conn.execute("ALTER TABLE board_binding_history ADD COLUMN request_id TEXT;")
                if "action" not in bbh_cols:
                    conn.execute("ALTER TABLE board_binding_history ADD COLUMN action TEXT NOT NULL DEFAULT 'bind';")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_board_hist_slot ON board_binding_history(slot_number);")

            # Migration check registered_devices
            rd_cols = [r["name"] for r in conn.execute("PRAGMA table_info(registered_devices)").fetchall()]
            if rd_cols and "is_protected" not in rd_cols:
                conn.execute("ALTER TABLE registered_devices ADD COLUMN is_protected INTEGER NOT NULL DEFAULT 0;")

            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tokens_user_slot ON xiaozhi_tokens(user_id, slot_number);")

            # Migration check Access Plus
            tok_cols = [r["name"] for r in conn.execute("PRAGMA table_info(xiaozhi_tokens)").fetchall()]
            if tok_cols and "is_active" not in tok_cols:
                conn.execute("ALTER TABLE xiaozhi_tokens ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1;")

            pl_cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_playlists)").fetchall()]
            if pl_cols and "is_active" not in pl_cols:
                conn.execute("ALTER TABLE user_playlists ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1;")

            feat_cols = [r["name"] for r in conn.execute("PRAGMA table_info(feature_settings)").fetchall()]
            if feat_cols:
                if "is_trial" not in feat_cols:
                    conn.execute("ALTER TABLE feature_settings ADD COLUMN is_trial INTEGER NOT NULL DEFAULT 0;")
                if "trial_plays_max" not in feat_cols:
                    conn.execute("ALTER TABLE feature_settings ADD COLUMN trial_plays_max INTEGER NOT NULL DEFAULT 0;")
                if "trial_plays_used" not in feat_cols:
                    conn.execute("ALTER TABLE feature_settings ADD COLUMN trial_plays_used INTEGER NOT NULL DEFAULT 0;")
                if "trial_unlocked_at" not in feat_cols:
                    conn.execute("ALTER TABLE feature_settings ADD COLUMN trial_unlocked_at TEXT;")

            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_access_plus_settings (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    mcp_multislot_allowed INTEGER NOT NULL DEFAULT 1,
                    playlist_quota_enabled INTEGER NOT NULL DEFAULT 0,
                    max_playlist_tracks INTEGER NOT NULL DEFAULT 15,
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
        except Exception as exc:
            logger.warning("SQLite xiaozhi_tokens migration error: %s", exc)

        conn.commit()

    # ── User Management ────────────────────────────────────────────────────

    def create_user(self, username: str, password: str) -> Dict[str, Any]:
        username = normalize_username(username)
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
        username = normalize_username(username)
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
            if existing["role"] != "admin" or not verify_password(password, existing["password_hash"]):
                conn.execute(
                    "UPDATE users SET role='admin', password_hash=?, session_version=session_version+1, updated_at=? WHERE id=?",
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

    # ── Categories ─────────────────────────────────────────────────────────

    def _seed_default_categories(self, user_id: int) -> None:
        conn = self._get_conn()
        for name in DEFAULT_CATEGORIES:
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                    (user_id, name, utc_now())
                )
            except sqlite3.IntegrityError:
                pass
        conn.commit()

    def _ensure_live_api_category(self, user_id: int) -> None:
        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                (user_id, LIVE_API_CATEGORY, utc_now())
            )
            conn.commit()
        except sqlite3.IntegrityError:
            pass

    def list_categories(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        self._ensure_live_api_category(owner_id)
        rows = conn.execute(
            "SELECT id, name FROM categories WHERE owner_id = ? ORDER BY name",
            (owner_id,)
        ).fetchall()
        return [{"id": row["id"], "name": row["name"]} for row in rows]

    def add_category(self, owner_id: int, name: str) -> None:
        name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                (owner_id, name, utc_now())
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise ValueError("Kategori sudah ada.")

    def delete_category(self, owner_id: int, category_id: int) -> bool:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT name FROM categories WHERE id = ? AND owner_id = ?",
            (category_id, owner_id)
        ).fetchone()
        if not row:
            return False
        if is_live_api_category(row["name"]):
            raise ValueError("Kategori data dari api bersifat permanen.")
        cursor = conn.execute(
            "DELETE FROM categories WHERE id = ? AND owner_id = ?",
            (category_id, owner_id)
        )
        conn.commit()
        return cursor.rowcount > 0

    def ensure_categories(self, owner_id: int, names: List[str]) -> List[str]:
        self._ensure_live_api_category(owner_id)
        conn = self._get_conn()
        result = []
        for name in names:
            name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
            try:
                conn.execute(
                    "INSERT INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                    (owner_id, name, utc_now())
                )
                result.append(name)
            except sqlite3.IntegrityError:
                result.append(name)
        conn.commit()
        return result

    # ── Materials ──────────────────────────────────────────────────────────

    def list_materials(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC",
            (owner_id,)
        ).fetchall()
        return [self._public_material(row) for row in rows]

    def dashboard_material_page(self, owner_id, query, category, page):
        conn = self._get_conn()
        count_sql, rows_sql, params = material_page_queries("?", owner_id, query, category)
        stats = dict(conn.execute(summary_query("?"), (int(owner_id),)).fetchone())
        total = conn.execute(count_sql, params).fetchone()["total"] if query or category else stats["total"]
        page = clamp_page(total, page)
        rows = conn.execute(rows_sql, (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        return [self._public_material(row) for row in rows], stats, total, page

    def get_material(self, owner_id: int, material_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM materials WHERE id = ? AND owner_id = ?",
            (material_id, owner_id)
        ).fetchone()
        return self._public_material(row) if row else None

    def search_materials(self, owner_id: int, keyword: str, limit: int = 10) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        if not keyword.strip():
            rows = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC LIMIT ?",
                (owner_id, limit)
            ).fetchall()
        else:
            rows = conn.execute("""
                SELECT m.* FROM materials m
                JOIN materials_fts fts ON m.id = fts.rowid
                WHERE m.owner_id = ? AND materials_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """, (owner_id, keyword, limit)).fetchall()
        return [self._public_material(row) for row in rows]

    def find_material_detail(self, owner_id: int, material_id: int, title: str = "", keyword: str = "") -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        if material_id:
            row = conn.execute(
                "SELECT * FROM materials WHERE id = ? AND owner_id = ?",
                (material_id, owner_id)
            ).fetchone()
            if row:
                return self._public_material(row)
        if title:
            row = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? AND LOWER(title) LIKE ? LIMIT 1",
                (owner_id, f"%{title.lower()}%")
            ).fetchone()
            if row:
                return self._public_material(row)
        if keyword:
            rows = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC LIMIT 1",
                (owner_id,)
            ).fetchall()
            if rows:
                return self._public_material(rows[0])
        return None

    def _is_admin(self, owner_id: int) -> bool:
        """Check if user has admin role."""
        conn = self._get_conn()
        row = conn.execute("SELECT role FROM users WHERE id = ?", (owner_id,)).fetchone()
        return bool(row and row["role"] == "admin")

    def _get_user_limits_dict(self, owner_id: int) -> Dict[str, int]:
        """Fetch limit dictionary for user with default fallbacks."""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM user_limits WHERE user_id = ?", (owner_id,)).fetchone()
        limits = dict(USER_LIMIT_DEFAULTS)
        if row:
            limits = {k: dict(row).get(k, v) for k, v in USER_LIMIT_DEFAULTS.items()}
        return limits

    def _enforce_material_limits(self, owner_id: int, content: str = "", api_url: str = "", is_new: bool = True, material_id: int = 0) -> None:
        """Enforce maximum material, word count, and live API limits set by admin."""
        if self._is_admin(owner_id):
            return

        conn = self._get_conn()
        limits = self._get_user_limits_dict(owner_id)

        # 1. Batas total materi
        if is_new:
            max_materials = limits.get("max_materials", 3)
            if max_materials > 0:
                current_materials = conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ?", (owner_id,)).fetchone()[0]
                if current_materials >= max_materials:
                    raise ValueError(f"Batas maksimal materi akun Anda telah tercapai ({max_materials} materi). Hapus materi yang tidak digunakan atau hubungi admin untuk menambah kuota.")

        # 2. Batas kata per materi
        max_words = limits.get("max_words_per_material", 6000)
        if max_words > 0 and content:
            words = count_text_words(content)
            if words > max_words:
                raise ValueError(f"Isi materi terlalu panjang. Maksimal {max_words} kata per materi (saat ini {words} kata).")

        # 3. Batas API realtime
        if api_url:
            max_live_apis = limits.get("max_live_apis", 2)
            if max_live_apis > 0:
                if not is_new and material_id:
                    existing = conn.execute("SELECT source_type FROM materials WHERE id = ? AND owner_id = ?", (material_id, owner_id)).fetchone()
                    if existing and existing["source_type"] == LIVE_API_SOURCE_TYPE:
                        return
                current_apis = conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ? AND source_type = ?", (owner_id, LIVE_API_SOURCE_TYPE)).fetchone()[0]
                if current_apis >= max_live_apis:
                    raise ValueError(f"Batas endpoint API realtime akun Anda telah tercapai ({max_live_apis} endpoint). Hapus API lama atau hubungi admin.")

    def add_material(self, owner_id: int, title: str, category: str, content: str, keywords: str, api_url: str = "") -> int:
        if not is_live_api_category(category):
            api_url = ""
        self._enforce_material_limits(owner_id, content=content, api_url=api_url, is_new=True)
        conn = self._get_conn()
        api_url_ciphertext = encrypt_secret(api_url) if api_url else None
        source_type = LIVE_API_SOURCE_TYPE if api_url else None
        cursor = conn.execute(
            """INSERT INTO materials (owner_id, title, category, content, keywords, source_type, api_url_ciphertext, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (owner_id, title, category, content, keywords, source_type, api_url_ciphertext, utc_now(), utc_now())
        )
        conn.commit()
        last_id = cursor.lastrowid
        try:
            from xiaozhi.services.sse_service import broadcast_material_event
            broadcast_material_event(int(owner_id), "material_created", {
                "action": "create",
                "material": {
                    "id": last_id,
                    "title": title.strip(),
                    "category": category.strip(),
                    "content": content.strip(),
                    "keywords": keywords.strip(),
                    "api_url": api_url.strip(),
                    "source_type": source_type,
                },
                "message": f"Materi '{title.strip()}' berhasil disimpan.",
            })
        except Exception:
            pass
        return last_id

    def update_material(self, owner_id: int, material_id: int, title: str, category: str, content: str, keywords: str, api_url: str = "") -> bool:
        if not is_live_api_category(category):
            api_url = ""
        self._enforce_material_limits(owner_id, content=content, api_url=api_url, is_new=False, material_id=material_id)
        conn = self._get_conn()
        api_url_ciphertext = encrypt_secret(api_url) if api_url else None
        source_type = LIVE_API_SOURCE_TYPE if api_url else None
        cursor = conn.execute(
            """UPDATE materials SET title=?, category=?, content=?, keywords=?, source_type=?, api_url_ciphertext=?, updated_at=?
               WHERE id=? AND owner_id=?""",
            (title, category, content, keywords, source_type, api_url_ciphertext, utc_now(), material_id, owner_id)
        )
        conn.commit()
        affected = cursor.rowcount > 0
        if affected:
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_updated", {
                    "action": "update",
                    "material_id": int(material_id),
                    "material": {
                        "id": int(material_id),
                        "title": title.strip(),
                        "category": category.strip(),
                        "content": content.strip(),
                        "keywords": keywords.strip(),
                        "api_url": api_url.strip(),
                        "source_type": source_type,
                    },
                    "message": f"Materi '{title.strip()}' berhasil diperbarui.",
                })
            except Exception:
                pass
        return affected

    def delete_material(self, owner_id: int, material_id: int) -> bool:
        conn = self._get_conn()
        cursor = conn.execute("DELETE FROM materials WHERE id = ? AND owner_id = ?", (material_id, owner_id))
        conn.commit()
        affected = cursor.rowcount > 0
        if affected:
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_deleted", {
                    "action": "delete",
                    "material_id": int(material_id),
                    "message": "Materi berhasil dihapus.",
                })
            except Exception:
                pass
        return affected

    def list_live_api_materials(self, owner_id: int, keyword: str = "", limit: int = 5) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM materials WHERE owner_id = ? AND source_type = ? ORDER BY id DESC LIMIT ?",
            (owner_id, LIVE_API_SOURCE_TYPE, limit)
        ).fetchall()
        return [self._public_material(row) for row in rows]

    def list_material_database(self, owner_id: int, keyword: str = "", category: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        query = "SELECT * FROM materials WHERE owner_id = ?"
        params = [owner_id]
        if category:
            query += " AND LOWER(category) = ?"
            params.append(category.lower())
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [self._public_material(row) for row in rows]

    def _public_material(self, row) -> Dict[str, Any]:
        if isinstance(row, sqlite3.Row):
            row = dict(row)
        api_url = ""
        if row.get("api_url_ciphertext"):
            api_url = decrypt_secret(row["api_url_ciphertext"]) or ""
        masked_api = mask_secret(api_url) if api_url else ""
        return {
            "id": row["id"],
            "title": row.get("title", ""),
            "category": row.get("category", ""),
            "content": row.get("content", ""),
            "keywords": row.get("keywords", ""),
            "owner_id": row.get("owner_id", 0),
            "source_type": row.get("source_type", ""),
            "api_url": api_url,
            "masked_api_url": masked_api,
            "api_label": masked_api,
        }

    # ── XiaoZhi Tokens (MCP, Maksimal 3 Slot per Akun) ─────────────────────

    def set_xiaozhi_token(self, owner_id: int, token: str, slot: int = 1, device_label: str = "", request_id: str = "") -> None:
        slot_num = int(slot or 1)
        if slot_num < 1 or slot_num > 3:
            raise ValueError("Slot token XiaoZhi hanya diizinkan untuk Slot 1, 2, atau 3.")
        encrypted = encrypt_secret(token.strip())
        token_hash = xiaozhi_token_hash(token.strip())
        now = utc_now()
        conn = self._get_conn()
        existing = conn.execute(
            "SELECT token_hash, board_mac, device_label FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?",
            (owner_id, slot_num)
        ).fetchone()

        u_row = conn.execute("SELECT username FROM users WHERE id = ?", (owner_id,)).fetchone()
        username = u_row["username"] if u_row else f"user_{owner_id}"
        default_label = f"{username} - Slot 1" if slot_num == 1 else f"XiaoZhi {slot_num}"
        label_clean = (device_label or "").strip()[:60] or (existing["device_label"] if existing else "") or default_label

        new_board_mac = ""
        if existing:
            if existing["token_hash"] == token_hash:
                new_board_mac = existing["board_mac"] or ""
            else:
                new_board_mac = ""
        else:
            new_board_mac = ""

        conn.execute("""
            INSERT INTO xiaozhi_tokens (user_id, slot_number, device_label, board_mac, token_ciphertext, token_hash, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, slot_number) DO UPDATE SET
                device_label=excluded.device_label,
                board_mac=excluded.board_mac,
                token_ciphertext=excluded.token_ciphertext,
                token_hash=excluded.token_hash,
                updated_at=excluded.updated_at
        """, (owner_id, slot_num, label_clean, new_board_mac, encrypted, token_hash, now, now))
        conn.commit()

    def bind_board_to_slot(self, owner_id: int, slot: int = 1, device_mac: str = "", request_id: str = "") -> Dict[str, Any]:
        """Kunci board hardware MAC ke slot tertentu secara read-only (anti-spoofing)."""
        norm_mac = normalize_mac_address(device_mac)
        if not norm_mac:
            return {"success": False, "detail": "Format MAC address tidak valid."}
        slot_num = int(slot or 1)
        now = utc_now()
        conn = self._get_conn()
        row = conn.execute(
            "SELECT board_mac, device_label FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?",
            (owner_id, slot_num)
        ).fetchone()
        if not row:
            return {"success": False, "detail": f"Slot {slot_num} belum tersimpan endpoint MCP."}

        current_mac = (row["board_mac"] or "").strip().upper()
        label = row["device_label"] or f"Slot {slot_num}"
        if current_mac and current_mac != norm_mac:
            return {
                "success": False,
                "detail": f"Slot {slot_num} ({label}) telah terkunci ke board MAC {current_mac}. Lepaskan board terlebih dahulu.",
                "current_mac": current_mac,
                "is_locked": True,
            }

        u_row = conn.execute("SELECT username FROM users WHERE id = ?", (int(owner_id),)).fetchone()
        username = u_row["username"] if u_row else f"user_{owner_id}"

        # Validasi: Jika MAC ini sedang aktif terkunci pada slot user lain, tolak agar tidak terbajak!
        active_other = conn.execute(
            """
            SELECT user_id, slot_number FROM xiaozhi_tokens
            WHERE user_id != ? AND (LOWER(board_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(board_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
              AND COALESCE(is_active, 1) = 1
            LIMIT 1
            """,
            (int(owner_id), norm_mac, norm_mac)
        ).fetchone()
        if active_other:
            return {
                "success": False,
                "detail": f"Board {norm_mac} sedang aktif tertaut pada akun user lain (ID: {active_other['user_id']}). Lepaskan terlebih dahulu dari akun tersebut.",
            }

        conn.execute(
            "UPDATE xiaozhi_tokens SET board_mac = ?, updated_at = ? WHERE user_id = ? AND slot_number = ?",
            (norm_mac, now, owner_id, slot_num)
        )

        # Cek apakah sudah ada riwayat aktif untuk user ini
        hist_active = conn.execute(
            """
            SELECT id FROM board_binding_history
            WHERE (LOWER(device_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
              AND user_id = ? AND status = 'ACTIVE'
            LIMIT 1
            """,
            (norm_mac, norm_mac, int(owner_id))
        ).fetchone()
        if not hist_active:
            conn.execute(
                """
                INSERT INTO board_binding_history 
                (device_mac, user_id, username, device_name, device_type, slot_number, request_id, action, linked_at, last_active_at, status, notes, created_at)
                VALUES (?, ?, ?, ?, 'ESP32_SLOT', ?, ?, 'bind', ?, ?, 'ACTIVE', ?, ?)
                """,
                (norm_mac, int(owner_id), username, label, slot_num, request_id or "", now, now, f"Terkunci ke Slot {slot_num} ({label})", now)
            )

        # Pastikan registered_devices terhubung ke owner_id ini
        dev_exist = conn.execute(
            "SELECT id FROM registered_devices WHERE LOWER(device_id) = ? OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = ?",
            (norm_mac.lower(), norm_mac.lower())
        ).fetchone()
        if dev_exist:
            conn.execute(
                """
                UPDATE registered_devices
                SET owner_id = ?, status = 'ACTIVE', last_active_at = ?
                WHERE LOWER(device_id) = ? OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = ?
                """,
                (int(owner_id), now, norm_mac.lower(), norm_mac.lower())
            )
        else:
            conn.execute(
                """
                INSERT INTO registered_devices (owner_id, device_id, device_name, device_type, is_protected, status, created_at, last_active_at)
                VALUES (?, ?, ?, 'esp32', 0, 'ACTIVE', ?, ?)
                """,
                (int(owner_id), norm_mac, label, now, now)
            )
        conn.commit()
        return {"success": True, "slot": slot_num, "board_mac": norm_mac, "label": label, "is_locked": True, "request_id": request_id}

    def detach_board_from_slot(self, owner_id: int, slot: int = 1, request_id: str = "") -> Dict[str, Any]:
        slot_num = int(slot or 1)
        now = utc_now()
        conn = self._get_conn()
        row = conn.execute(
            "SELECT board_mac, device_label FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?",
            (owner_id, slot_num)
        ).fetchone()
        if not row or not row["board_mac"]:
            return {"success": False, "detail": f"Tidak ada board yang tertaut pada Slot {slot_num}."}
        old_mac = row["board_mac"]
        conn.execute(
            "UPDATE xiaozhi_tokens SET board_mac = '', updated_at = ? WHERE user_id = ? AND slot_number = ?",
            (now, owner_id, slot_num)
        )
        conn.execute(
            """
            UPDATE board_binding_history
            SET unlinked_at = ?, status = 'DETACHED',
                notes = COALESCE(notes, '') || ' | Dilepas dari Slot ' || ? || ' [Req: ' || ? || ']'
            WHERE user_id = ? AND (LOWER(device_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', ''))) AND status = 'ACTIVE'
            """,
            (now, str(slot_num), request_id or "manual", int(owner_id), old_mac, old_mac)
        )
        conn.execute(
            """
            UPDATE registered_devices
            SET owner_id = NULL, status = 'DETACHED', last_active_at = ?
            WHERE (LOWER(device_id) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
              AND owner_id = ?
            """,
            (now, old_mac, old_mac, int(owner_id))
        )
        conn.commit()
        return {"success": True, "slot": slot_num, "detached": True, "device_mac": old_mac, "request_id": request_id}

    def update_slot_label(self, owner_id: int, slot: int = 1, device_label: str = "", request_id: str = "") -> bool:
        slot_num = int(slot or 1)
        label_clean = (device_label or "").strip()[:60] or f"Slot {slot_num}"
        now = utc_now()
        conn = self._get_conn()
        cur = conn.execute(
            "UPDATE xiaozhi_tokens SET device_label = ?, updated_at = ? WHERE user_id = ? AND slot_number = ?",
            (label_clean, now, owner_id, slot_num)
        )
        conn.commit()
        return cur.rowcount > 0

    def get_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None) -> Optional[str]:
        conn = self._get_conn()
        if slot is not None:
            row = conn.execute(
                "SELECT token_ciphertext FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?",
                (owner_id, int(slot))
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT token_ciphertext FROM xiaozhi_tokens WHERE user_id = ? ORDER BY slot_number ASC LIMIT 1",
                (owner_id,)
            ).fetchone()
        if not row:
            return None
        return decrypt_secret(row["token_ciphertext"])

    def get_xiaozhi_token_info(self, owner_id: int, slot: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        if slot is not None:
            row = conn.execute(
                "SELECT * FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?",
                (owner_id, int(slot))
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM xiaozhi_tokens WHERE user_id = ? ORDER BY slot_number ASC LIMIT 1",
                (owner_id,)
            ).fetchone()
        if not row:
            return None
        r = dict(row)
        token = decrypt_secret(r["token_ciphertext"])
        slot_num = int(r.get("slot_number", 1) or 1)
        board_mac = (r.get("board_mac") or "").strip().upper()
        return {
            "slot_number": slot_num,
            "device_label": r.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
            "board_mac": board_mac,
            "is_locked": bool(board_mac),
            "is_active": bool(r.get("is_active", 1)),
            "token_hash": r["token_hash"],
            "preview": f"{token[:4]}...{token[-4:]}" if token and len(token) > 8 else token,
            "created_at": r.get("created_at", ""),
            "updated_at": r.get("updated_at", ""),
        }

    def list_user_xiaozhi_tokens(self, owner_id: int) -> List[Dict[str, Any]]:
        """List all active token slots (up to 3) for a specific user."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM xiaozhi_tokens WHERE user_id = ? ORDER BY slot_number ASC",
            (owner_id,)
        ).fetchall()
        result = []
        for row in rows:
            r = dict(row)
            token = decrypt_secret(r["token_ciphertext"])
            slot_num = int(r.get("slot_number", 1) or 1)
            board_mac = (r.get("board_mac") or "").strip().upper()
            result.append({
                "slot_number": slot_num,
                "device_label": r.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
                "board_mac": board_mac,
                "is_locked": bool(board_mac),
                "is_active": bool(r.get("is_active", 1)),
                "preview": f"{token[:4]}...{token[-4:]}" if token and len(token) > 8 else token,
                "token_hash": r["token_hash"],
                "created_at": r.get("created_at", ""),
                "updated_at": r.get("updated_at", ""),
            })
        return result

    def delete_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None, request_id: str = "") -> bool:
        now = utc_now()
        conn = self._get_conn()
        if slot is not None:
            row = conn.execute("SELECT board_mac FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?", (owner_id, int(slot))).fetchone()
            if row and row["board_mac"]:
                b_mac = row["board_mac"]
                conn.execute(
                    """
                    UPDATE board_binding_history
                    SET unlinked_at = ?, status = 'UNLINKED',
                        notes = COALESCE(notes, '') || ' | Slot ' || ? || ' dihapus [Req: ' || ? || ']'
                    WHERE user_id = ? AND (LOWER(device_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', ''))) AND status = 'ACTIVE'
                    """,
                    (now, str(slot), request_id or "delete_slot", int(owner_id), b_mac, b_mac)
                )
                conn.execute(
                    """
                    UPDATE registered_devices
                    SET owner_id = NULL, status = 'DETACHED', last_active_at = ?
                    WHERE (LOWER(device_id) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
                      AND owner_id = ?
                    """,
                    (now, b_mac, b_mac, int(owner_id))
                )
            cursor = conn.execute("DELETE FROM xiaozhi_tokens WHERE user_id = ? AND slot_number = ?", (owner_id, int(slot)))
        else:
            rows = conn.execute("SELECT board_mac FROM xiaozhi_tokens WHERE user_id = ?", (owner_id,)).fetchall()
            for r in rows:
                if r["board_mac"]:
                    b_mac = r["board_mac"]
                    conn.execute(
                        """
                        UPDATE board_binding_history
                        SET unlinked_at = ?, status = 'UNLINKED',
                            notes = COALESCE(notes, '') || ' | Semua slot dihapus [Req: ' || ? || ']'
                        WHERE user_id = ? AND (LOWER(device_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', ''))) AND status = 'ACTIVE'
                        """,
                        (now, request_id or "delete_all", int(owner_id), b_mac, b_mac)
                    )
                    conn.execute(
                        """
                        UPDATE registered_devices
                        SET owner_id = NULL, status = 'DETACHED', last_active_at = ?
                        WHERE (LOWER(device_id) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
                          AND owner_id = ?
                        """,
                        (now, b_mac, b_mac, int(owner_id))
                    )
            cursor = conn.execute("DELETE FROM xiaozhi_tokens WHERE user_id = ?", (owner_id,))
        conn.commit()
        # Periksa sisa slot
        rem = conn.execute("SELECT COUNT(*) FROM xiaozhi_tokens WHERE user_id = ?", (owner_id,)).fetchone()[0]
        if rem == 0:
            try:
                self.detach_user_devices(int(owner_id), reason="Semua slot MCP Xiaozhi diputus / dihapus")
            except Exception as exc:
                logger.warning("Gagal detach devices sqlite user %s: %s", owner_id, exc)
        return cursor.rowcount > 0

    def delete_xiaozhi_token_by_hash(self, token: str) -> bool:
        token_hash = xiaozhi_token_hash(token)
        now = utc_now()
        conn = self._get_conn()
        row = conn.execute("SELECT user_id, board_mac FROM xiaozhi_tokens WHERE token_hash = ?", (token_hash,)).fetchone()
        target_user = row["user_id"] if row else None
        if row and row["board_mac"] and target_user:
            b_mac = row["board_mac"]
            conn.execute(
                """
                UPDATE board_binding_history
                SET unlinked_at = ?, status = 'UNLINKED', notes = COALESCE(notes, '') || ' | Token hash dihapus'
                WHERE user_id = ? AND (LOWER(device_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', ''))) AND status = 'ACTIVE'
                """,
                (now, int(target_user), b_mac, b_mac)
            )
            conn.execute(
                """
                UPDATE registered_devices
                SET owner_id = NULL, status = 'DETACHED', last_active_at = ?
                WHERE (LOWER(device_id) = LOWER(?) OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
                  AND owner_id = ?
                """,
                (now, b_mac, b_mac, int(target_user))
            )
        cursor = conn.execute("DELETE FROM xiaozhi_tokens WHERE token_hash = ?", (token_hash,))
        conn.commit()
        if target_user:
            try:
                rem = conn.execute("SELECT COUNT(*) FROM xiaozhi_tokens WHERE user_id = ?", (target_user,)).fetchone()[0]
                if rem == 0:
                    self.detach_user_devices(int(target_user), reason="MCP Token dihapus by hash")
            except Exception as exc:
                logger.warning("Gagal detach devices sqlite user %s: %s", target_user, exc)
        return cursor.rowcount > 0

    def list_xiaozhi_tokens(self) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM xiaozhi_tokens ORDER BY user_id, slot_number").fetchall()
        result = []
        for row in rows:
            r = dict(row)
            token = decrypt_secret(r["token_ciphertext"])
            if token:
                slot_num = int(r.get("slot_number", 1) or 1)
                result.append({
                    "user_id": r["user_id"],
                    "slot_number": slot_num,
                    "device_label": r.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
                    "board_mac": r.get("board_mac") or "",
                    "token": token,
                    "token_hash": r["token_hash"],
                    "is_active": bool(r.get("is_active", 1)),
                })
        return result

    def find_user_by_mcp_token(self, token: str) -> Optional[Dict[str, Any]]:
        token_hash = xiaozhi_token_hash(token)
        conn = self._get_conn()
        row = conn.execute("""
            SELECT t.user_id, t.slot_number, t.device_label, t.created_at, u.username, u.role
            FROM xiaozhi_tokens t
            JOIN users u ON t.user_id = u.id
            WHERE t.token_hash = ?
        """, (token_hash,)).fetchone()
        if not row:
            return None
        return dict(row)

    # ── Chat History ───────────────────────────────────────────────────────

    def add_chat_history(
        self,
        owner_id: int,
        *,
        source: str = "mcp_tool",
        tool_name: str,
        user_message: str = "",
        xiaozhi_answer: str = "",
        request_payload: Any = None,
        response_payload: Any = None,
        token_hash: str = "",
        slot_number: int = 1,
        device_mac: str = "",
        request_id: str = "",
    ) -> Dict[str, Any]:
        conn = self._get_conn()
        req_json = json.dumps(request_payload, default=str) if request_payload is not None else None
        res_json = json.dumps(response_payload, default=str) if response_payload is not None else None
        slot_num = int(slot_number or 1)
        clean_mac = (device_mac or "").strip().upper()
        clean_req_id = (request_id or "").strip()
        now = utc_now()
        cur = conn.execute(
            """INSERT INTO chat_history (owner_id, token_hash, source, tool_name, user_message, xiaozhi_answer, request_payload, response_payload, slot_number, device_mac, request_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (owner_id, token_hash or None, source, tool_name, user_message, xiaozhi_answer,
             req_json, res_json, slot_num, clean_mac, clean_req_id, now)
        )
        conn.commit()
        inserted_id = cur.lastrowid or 0
        record = {
            "id": inserted_id,
            "owner_id": int(owner_id),
            "token_hash": token_hash or "",
            "source": source,
            "tool_name": tool_name,
            "user_message": user_message,
            "xiaozhi_answer": xiaozhi_answer,
            "request_payload": req_json,
            "response_payload": res_json,
            "slot_number": slot_num,
            "device_mac": clean_mac,
            "request_id": clean_req_id,
            "created_at": now,
        }
        try:
            from xiaozhi.services.sse_service import broadcast_chat_history
            broadcast_chat_history(owner_id, record, event_type="new_chat")
        except Exception:
            pass
        return record

    def upsert_chat_transcript(
        self,
        owner_id: int,
        *,
        tool_name: str,
        user_message: str = "",
        xiaozhi_answer: str = "",
        payload: Any = None,
        response_payload: Any = None,
        token_hash: str = "",
        slot_number: int = 1,
        device_mac: str = "",
        request_id: str = "",
    ) -> Dict[str, Any]:
        user_message = str(user_message or "").strip()
        xiaozhi_answer = str(xiaozhi_answer or "").strip()
        res_json = json.dumps(response_payload, default=str) if response_payload is not None else None
        req_json = json.dumps(payload, default=str) if payload is not None else None
        slot_num = int(slot_number or 1)
        clean_mac = (device_mac or "").strip().upper()
        clean_req_id = (request_id or "").strip()

        if xiaozhi_answer and not user_message:
            conn = self._get_conn()
            pending = None
            if clean_req_id:
                pending = conn.execute(
                    """SELECT id, user_message, request_payload, created_at
                       FROM chat_history
                       WHERE owner_id = ? AND request_id = ? AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                       ORDER BY id DESC LIMIT 1""",
                    (owner_id, clean_req_id)
                ).fetchone()
            if not pending:
                if slot_num == 1:
                    pending = conn.execute(
                        """SELECT id, user_message, request_payload, created_at
                           FROM chat_history
                           WHERE owner_id = ? AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0) AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                           ORDER BY id DESC LIMIT 1""",
                        (owner_id,)
                    ).fetchone()
                else:
                    pending = conn.execute(
                        """SELECT id, user_message, request_payload, created_at
                           FROM chat_history
                           WHERE owner_id = ? AND slot_number = ? AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                           ORDER BY id DESC LIMIT 1""",
                        (owner_id, slot_num)
                    ).fetchone()
            if pending:
                p_id = pending["id"]
                conn.execute(
                    """UPDATE chat_history
                       SET xiaozhi_answer = ?,
                           response_payload = COALESCE(?, response_payload),
                           token_hash = COALESCE(?, token_hash),
                           slot_number = ?,
                           device_mac = CASE WHEN ? != '' THEN ? ELSE device_mac END,
                           request_id = CASE WHEN ? != '' THEN ? ELSE request_id END
                       WHERE id = ?""",
                    (xiaozhi_answer, res_json, token_hash or None, slot_num, clean_mac, clean_mac, clean_req_id, clean_req_id, p_id)
                )
                conn.commit()
                updated_row = conn.execute("SELECT * FROM chat_history WHERE id = ?", (p_id,)).fetchone()
                if updated_row:
                    rec = dict(updated_row)
                    try:
                        from xiaozhi.services.sse_service import broadcast_chat_history
                        broadcast_chat_history(owner_id, rec, event_type="update_chat")
                    except Exception:
                        pass
                    return rec

        return self.add_chat_history(
            owner_id,
            source="chat_transcript",
            tool_name=tool_name,
            user_message=user_message,
            xiaozhi_answer=xiaozhi_answer,
            request_payload=payload,
            response_payload=response_payload,
            token_hash=token_hash,
            slot_number=slot_num,
            device_mac=clean_mac,
            request_id=clean_req_id,
        )

    def list_chat_history(
        self,
        owner_id: int,
        query: str = "",
        limit: int = 100,
        token_hash: str = "",
        semantic: bool = False,
        date: str = "",
        offset: int = 0,
        tool_name: str = "",
        slot_number: Optional[int] = None,
        device_mac: str = "",
        strict_slot: bool = False,
    ) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]

        if date:
            sql += " AND DATE(created_at) = ?"
            params.append(date)

        if slot_number is not None:
            if strict_slot:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
            elif int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)

        if tool_name:
            sql += " AND tool_name = ?"
            params.append(tool_name)

        if device_mac:
            sql += " AND UPPER(device_mac) = ?"
            params.append(device_mac.strip().upper())

        # If semantic search is requested and query is provided, fetch a broader window and rank semantically
        if semantic and query.strip():
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(max(limit * 20, 250))
            rows = conn.execute(sql, params).fetchall()
            records = [dict(row) for row in rows]
            try:
                from xiaozhi.services.semantic_memory_service import rank_chat_history_semantically
                return rank_chat_history_semantically(query.strip(), records, top_k=limit)
            except Exception as e:
                logger.warning("Fallback semantic search to standard filter: %s", e)

        if query:
            sql += " AND (user_message LIKE ? OR xiaozhi_answer LIKE ?)"
            params.extend([f"%{query}%", f"%{query}%"])
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def chat_history_dates(self, owner_id: int, token_hash: str = "", slot_number: Optional[int] = None) -> List[Dict[str, Any]]:
        """Ambil daftar tanggal yang punya chat, dengan jumlah per hari."""
        conn = self._get_conn()
        sql = "SELECT DATE(created_at) as date, COUNT(*) as count FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if slot_number is not None:
            if int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)
        sql += " GROUP BY DATE(created_at) ORDER BY DATE(created_at) DESC LIMIT 60"
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def chat_history_stats(self, owner_id: int, token_hash: str = "", date: str = "", slot_number: Optional[int] = None) -> Dict[str, Any]:
        conn = self._get_conn()
        sql = "SELECT COUNT(*) as total FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if date:
            sql += " AND DATE(created_at) = ?"
            params.append(date)
        if slot_number is not None:
            if int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)
        row = conn.execute(sql, params).fetchone()
        return {"total": row["total"] if row else 0}

    def clear_chat_history(self, owner_id: int, slot_number: Optional[int] = None) -> int:
        conn = self._get_conn()
        if slot_number is None:
            cursor = conn.execute("DELETE FROM chat_history WHERE owner_id = ?", (owner_id,))
        else:
            cursor = conn.execute(
                "DELETE FROM chat_history WHERE owner_id = ? AND slot_number = ?",
                (owner_id, int(slot_number)),
            )
        conn.commit()
        return cursor.rowcount

    def get_chat_history_item(self, chat_id: int, owner_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM chat_history WHERE id = ?"
        params: List[Any] = [int(chat_id)]
        if owner_id is not None:
            sql += " AND owner_id = ?"
            params.append(int(owner_id))
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def find_chat_compaction_candidates(
        self,
        older_than_days: int = 7,
        min_size_bytes: int = 2048,
        limit: int = 50,
        owner_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = '''
            SELECT id, owner_id, slot_number, tool_name, request_payload, response_payload, created_at
            FROM chat_history
            WHERE created_at <= datetime('now', '-' || ? || ' days')
              AND (
                (length(COALESCE(request_payload, '')) >= ? AND request_payload NOT LIKE '%"_archived": true%')
                OR
                (length(COALESCE(response_payload, '')) >= ? AND response_payload NOT LIKE '%"_archived": true%')
              )
        '''
        params: List[Any] = [int(older_than_days), int(min_size_bytes), int(min_size_bytes)]
        if owner_id is not None:
            sql += " AND owner_id = ?"
            params.append(int(owner_id))
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def update_chat_payloads(
        self,
        chat_id: int,
        owner_id: int,
        request_payload: Optional[Any] = None,
        response_payload: Optional[Any] = None,
    ) -> bool:
        conn = self._get_conn()
        updates = []
        params: List[Any] = []
        if request_payload is not None:
            updates.append("request_payload = ?")
            params.append(json.dumps(request_payload, default=str) if not isinstance(request_payload, str) else request_payload)
        if response_payload is not None:
            updates.append("response_payload = ?")
            params.append(json.dumps(response_payload, default=str) if not isinstance(response_payload, str) else response_payload)
        if not updates:
            return False
        params.extend([int(chat_id), int(owner_id)])
        sql = f"UPDATE chat_history SET {', '.join(updates)} WHERE id = ? AND owner_id = ?"
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0

    def delete_chat_history_item(self, owner_id: int, chat_id: int) -> bool:
        conn = self._get_conn()
        cursor = conn.execute("DELETE FROM chat_history WHERE id = ? AND owner_id = ?", (chat_id, owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def get_today_users_activity(self, today_date: str = "") -> Dict[int, Dict[str, Any]]:
        """Ambil ringkasan aktivitas user hari ini (stream youtube, mcp tools yang terpanggil)."""
        if not today_date:
            from datetime import datetime, timezone, timedelta
            wib = timezone(timedelta(hours=7))
            today_date = datetime.now(wib).strftime("%Y-%m-%d")
        conn = self._get_conn()
        activity: Dict[int, Dict[str, Any]] = {}

        # 1. Chat history
        sql_chat = """
            SELECT owner_id, tool_name, source, user_message, xiaozhi_answer, created_at
            FROM chat_history
            WHERE (DATE(created_at) = ? OR created_at LIKE ?)
            ORDER BY id DESC
        """
        rows = conn.execute(sql_chat, (today_date, f"{today_date}%")).fetchall()
        for r in rows:
            uid = int(r["owner_id"]) if r["owner_id"] is not None else 0
            if not uid:
                continue
            if uid not in activity:
                activity[uid] = {
                    "tools_count": 0,
                    "youtube_count": 0,
                    "tools_list": [],
                    "last_tool": "",
                    "last_song": "",
                    "last_activity_time": "",
                    "last_activity_raw": "",
                    "last_message_preview": "",
                }
            tname = str(r["tool_name"] or "").strip()
            source = str(r["source"] or "").strip()
            is_yt = ("youtube" in tname.lower()) or ("youtube" in source.lower()) or ("audio" in tname.lower()) or ("playlist" in tname.lower())
            if is_yt:
                activity[uid]["youtube_count"] += 1
            if tname:
                activity[uid]["tools_count"] += 1
                if tname not in activity[uid]["tools_list"]:
                    activity[uid]["tools_list"].append(tname)
            if not activity[uid]["last_tool"] and tname:
                activity[uid]["last_tool"] = tname
            raw_time = str(r["created_at"] or "")
            if raw_time and raw_time > activity[uid].get("last_activity_raw", ""):
                activity[uid]["last_activity_raw"] = raw_time
                activity[uid]["last_activity_time"] = raw_time[11:16] if len(raw_time) >= 16 else raw_time
            if not activity[uid]["last_message_preview"]:
                msg = str(r["user_message"] or r["xiaozhi_answer"] or "")
                if msg:
                    activity[uid]["last_message_preview"] = msg[:60]

        # 2. Audio queue
        try:
            sql_audio = """
                SELECT owner_id, title, video_id, status, created_at
                FROM audio_queue
                WHERE (DATE(created_at) = ? OR created_at LIKE ?)
                ORDER BY id DESC
            """
            audio_rows = conn.execute(sql_audio, (today_date, f"{today_date}%")).fetchall()
            for a in audio_rows:
                uid = int(a["owner_id"]) if a["owner_id"] is not None else 0
                if not uid:
                    continue
                if uid not in activity:
                    activity[uid] = {
                        "tools_count": 0,
                        "youtube_count": 0,
                        "tools_list": [],
                        "last_tool": "",
                        "last_song": "",
                        "last_activity_time": "",
                        "last_activity_raw": "",
                        "last_message_preview": "",
                    }
                activity[uid]["youtube_count"] += 1
                if not activity[uid]["last_song"] and a["title"]:
                    activity[uid]["last_song"] = str(a["title"])
                raw_time = str(a["created_at"] or "")
                if raw_time and raw_time > activity[uid].get("last_activity_raw", ""):
                    activity[uid]["last_activity_raw"] = raw_time
                    activity[uid]["last_activity_time"] = raw_time[11:16] if len(raw_time) >= 16 else raw_time
        except Exception:
            pass

        return activity

    def get_daily_activity_monitor(
        self,
        target_date: str = "",
        owner_id: Optional[int] = None,
        activity_type: str = "all",
        search_query: str = "",
        limit: int = 500,
        status_filter: str = "all",
        range_filter: str = "1d",
        tool_filter: str = "",
    ) -> Dict[str, Any]:
        """Ambil detail aktivitas per hari atau rentang 7 hari (panggilan tool lengkap status sukses/gagal, ranking tools 1 minggu, lagu youtube) di SQLite."""
        import re
        import json
        from datetime import datetime, timezone, timedelta

        wib = timezone(timedelta(hours=7))
        now_wib = datetime.now(wib)
        if not target_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", str(target_date).strip()):
            target_date = now_wib.strftime("%Y-%m-%d")
        else:
            target_date = str(target_date).strip()

        is_7d_range = str(range_filter).strip().lower() in ["7d", "week", "seminggu", "7_days"]
        search_clean = str(search_query or "").strip()
        search_pattern = f"%{search_clean}%" if search_clean else ""

        def _parse_tool_action_status(response_payload: Any, xiaozhi_answer: str = "") -> Tuple[str, str, str]:
            resp_obj = None
            if isinstance(response_payload, dict):
                resp_obj = response_payload
            elif isinstance(response_payload, str) and response_payload.strip():
                try:
                    resp_obj = json.loads(response_payload)
                except Exception:
                    resp_obj = None

            if isinstance(resp_obj, dict):
                if resp_obj.get("is_error") is True:
                    err = str(resp_obj.get("error") or resp_obj.get("message") or resp_obj.get("detail") or "Eksekusi tool error")
                    return "failed", "GAGAL", err
                if resp_obj.get("success") is False:
                    err = str(resp_obj.get("message") or resp_obj.get("error") or resp_obj.get("detail") or "Eksekusi tool gagal")
                    return "failed", "GAGAL", err
                if str(resp_obj.get("status", "")).lower() in ["error", "failed", "gagal"]:
                    err = str(resp_obj.get("message") or resp_obj.get("error") or resp_obj.get("detail") or "Status failed")
                    return "failed", "GAGAL", err
                if resp_obj.get("error"):
                    return "failed", "GAGAL", str(resp_obj.get("error"))
                return "success", "BERHASIL", ""

            ans_check = str(xiaozhi_answer or "").lower()
            if any(k in ans_check for k in ["gagal", "terjadi kesalahan saat", "belum ada koneksi xiaozhi", "error:"]):
                return "failed", "GAGAL", str(xiaozhi_answer)[:140]

            return "success", "BERHASIL", ""

        def _normalize_music_status(raw_status: str) -> Tuple[str, str, str]:
            s = str(raw_status or "pending").strip().lower()
            if s in ["error", "failed"]:
                return "failed", "GAGAL", "Audio stream gagal diputar / error stream"
            elif s in ["playing", "memutar"]:
                return "playing", "MEMUTAR", "Sedang diputar ke perangkat speaker"
            elif s in ["done", "played", "completed", "selesai"]:
                return "completed", "SELESAI", "Lagu selesai diputar"
            elif s in ["stopped", "berhenti"]:
                return "stopped", "BERHENTI", "Pemutaran dihentikan pengguna"
            elif s in ["cancelled", "dibatalkan"]:
                return "cancelled", "DIBATALKAN", "Antrean lagu dibatalkan"
            else:
                return "pending", "ANTREAN", "Dalam antrean pemutaran"

        conn = self._get_conn()

        # 1. Users map
        user_rows = conn.execute("SELECT id, username, google_email, role FROM users;").fetchall()
        users_map = {int(r["id"]): dict(r) for r in user_rows}

        # 2. Devices map
        dev_rows = conn.execute("SELECT owner_id, device_id, device_name, device_type FROM registered_devices;").fetchall()
        device_map: Dict[Any, str] = {}
        user_devices_map: Dict[int, List[str]] = {}
        for d in dev_rows:
            uid = int(d["owner_id"]) if d["owner_id"] is not None else None
            mac = str(d["device_id"] or "").strip().upper()
            name = d["device_name"] or d["device_type"] or mac
            if uid is not None:
                device_map[(uid, mac)] = name
                if uid not in user_devices_map:
                    user_devices_map[uid] = []
                display_dev = f"{name} ({mac})" if mac and mac not in name else name
                if display_dev not in user_devices_map[uid]:
                    user_devices_map[uid].append(display_dev)
            if mac:
                device_map[mac] = name

        # 3. Audio queue query
        if is_7d_range:
            audio_sql = """
                SELECT aq.id, aq.owner_id, aq.title, aq.video_id, aq.video_url, aq.stream_url, aq.status,
                       aq.created_at as time_wib, strftime('%s', aq.created_at) as epoch
                FROM audio_queue aq
                WHERE ((DATE(aq.created_at) >= DATE(?, '-6 days') AND DATE(aq.created_at) <= DATE(?))
                    OR (DATE(datetime(aq.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(aq.created_at, '+7 hours')) <= DATE(?)))
            """
            audio_params: List[Any] = [target_date, target_date, target_date, target_date]
        else:
            audio_sql = """
                SELECT aq.id, aq.owner_id, aq.title, aq.video_id, aq.video_url, aq.stream_url, aq.status,
                       aq.created_at as time_wib, strftime('%s', aq.created_at) as epoch
                FROM audio_queue aq
                WHERE (DATE(aq.created_at) = ? OR DATE(datetime(aq.created_at, '+7 hours')) = ? OR aq.created_at LIKE ?)
            """
            audio_params = [target_date, target_date, f"{target_date}%"]

        if owner_id:
            audio_sql += " AND aq.owner_id = ?"
            audio_params.append(int(owner_id))
        if search_clean:
            audio_sql += " AND (aq.title LIKE ? OR aq.video_id LIKE ?)"
            audio_params.extend([search_pattern, search_pattern])
        audio_sql += " ORDER BY aq.id DESC LIMIT ?"
        audio_params.append(int(limit))

        raw_audio_rows = [dict(r) for r in conn.execute(audio_sql, tuple(audio_params)).fetchall()]

        # 4. Chat history tool calls query
        if is_7d_range:
            chat_sql = """
                SELECT ch.id, ch.owner_id, ch.device_mac, ch.tool_name, ch.source,
                       ch.user_message, ch.xiaozhi_answer, ch.request_payload, ch.response_payload,
                       ch.created_at as time_wib, strftime('%s', ch.created_at) as epoch
                FROM chat_history ch
                WHERE ((DATE(ch.created_at) >= DATE(?, '-6 days') AND DATE(ch.created_at) <= DATE(?))
                    OR (DATE(datetime(ch.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(ch.created_at, '+7 hours')) <= DATE(?)))
                  AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
            """
            chat_params: List[Any] = [target_date, target_date, target_date, target_date]
        else:
            chat_sql = """
                SELECT ch.id, ch.owner_id, ch.device_mac, ch.tool_name, ch.source,
                       ch.user_message, ch.xiaozhi_answer, ch.request_payload, ch.response_payload,
                       ch.created_at as time_wib, strftime('%s', ch.created_at) as epoch
                FROM chat_history ch
                WHERE (DATE(ch.created_at) = ? OR DATE(datetime(ch.created_at, '+7 hours')) = ? OR ch.created_at LIKE ?)
                  AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
            """
            chat_params = [target_date, target_date, f"{target_date}%"]

        if owner_id:
            chat_sql += " AND ch.owner_id = ?"
            chat_params.append(int(owner_id))
        if search_clean:
            chat_sql += " AND (ch.user_message LIKE ? OR ch.tool_name LIKE ? OR ch.xiaozhi_answer LIKE ?)"
            chat_params.extend([search_pattern, search_pattern, search_pattern])
        chat_sql += " ORDER BY ch.id DESC LIMIT ?"
        chat_params.append(int(limit))

        raw_chat_rows = [dict(r) for r in conn.execute(chat_sql, tuple(chat_params)).fetchall()]

        # 5. Query urutan tools terbanyak dipanggil selama 7 hari terakhir (1 Minggu)
        weekly_sql = """
            SELECT ch.tool_name, ch.response_payload, ch.xiaozhi_answer, ch.created_at as time_wib
            FROM chat_history ch
            WHERE ((DATE(ch.created_at) >= DATE(?, '-6 days') AND DATE(ch.created_at) <= DATE(?))
                OR (DATE(datetime(ch.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(ch.created_at, '+7 hours')) <= DATE(?)))
              AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
        """
        weekly_params: List[Any] = [target_date, target_date, target_date, target_date]
        if owner_id:
            weekly_sql += " AND ch.owner_id = ?"
            weekly_params.append(int(owner_id))
        weekly_sql += " ORDER BY ch.id DESC LIMIT 2000"

        raw_weekly_rows = [dict(r) for r in conn.execute(weekly_sql, tuple(weekly_params)).fetchall()]

        # Format audio items dengan status lengkap
        music_items: List[Dict[str, Any]] = []
        for a in raw_audio_rows:
            uid = int(a["owner_id"]) if a.get("owner_id") is not None else 0
            u = users_map.get(uid, {})
            stream_url = str(a.get("stream_url") or "")
            mac_match = re.search(r"[?&]mac=([0-9a-fA-F:_-]+)", stream_url)
            mac_str = mac_match.group(1).upper() if mac_match else ""
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")

            m_status, m_label, m_reason = _normalize_music_status(a.get("status"))

            music_items.append({
                "id": f"music_{a['id']}",
                "raw_id": a["id"],
                "category": "music",
                "type": "music_stream",
                "type_label": "Pemutaran Lagu",
                "badge_color": "emerald",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "title": a.get("title") or "Lagu Tanpa Judul",
                "video_id": a.get("video_id") or "",
                "video_url": a.get("video_url") or (f"https://www.youtube.com/watch?v={a['video_id']}" if a.get("video_id") else ""),
                "thumbnail_url": f"https://img.youtube.com/vi/{a['video_id']}/mqdefault.jpg" if a.get("video_id") else "",
                "stream_url": stream_url,
                "status": m_status,
                "status_label": m_label,
                "status_reason": m_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": str(a.get("time_wib") or ""),
                "time_short": str(a.get("time_wib") or "")[11:19],
                "epoch": float(a.get("epoch") or 0),
            })

        # Format tool items dengan status eksekusi lengkap (termasuk gagal/error)
        tool_items: List[Dict[str, Any]] = []
        for c in raw_chat_rows:
            uid = int(c["owner_id"]) if c.get("owner_id") is not None else 0
            u = users_map.get(uid, {})
            tname = str(c.get("tool_name") or "").strip()
            mac_str = str(c.get("device_mac") or "").strip().upper()
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")
            is_music_tool = any(m in tname.lower() for m in ["youtube", "playlist", "audio", "music", "playback"])

            t_status, t_label, t_reason = _parse_tool_action_status(c.get("response_payload"), c.get("xiaozhi_answer"))

            tool_items.append({
                "id": f"tool_{c['id']}",
                "raw_id": c["id"],
                "category": "tool",
                "type": "music_tool" if is_music_tool else "tool_call",
                "type_label": f"Tool: {tname}" if tname else "MCP Tool",
                "badge_color": "sky" if is_music_tool else "amber",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "tool_name": tname,
                "source": c.get("source") or "mcp",
                "user_message": c.get("user_message") or "",
                "xiaozhi_answer": c.get("xiaozhi_answer") or "",
                "status": t_status,
                "status_label": t_label,
                "status_reason": t_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": str(c.get("time_wib") or ""),
                "time_short": str(c.get("time_wib") or "")[11:19],
                "epoch": float(c.get("epoch") or 0),
            })

        # Proses Agregasi Peringkat Tools Terbanyak Dipanggil Selama 7 Hari (1 Minggu)
        weekly_tools_map: Dict[str, Dict[str, Any]] = {}
        total_weekly_calls = 0
        for r in raw_weekly_rows:
            tname = str(r.get("tool_name") or "mcp_tool").strip()
            if not tname:
                tname = "mcp_tool"
            total_weekly_calls += 1
            if tname not in weekly_tools_map:
                weekly_tools_map[tname] = {
                    "tool_name": tname,
                    "total_calls": 0,
                    "success_count": 0,
                    "failed_count": 0,
                    "success_calls": 0,
                    "failed_calls": 0,
                    "last_called_time": str(r.get("time_wib") or "")[11:19],
                    "last_called_full": str(r.get("time_wib") or ""),
                }
            entry = weekly_tools_map[tname]
            entry["total_calls"] += 1
            w_status, _, _ = _parse_tool_action_status(r.get("response_payload"), r.get("xiaozhi_answer"))
            if w_status == "failed":
                entry["failed_count"] += 1
                entry["failed_calls"] += 1
            else:
                entry["success_count"] += 1
                entry["success_calls"] += 1

        weekly_tools_ranking = list(weekly_tools_map.values())
        weekly_tools_ranking.sort(key=lambda x: x["total_calls"], reverse=True)
        max_calls = weekly_tools_ranking[0]["total_calls"] if weekly_tools_ranking else 1
        for idx, item in enumerate(weekly_tools_ranking, 1):
            item["rank"] = idx
            item["percentage"] = round((item["total_calls"] / max_calls * 100), 1) if max_calls > 0 else 100.0

        # Unified timeline
        if activity_type == "music":
            timeline = list(music_items)
        elif activity_type == "tools":
            timeline = list(tool_items)
        else:
            timeline = music_items + tool_items
            timeline.sort(key=lambda x: x["epoch"], reverse=True)

        # Hitung statistik sebelum filter status/tool agar counter metrik akurat
        total_activities_all = len(timeline)
        total_success_all = sum(1 for x in timeline if x.get("status") in ["success", "completed"])
        total_failed_all = sum(1 for x in timeline if x.get("status") in ["failed", "error"])

        # Filter Tool Spesifik jika ada tool_filter
        if tool_filter:
            tf_clean = str(tool_filter).strip().lower()
            timeline = [x for x in timeline if x.get("category") == "tool" and tf_clean in str(x.get("tool_name", "")).lower()]

        # Filter Status (all, failed, success, active)
        sf_clean = str(status_filter or "all").strip().lower()
        if sf_clean in ["failed", "gagal", "error"]:
            timeline = [x for x in timeline if x.get("status") in ["failed", "error"]]
        elif sf_clean in ["success", "berhasil", "selesai", "completed"]:
            timeline = [x for x in timeline if x.get("status") in ["success", "completed"]]
        elif sf_clean in ["active", "aktif", "playing", "pending"]:
            timeline = [x for x in timeline if x.get("status") in ["playing", "pending"]]

        user_stats_dict: Dict[int, Dict[str, Any]] = {}
        tool_popularity: Dict[str, int] = {}
        song_popularity: Dict[str, int] = {}

        for m in music_items:
            uid = m["owner_id"]
            if uid not in user_stats_dict:
                user_stats_dict[uid] = {
                    "owner_id": uid,
                    "username": m["username"],
                    "email": m["email"],
                    "music_count": 0,
                    "tools_count": 0,
                    "failed_count": 0,
                    "total_events": 0,
                    "devices": list(user_devices_map.get(uid, [])),
                    "last_active_time": m["time_short"],
                    "last_epoch": m["epoch"],
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["music_count"] += 1
            st["total_events"] += 1
            if m.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            if m["epoch"] > st["last_epoch"]:
                st["last_epoch"] = m["epoch"]
                st["last_active_time"] = m["time_short"]
            if m["title"] not in st["recent_songs"] and len(st["recent_songs"]) < 5:
                st["recent_songs"].append(m["title"])
            if m["device_name"] and m["device_name"] != "-" and m["device_name"] not in st["devices"]:
                st["devices"].append(m["device_name"])

            song_popularity[m["title"]] = song_popularity.get(m["title"], 0) + 1

        for t in tool_items:
            uid = t["owner_id"]
            if uid not in user_stats_dict:
                user_stats_dict[uid] = {
                    "owner_id": uid,
                    "username": t["username"],
                    "email": t["email"],
                    "music_count": 0,
                    "tools_count": 0,
                    "failed_count": 0,
                    "total_events": 0,
                    "devices": list(user_devices_map.get(uid, [])),
                    "last_active_time": t["time_short"],
                    "last_epoch": t["epoch"],
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["tools_count"] += 1
            st["total_events"] += 1
            if t.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            if t["epoch"] > st["last_epoch"]:
                st["last_epoch"] = t["epoch"]
                st["last_active_time"] = t["time_short"]
            tname = t["tool_name"] or "mcp"
            st["tools_called"][tname] = st["tools_called"].get(tname, 0) + 1
            if t["device_name"] and t["device_name"] != "-" and t["device_name"] not in st["devices"]:
                st["devices"].append(t["device_name"])

            tool_popularity[tname] = tool_popularity.get(tname, 0) + 1

        user_summaries = list(user_stats_dict.values())
        user_summaries.sort(key=lambda u: u["total_events"], reverse=True)

        for u in user_summaries:
            u["top_tools"] = sorted(u["tools_called"].keys(), key=lambda k: u["tools_called"][k], reverse=True)[:4]

        popular_tools_list = [
            {"tool": k, "count": v}
            for k, v in sorted(tool_popularity.items(), key=lambda item: item[1], reverse=True)[:10]
        ]
        popular_songs_list = [
            {"song": k, "count": v}
            for k, v in sorted(song_popularity.items(), key=lambda item: item[1], reverse=True)[:10]
        ]

        formatted_date = target_date
        try:
            d_obj = datetime.strptime(target_date, "%Y-%m-%d")
            if is_7d_range:
                start_7d = (d_obj - timedelta(days=6)).strftime("%d %b")
                formatted_date = f"7 Hari ({start_7d} - {d_obj.strftime('%d %b %Y')})"
            else:
                formatted_date = d_obj.strftime("%d %b %Y")
        except Exception:
            pass

        return {
            "target_date": target_date,
            "target_date_formatted": formatted_date,
            "range_filter": range_filter,
            "status_filter": status_filter,
            "tool_filter": tool_filter,
            "totals": {
                "total_activities": len(timeline),
                "total_activities_all": total_activities_all,
                "total_music": len(music_items),
                "total_tools": len(tool_items),
                "total_success": total_success_all,
                "total_failed": total_failed_all,
                "active_users": len(user_summaries),
                "weekly_total_tool_calls": total_weekly_calls,
            },
            "user_summaries": user_summaries,
            "weekly_tools_ranking": weekly_tools_ranking,
            "timeline": timeline,
            "popular_tools": popular_tools_list,
            "popular_songs": popular_songs_list,
            "users_list": [
                {"id": u["id"], "username": u.get("username", f"user-{u['id']}")}
                for u in sorted(users_map.values(), key=lambda x: str(x.get("username", "")))
            ]
        }

    # ── User Persona & Preferences ─────────────────────────────────────────

    def save_user_preference(
        self,
        owner_id: int,
        category: str,
        preference_key: str,
        preference_value: str,
        confidence: float = 1.0
    ) -> Dict[str, Any]:
        conn = self._get_conn()
        now = utc_now()
        cat_clean = str(category or "informasi_pribadi").strip().lower()
        key_clean = str(preference_key or "").strip()
        val_clean = str(preference_value or "").strip()
        conf_val = max(0.1, min(float(confidence or 1.0), 1.0))

        conn.execute("""
            INSERT INTO user_persona (owner_id, category, preference_key, preference_value, confidence, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, preference_key) DO UPDATE SET
                category=excluded.category,
                preference_value=excluded.preference_value,
                confidence=excluded.confidence,
                updated_at=excluded.updated_at
        """, (owner_id, cat_clean, key_clean, val_clean, conf_val, now, now))
        conn.commit()
        return {
            "success": True,
            "owner_id": owner_id,
            "category": cat_clean,
            "preference_key": key_clean,
            "preference_value": val_clean,
            "confidence": conf_val,
            "updated_at": now
        }

    def get_user_persona(self, owner_id: int, category: str = "") -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM user_persona WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if category:
            sql += " AND category = ?"
            params.append(category.strip().lower())
        sql += " ORDER BY category ASC, updated_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def delete_user_preference(self, owner_id: int, preference_key: str) -> bool:
        conn = self._get_conn()
        cursor = conn.execute(
            "DELETE FROM user_persona WHERE owner_id = ? AND preference_key = ?",
            (owner_id, preference_key.strip())
        )
        conn.commit()
        return cursor.rowcount > 0

    def get_user_persona_analysis(self, owner_id: int, slot_number: Optional[int] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Runs RAG & Vector Semantic profiling on the user's chat history & stored personas.
        """
        from xiaozhi.services.semantic_memory_service import analyze_user_persona_from_chats
        try:
            cache_key = f"sqlite:{owner_id}:{slot_number or 0}"
            chats = self.list_chat_history(owner_id, limit=300, slot_number=slot_number)
            stored_personas = self.get_user_persona(owner_id)
            return analyze_user_persona_from_chats(chats, stored_personas, cache_key=cache_key, force_refresh=force_refresh)
        except Exception as e:
            logger.exception("Error analyzing user persona for owner %s: %s", owner_id, e)
            return {
                "total_chats_analyzed": 0,
                "confidence_level": "Data Awal",
                "personality": {
                    "primary_trait": "Ambivert Seimbang",
                    "introvert_percent": 50,
                    "extrovert_percent": 50,
                    "dominant": "ambivert",
                    "description": "Sedang mempelajari kepribadian Anda melalui percakapan."
                },
                "hobbies": [],
                "challenges": [],
                "activities": [],
                "preferences": []
            }

    # ── Relay Rooms ────────────────────────────────────────────────────────

    def record_mqtt_gateway_event(self, event: Dict[str, Any]) -> None:
        event_type = str(event.get("event_type") or "unknown")[:64]
        severity = str(event.get("severity") or "info")[:16]
        connected = 1 if bool(event.get("connected", False)) else 0
        broker_url = str(event.get("broker_url") or "")[:255]
        detail = str(event.get("detail") or "")[:2000]
        slug = str(event.get("slug") or "")[:100]
        topic = str(event.get("topic") or "")[:255]
        cmd_id = str(event.get("cmd_id") or "")[:128]
        now = utc_now()
        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO mqtt_gateway_status (
                service, connected, broker_url, last_event_type, last_detail, last_error, updated_at
            ) VALUES ('relay-gateway', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(service) DO UPDATE SET
                connected = excluded.connected,
                broker_url = excluded.broker_url,
                last_event_type = excluded.last_event_type,
                last_detail = excluded.last_detail,
                last_error = CASE
                    WHEN excluded.last_error <> '' THEN excluded.last_error
                    WHEN excluded.last_event_type = 'broker_connected' THEN ''
                    ELSE mqtt_gateway_status.last_error
                END,
                updated_at = excluded.updated_at
            """,
            (connected, broker_url, event_type, detail, detail if severity == "error" else "", now),
        )
        conn.execute(
            """
            INSERT INTO mqtt_gateway_events (
                event_type, severity, connected, broker_url, detail, slug, topic, cmd_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (event_type, severity, connected, broker_url, detail, slug, topic, cmd_id, now),
        )
        conn.execute("DELETE FROM mqtt_gateway_events WHERE julianday(created_at) < julianday('now', '-90 days')")
        conn.commit()

    def list_relay_rooms(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rooms = conn.execute(
            "SELECT * FROM relay_rooms WHERE owner_id = ? ORDER BY id",
            (owner_id,)
        ).fetchall()
        result = []
        now_ts = datetime.now(timezone.utc)
        for room in rooms:
            room_dict = dict(room)
            devices = conn.execute(
                "SELECT * FROM relay_devices WHERE room_id = ? ORDER BY relay_number",
                (room_dict["id"],)
            ).fetchall()
            slug = str(room_dict.get("api_slug") or "")
            token = str(room_dict.get("api_token") or "")
            last_seen = room_dict.get("device_last_seen_at")
            connected = False
            if last_seen:
                try:
                    last_dt = datetime.fromisoformat(str(last_seen))
                    connected = (now_ts - last_dt).total_seconds() <= 15
                except Exception:
                    pass
            result.append({
                "id": room_dict["id"],
                "nama_tempat": room_dict["nama_tempat"],
                "api_slug": slug,
                "api_client_id": room_dict.get("api_client_id") or f"device-{slug}",
                "api_token": token,
                "api_token_masked": mask_secret(token) if token else "********",
                "api_base_path": f"/api/device/relay/{slug}",
                "api_commands_path": f"/api/device/relay/{slug}/commands",
                "api_status_path": f"/api/device/relay/{slug}/status",
                "jumlah_relay": len(devices),
                "device_connected": connected,
                "device_connection_label": "ESP32 Terhubung" if connected else ("ESP32 Terputus" if last_seen else "Belum Terhubung"),
                "device_last_seen_at": str(last_seen or ""),
                "created_at": str(room_dict.get("created_at") or ""),
                "updated_at": str(room_dict.get("updated_at") or ""),
                "relays": [dict(d) for d in devices],
            })
        return result

    def add_relay_room(self, owner_id: int, nama_tempat: str, api_slug: str, api_token: str, api_client_id: str, relays: List[Dict]) -> int:
        conn = self._get_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not self._is_admin(owner_id):
                max_relay_rooms = self._get_user_limits_dict(owner_id).get("max_relay_rooms", 7)
                if max_relay_rooms > 0:
                    current_rooms = conn.execute(
                        "SELECT COUNT(*) FROM relay_rooms WHERE owner_id = ?", (owner_id,)
                    ).fetchone()[0]
                    if current_rooms >= max_relay_rooms:
                        raise ValueError(
                            f"Batas perangkat Relay Nyata akun Anda telah tercapai ({max_relay_rooms} ruangan). "
                            "Hubungi admin jika ingin menambah kuota."
                        )

            cursor = conn.execute(
                "INSERT INTO relay_rooms (owner_id, nama_tempat, api_slug, api_token, api_client_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (owner_id, nama_tempat, api_slug, api_token, api_client_id, utc_now())
            )
            room_id = cursor.lastrowid
            for relay in relays:
                conn.execute(
                    "INSERT INTO relay_devices (room_id, relay_number, nama_relay, voice_command_on, voice_command_off, status) VALUES (?, ?, ?, ?, ?, ?)",
                    (room_id, relay.get("relay_number", 1), relay.get("nama_relay", ""), relay.get("voice_command_on", ""), relay.get("voice_command_off", ""), relay.get("status", "OFF"))
                )
            conn.commit()
            return room_id
        except Exception:
            conn.rollback()
            raise

    def get_relay_room(self, owner_id: int, room_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        room = conn.execute(
            "SELECT * FROM relay_rooms WHERE id = ? AND owner_id = ?",
            (room_id, owner_id)
        ).fetchone()
        if not room:
            return None
        room_dict = dict(room)
        devices = conn.execute(
            "SELECT * FROM relay_devices WHERE room_id = ? ORDER BY relay_number",
            (room_id,)
        ).fetchall()
        relays = [dict(d) for d in devices]
        slug = str(room_dict.get("api_slug") or "")
        token = str(room_dict.get("api_token") or "")
        last_seen = room_dict.get("device_last_seen_at")
        connected = False
        if last_seen:
            try:
                last_dt = datetime.fromisoformat(str(last_seen))
                connected = (datetime.now(timezone.utc) - last_dt).total_seconds() <= 15
            except Exception:
                pass
        return {
            "id": room_dict["id"],
            "nama_tempat": room_dict["nama_tempat"],
            "api_slug": slug,
            "api_client_id": room_dict.get("api_client_id") or f"device-{slug}",
            "api_token": token,
            "api_token_masked": mask_secret(token) if token else "********",
            "api_token_header": "X-Device-Token",
            "api_base_path": f"/api/device/relay/{slug}",
            "api_commands_path": f"/api/device/relay/{slug}/commands",
            "api_status_path": f"/api/device/relay/{slug}/status",
            "api_commands_url": f"/api/device/relay/{slug}/commands",
            "api_status_url": f"/api/device/relay/{slug}/status",
            "jumlah_relay": len(relays),
            "device_connected": connected,
            "device_connection_label": "ESP32 Terhubung" if connected else ("ESP32 Terputus" if last_seen else "Belum Terhubung"),
            "device_last_seen_at": str(last_seen or ""),
            "created_at": str(room_dict.get("created_at") or ""),
            "updated_at": str(room_dict.get("updated_at") or ""),
            "relays": relays,
            "api_status_payload_example": {
                "token": token or "TOKEN_PERANGKAT",
                "command_id": "cmd_12345",
                "relays": [
                    {"relay": r["relay_number"], "status": r["status"]}
                    for r in relays
                ],
            },
        }

    def update_relay_room(self, owner_id: int, room_id: int, nama_tempat: str, relays: List[Dict]) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE relay_rooms SET nama_tempat=?, updated_at=? WHERE id=? AND owner_id=?",
            (nama_tempat, utc_now(), room_id, owner_id)
        )
        for relay in relays:
            conn.execute("""
                INSERT INTO relay_devices (room_id, relay_number, nama_relay, voice_command_on, voice_command_off, status)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id, relay_number) DO UPDATE SET
                    nama_relay=excluded.nama_relay,
                    voice_command_on=excluded.voice_command_on,
                    voice_command_off=excluded.voice_command_off,
                    status=excluded.status
            """, (room_id, relay.get("relay_number", 1), relay.get("nama_relay", ""), relay.get("voice_command_on", ""), relay.get("voice_command_off", ""), relay.get("status", "OFF")))
        conn.execute("DELETE FROM relay_devices WHERE room_id = ? AND relay_number > ?", (room_id, len(relays)))
        conn.commit()

    def delete_relay_room(self, owner_id: int, room_id: int) -> bool:
        conn = self._get_conn()
        cursor = conn.execute("DELETE FROM relay_rooms WHERE id = ? AND owner_id = ?", (room_id, owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def find_relay_room_by_slug(self, api_slug: str) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        room = conn.execute(
            "SELECT * FROM relay_rooms WHERE api_slug = ?",
            (api_slug.strip(),)
        ).fetchone()
        if not room:
            return None
        room_dict = dict(room)
        return {
            "user_id": room_dict["owner_id"],
            "room_id": room_dict["id"],
            "nama_tempat": room_dict["nama_tempat"],
            "api_slug": room_dict["api_slug"],
            "api_client_id": room_dict.get("api_client_id", ""),
            "api_token": room_dict.get("api_token", ""),
            "api_token_hash": "",
        }

    def ack_relay_command(self, owner_id: int, room_id: int, command_id: str = None) -> None:
        conn = self._get_conn()
        now = utc_now()
        try:
            conn.execute("ALTER TABLE relay_rooms ADD COLUMN device_last_seen_at TEXT")
        except Exception:
            pass
        conn.execute(
            "UPDATE relay_rooms SET updated_at = ?, device_last_seen_at = ? WHERE id = ? AND owner_id = ?",
            (now, now, room_id, owner_id)
        )
        conn.commit()

    def update_relay_status(self, owner_id: int, room_id: int, relay_number: int, status: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE relay_devices SET status=? WHERE room_id=? AND relay_number=?",
            (status, room_id, relay_number)
        )
        conn.commit()

    def match_real_relay_command(self, owner_id: int, user_message: str) -> Optional[Dict[str, Any]]:
        from xiaozhi.routers.relay_nyata import smart_match_real_relay
        rooms = self.list_relay_rooms(owner_id)
        return smart_match_real_relay(rooms, user_message)

    # ── Audio Queue ────────────────────────────────────────────────────────

    def queue_audio_command(self, owner_id: int, title: str = "", stream_url: str = "", video_url: str = "", duration: str = "", video_id: str = "") -> Dict[str, Any]:
        conn = self._get_conn()
        cursor = conn.execute(
            "INSERT INTO audio_queue (owner_id, title, stream_url, video_url, duration, video_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (owner_id, title, stream_url, video_url, duration, video_id, utc_now())
        )
        conn.commit()
        return {"id": cursor.lastrowid, "title": title, "stream_url": stream_url}

    def get_audio_commands(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM audio_queue WHERE owner_id = ? AND status = 'pending' ORDER BY id",
            (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_pending_audio_commands(self, owner_id: int) -> List[Dict[str, Any]]:
        return self.get_audio_commands(owner_id)

    def ack_audio_command(self, owner_id: int, command_id: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE audio_queue SET status='played' WHERE id=? AND owner_id=?",
            (command_id, owner_id)
        )
        conn.commit()

    def get_current_audio(self, owner_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM audio_queue WHERE owner_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
            (owner_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_now_playing(self, owner_id: int) -> Optional[Dict[str, Any]]:
        return self.get_current_audio(owner_id)

    # ── Devices ────────────────────────────────────────────────────────────

    def get_user_mac_address(self, user_id: int) -> Optional[str]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT device_id FROM registered_devices WHERE owner_id = ? AND (status IS NULL OR status != 'DETACHED') ORDER BY id DESC LIMIT 1",
            (int(user_id),)
        ).fetchone()
        if row and row["device_id"]:
            return str(row["device_id"]).upper()
        row_t = conn.execute(
            "SELECT board_mac FROM xiaozhi_tokens WHERE user_id = ? AND board_mac != '' AND board_mac IS NOT NULL AND COALESCE(is_active, 1) = 1 ORDER BY slot_number ASC LIMIT 1",
            (int(user_id),)
        ).fetchone()
        if row_t and row_t["board_mac"]:
            return str(row_t["board_mac"]).upper()
        return None

    def list_registered_devices(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM registered_devices WHERE owner_id = ? ORDER BY created_at DESC",
            (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def list_devices(self, owner_id: int) -> List[Dict[str, Any]]:
        return self.list_registered_devices(owner_id)

    def is_device_protected(self, device_id: str) -> bool:
        if not device_id:
            return False
        norm = normalize_mac_address(device_id)
        if norm in PROTECTED_DEVICE_MACS:
            return True
        conn = self._get_conn()
        row = conn.execute("SELECT is_protected FROM registered_devices WHERE LOWER(device_id) = ?", (norm.lower(),)).fetchone()
        return bool(row and row["is_protected"])

    def register_device(self, owner_id: int, device_id: str = "", mac_address: str = "", name: str = "", device_name: str = "", device_type: str = "", notes: str = "") -> Dict[str, Any]:
        conn = self._get_conn()
        raw_mac = device_id or mac_address
        normalized_id = normalize_mac_address(raw_mac)
        if not normalized_id:
            raise ValueError("Device ID / MAC address diperlukan.")
        dev_name = (name or device_name).strip() if (name or device_name) else f"ESP32 ({normalized_id[-5:]})"
        dev_type = device_type.strip() if device_type else "esp32"
        is_protected = 1 if (normalized_id in PROTECTED_DEVICE_MACS) else 0
        now_str = str(utc_now())
        hist_notes = (notes or "").strip() or "Tautan aktif (Device Registered)"

        # Ambil username
        u_row = conn.execute("SELECT username FROM users WHERE id = ?", (int(owner_id),)).fetchone()
        username = u_row["username"] if u_row else f"user_{owner_id}"

        existing = conn.execute(
            "SELECT id, owner_id, device_name, is_protected, status FROM registered_devices WHERE LOWER(device_id) = ? OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = ?",
            (normalized_id.lower(), normalized_id.replace(":", "").replace("-", "").lower())
        ).fetchone()

        if existing:
            prev_owner = existing["owner_id"]
            if prev_owner and int(prev_owner) != int(owner_id) and existing["status"] != "DETACHED":
                return {
                    "id": existing["id"],
                    "owner_id": prev_owner,
                    "device_id": normalized_id,
                    "success": False,
                    "detail": f"Perangkat {normalized_id} sudah terdaftar pada user {prev_owner}. Lepaskan terlebih dahulu dari akun lama.",
                }
            final_protected = 1 if (existing["is_protected"] or is_protected) else 0
            conn.execute(
                "UPDATE registered_devices SET owner_id = ?, device_id = ?, device_name = ?, device_type = ?, is_protected = ?, status = 'ACTIVE', last_active_at = ? WHERE id = ?",
                (int(owner_id), normalized_id, dev_name, dev_type, final_protected, now_str, existing["id"])
            )
            dev_id = existing["id"]
        else:
            cursor = conn.execute(
                "INSERT INTO registered_devices (owner_id, device_id, device_name, device_type, is_protected, status, last_active_at, created_at) VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?, ?)",
                (int(owner_id), normalized_id, dev_name, dev_type, is_protected, now_str, now_str)
            )
            dev_id = cursor.lastrowid
            final_protected = is_protected

        # Log history
        hist = conn.execute(
            "SELECT id FROM board_binding_history WHERE LOWER(device_mac) = ? AND user_id = ? AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
            (normalized_id.lower(), int(owner_id))
        ).fetchone()
        if hist:
            conn.execute(
                """UPDATE board_binding_history 
                SET last_active_at = ?, device_name = ?, device_type = ?, username = ?,
                    notes = CASE WHEN ? != '' THEN ? ELSE notes END 
                WHERE id = ?""",
                (now_str, dev_name, dev_type, username, (notes or "").strip(), (notes or "").strip(), hist["id"])
            )
        else:
            conn.execute(
                "INSERT INTO board_binding_history (device_mac, user_id, username, device_name, device_type, linked_at, last_active_at, status, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)",
                (normalized_id, int(owner_id), username, dev_name, dev_type, now_str, now_str, hist_notes, now_str)
            )
        conn.commit()
        return {"id": dev_id, "device_id": normalized_id, "name": dev_name, "is_protected": bool(final_protected)}

    def detach_device(self, device_id: str, owner_id: Optional[int] = None, reason: str = "Tautan dipisahkan") -> bool:
        normalized_id = normalize_mac_address(device_id)
        if not normalized_id:
            return False
        now_str = str(utc_now())
        conn = self._get_conn()
        dev = conn.execute("SELECT id, owner_id FROM registered_devices WHERE LOWER(device_id) = ?", (normalized_id.lower(),)).fetchone()
        if not dev:
            return False
        if owner_id is not None and dev["owner_id"] and int(dev["owner_id"]) != int(owner_id):
            return False

        conn.execute(
            "UPDATE board_binding_history SET status = 'DETACHED', unlinked_at = ?, notes = ? WHERE LOWER(device_mac) = ? AND status = 'ACTIVE'",
            (now_str, reason, normalized_id.lower())
        )
        cursor = conn.execute(
            "UPDATE registered_devices SET owner_id = NULL, status = 'DETACHED', last_active_at = ? WHERE LOWER(device_id) = ?",
            (now_str, normalized_id.lower())
        )
        conn.commit()
        return cursor.rowcount > 0

    def detach_user_devices(self, user_id: int, reason: str = "MCP diputuskan") -> List[str]:
        now_str = str(utc_now())
        conn = self._get_conn()
        devices = conn.execute("SELECT device_id FROM registered_devices WHERE owner_id = ?", (int(user_id),)).fetchall()
        detached_macs = []
        for d in devices:
            mac = str(d["device_id"])
            detached_macs.append(mac)
            conn.execute(
                "UPDATE board_binding_history SET status = 'DETACHED', unlinked_at = ?, notes = ? WHERE LOWER(device_mac) = ? AND user_id = ? AND status = 'ACTIVE'",
                (now_str, reason, mac.lower(), int(user_id))
            )
        if detached_macs:
            conn.execute(
                "UPDATE registered_devices SET owner_id = NULL, status = 'DETACHED', last_active_at = ? WHERE owner_id = ?",
                (now_str, int(user_id))
            )
        conn.commit()
        return detached_macs

    def delete_device(self, owner_id: int, device_id: str) -> bool:
        normalized_id = normalize_mac_address(device_id)
        if not normalized_id:
            return False
        if normalized_id in PROTECTED_DEVICE_MACS or self.is_device_protected(normalized_id):
            return self.detach_device(normalized_id, owner_id=owner_id, reason="Perangkat terlindungi (protected) - dipisahkan bukan dihapus")
        now_str = str(utc_now())
        conn = self._get_conn()
        conn.execute(
            "UPDATE board_binding_history SET status = 'DETACHED', unlinked_at = ?, notes = ? WHERE LOWER(device_mac) = ? AND status = 'ACTIVE'",
            (now_str, "Device dihapus dari sistem", normalized_id.lower())
        )
        cursor = conn.execute("DELETE FROM registered_devices WHERE LOWER(device_id) = ? AND owner_id = ?", (normalized_id.lower(), owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def record_device_activity(self, device_id: str, owner_id: Optional[int] = None) -> None:
        norm = normalize_mac_address(device_id)
        if not norm:
            return
        now_str = str(utc_now())
        conn = self._get_conn()
        conn.execute("UPDATE registered_devices SET last_active_at = ? WHERE LOWER(device_id) = ?", (now_str, norm.lower()))
        if owner_id:
            conn.execute("UPDATE board_binding_history SET last_active_at = ? WHERE LOWER(device_mac) = ? AND user_id = ? AND status = 'ACTIVE'", (now_str, norm.lower(), int(owner_id)))
        else:
            conn.execute("UPDATE board_binding_history SET last_active_at = ? WHERE LOWER(device_mac) = ? AND status = 'ACTIVE'", (now_str, norm.lower()))
        conn.commit()

    def get_board_binding_history(
        self,
        device_mac: str = "",
        user_id: Optional[int] = None,
        slot: Optional[int] = None,
        slot_number: Optional[int] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        if isinstance(device_mac, int):
            user_id = device_mac
            device_mac = ""
        target_slot = slot_number if slot_number is not None else slot

        conn = self._get_conn()
        sql = "SELECT bbh.*, rd.is_protected FROM board_binding_history bbh LEFT JOIN registered_devices rd ON LOWER(rd.device_id) = LOWER(bbh.device_mac) WHERE 1=1"
        params: List[Any] = []
        if user_id is not None:
            sql += " AND bbh.user_id = ?"
            params.append(int(user_id))
        if target_slot is not None:
            sql += " AND bbh.slot_number = ?"
            params.append(int(target_slot))
        if device_mac:
            norm = normalize_mac_address(device_mac) or str(device_mac).strip()
            clean = norm.replace(":", "").replace("-", "").lower()
            sql += " AND (LOWER(bbh.device_mac) = ? OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = ?)"
            params.extend([norm.lower(), clean])
        sql += " ORDER BY bbh.id DESC LIMIT ?"
        params.append(int(limit or 50))
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            sql_fallback = "SELECT bbh.*, 0 as is_protected FROM board_binding_history bbh WHERE 1=1"
            if user_id is not None:
                sql_fallback += " AND bbh.user_id = ?"
            if target_slot is not None:
                sql_fallback += " AND bbh.slot_number = ?"
            if device_mac:
                sql_fallback += " AND (LOWER(bbh.device_mac) = ? OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = ?)"
            sql_fallback += " ORDER BY bbh.id DESC LIMIT ?"
            rows = conn.execute(sql_fallback, params).fetchall()
        res = []
        for r in rows:
            item = dict(r)
            item["linked_at_str"] = str(item.get("linked_at", ""))
            item["last_active_str"] = str(item.get("last_active_at", ""))
            item["status_label"] = "Sedang Tertaut" if item.get("status") == "ACTIVE" else "Terputus / Riwayat Lampau"
            item["action"] = "detach" if item.get("status") in ("UNLINKED", "DETACHED") else "bind"

            # Enrich current connection info & new account transfer detection
            mac = item.get("device_mac", "")
            current_owner = self.find_current_board_owner(mac)
            row_user_id = int(item.get("user_id") or 0)

            if current_owner:
                cur_uid = int(current_owner.get("user_id") or 0)
                cur_uname = current_owner.get("username") or ""
                cur_slot = int(current_owner.get("slot_number", 1) or 1)
                cur_status = current_owner.get("status", "ACTIVE")
                is_historic = current_owner.get("is_latest_historic", False)

                item["current_owner_id"] = cur_uid
                item["current_owner_username"] = cur_uname
                item["current_slot_number"] = cur_slot
                item["current_status"] = cur_status

                if cur_uid == row_user_id:
                    if cur_status == "ACTIVE" and not is_historic:
                        item["is_transferred"] = False
                        item["is_current_owner"] = True
                        item["current_connection_text"] = f"Aktif di Akun Anda (Slot {cur_slot})"
                    else:
                        item["is_transferred"] = False
                        item["is_current_owner"] = False
                        item["current_connection_text"] = "Terputus (Belum terhubung ke siapapun)"
                else:
                    item["is_transferred"] = True
                    item["is_current_owner"] = False
                    if cur_status == "ACTIVE" and not is_historic:
                        item["current_connection_text"] = f"Tersambung ke akun baru: @{cur_uname} (Slot {cur_slot})"
                    else:
                        item["current_connection_text"] = f"Pernah dialihkan ke @{cur_uname} (Saat ini terputus)"
            else:
                item["current_owner_id"] = None
                item["current_owner_username"] = None
                item["current_slot_number"] = None
                item["current_status"] = "UNASSIGNED"
                item["is_transferred"] = False
                item["is_current_owner"] = False
                item["current_connection_text"] = "Belum terhubung ke akun manapun (Bebas)"

            res.append(item)
        return res

    def find_current_board_owner(self, device_mac: str) -> Optional[Dict[str, Any]]:
        """
        Mencari akun yang saat ini terhubung ke device MAC ini.
        Urutan prioritas:
        1. xiaozhi_tokens aktif yang mengunci MAC ini.
        2. registered_devices dengan status 'ACTIVE' dan owner_id IS NOT NULL.
        3. board_binding_history dengan status 'ACTIVE' paling baru.
        4. Jika tidak aktif, cari riwayat terakhir di board_binding_history (untuk mendeteksi pemilik terakhir).
        """
        if not device_mac:
            return None
        norm = normalize_mac_address(device_mac) or str(device_mac).strip()
        clean = norm.replace(":", "").replace("-", "").lower()
        conn = self._get_conn()

        # 1. Cek xiaozhi_tokens aktif
        row = conn.execute(
            """
            SELECT xt.user_id, xt.slot_number, xt.device_label, u.username, 'ACTIVE' as status
            FROM xiaozhi_tokens xt
            JOIN users u ON u.id = xt.user_id
            WHERE (LOWER(xt.board_mac) = ? OR LOWER(REPLACE(REPLACE(xt.board_mac, ':', ''), '-', '')) = ?)
              AND COALESCE(xt.is_active, 1) = 1
            ORDER BY xt.updated_at DESC LIMIT 1
            """,
            (norm.lower(), clean),
        ).fetchone()
        if row:
            return dict(row)

        # 2. Cek registered_devices aktif
        row = conn.execute(
            """
            SELECT rd.owner_id as user_id, 1 as slot_number, rd.device_name as device_label, u.username, rd.status
            FROM registered_devices rd
            JOIN users u ON u.id = rd.owner_id
            WHERE (LOWER(rd.device_id) = ? OR LOWER(REPLACE(REPLACE(rd.device_id, ':', ''), '-', '')) = ?)
              AND rd.status = 'ACTIVE' AND rd.owner_id IS NOT NULL
            ORDER BY rd.id DESC LIMIT 1
            """,
            (norm.lower(), clean),
        ).fetchone()
        if row:
            return dict(row)

        # 3. Cek board_binding_history aktif
        row = conn.execute(
            """
            SELECT bbh.user_id, bbh.slot_number, bbh.device_name as device_label, bbh.username, bbh.status
            FROM board_binding_history bbh
            WHERE (LOWER(bbh.device_mac) = ? OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = ?)
              AND bbh.status = 'ACTIVE'
            ORDER BY bbh.id DESC LIMIT 1
            """,
            (norm.lower(), clean),
        ).fetchone()
        if row:
            return dict(row)

        # 4. Deteksi riwayat paling baru jika sedang terputus
        row = conn.execute(
            """
            SELECT bbh.user_id, bbh.slot_number, bbh.device_name as device_label, bbh.username, bbh.status
            FROM board_binding_history bbh
            WHERE (LOWER(bbh.device_mac) = ? OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = ?)
            ORDER BY bbh.id DESC LIMIT 1
            """,
            (norm.lower(), clean),
        ).fetchone()
        if row:
            d = dict(row)
            d["is_latest_historic"] = True
            return d

        return None

    def get_user_board_history(self, user_id: int) -> List[Dict[str, Any]]:
        return self.get_board_binding_history(user_id=int(user_id))

    def list_all_devices(self) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT rd.*, u.username as owner_username FROM registered_devices rd LEFT JOIN users u ON rd.owner_id = u.id ORDER BY rd.is_protected DESC, rd.created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def find_device_by_id(self, device_id: str) -> Optional[Dict[str, Any]]:
        device_id = str(device_id or "").strip()
        if not device_id:
            return None
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM registered_devices WHERE LOWER(device_id) = ?",
            (device_id.lower(),)
        ).fetchone()
        return dict(row) if row else None

    def find_device_by_mac(self, mac_address: str) -> Optional[Dict[str, Any]]:
        if not mac_address:
            return None
        raw = mac_address.strip().lower()
        clean = raw.replace(":", "").replace("-", "")
        parts = [clean[i:i+2] for i in range(0, len(clean), 2)] if len(clean) == 12 else []
        with_colons = ":".join(parts) if parts else raw
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT * FROM registered_devices 
            WHERE LOWER(device_id) = ? 
               OR LOWER(device_id) = ? 
               OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = ?
            ORDER BY id DESC LIMIT 1
            """,
            (raw, with_colons, clean),
        ).fetchone()
        return dict(row) if row else None

    def find_recent_audio_command_by_video_id(self, video_id: str, minutes: int = 20) -> Optional[Dict[str, Any]]:
        if not video_id:
            return None
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT owner_id, title, status FROM audio_queue 
            WHERE video_id = ? 
              AND status IN ('pending', 'playing', 'played') 
              AND datetime(created_at) >= datetime('now', ? || ' minutes') 
            ORDER BY id DESC LIMIT 1
            """,
            (video_id, f"-{abs(minutes)}"),
        ).fetchone()
        return dict(row) if row else None

    def find_recent_audio_command_by_mac(self, mac_address: str, minutes: int = 20) -> Optional[Dict[str, Any]]:
        if not mac_address:
            return None
        clean = re.sub(r"[^0-9a-fA-F]", "", mac_address).lower()
        if len(clean) != 12:
            return None
        mac_with_colons = ":".join(clean[i:i+2] for i in range(0, 12, 2))
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT owner_id, title, status, video_id FROM audio_queue 
            WHERE status IN ('pending', 'playing', 'played') 
              AND (stream_url LIKE ? OR stream_url LIKE ?)
              AND datetime(created_at) >= datetime('now', ? || ' minutes') 
            ORDER BY id DESC LIMIT 1
            """,
            (f"%{mac_with_colons}%", f"%{clean}%", f"-{abs(minutes)}"),
        ).fetchone()
        return dict(row) if row else None

    def find_recent_pending_audio_command(self, minutes: int = 2) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT owner_id, title, status, video_id FROM audio_queue 
            WHERE status = 'pending' 
              AND datetime(created_at) >= datetime('now', ? || ' minutes') 
            ORDER BY id DESC LIMIT 1
            """,
            (f"-{abs(minutes)}",),
        ).fetchone()
        return dict(row) if row else None

    def find_user_by_active_token_mac(self, device_mac: str) -> Optional[int]:
        """Cari user_id yang secara aktif mengunci MAC ini di salah satu dari 3 slot MCP-nya."""
        norm_mac = normalize_mac_address(device_mac)
        if not norm_mac:
            return None
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT user_id FROM xiaozhi_tokens
            WHERE (LOWER(board_mac) = LOWER(?) OR LOWER(REPLACE(REPLACE(board_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(?, ':', ''), '-', '')))
              AND COALESCE(is_active, 1) = 1
            ORDER BY updated_at DESC LIMIT 1
            """,
            (norm_mac, norm_mac),
        ).fetchone()
        if row and row["user_id"]:
            return int(row["user_id"])
        return None

    def find_recent_tool_caller_for_unassigned_board(self, device_mac: str = "", minutes: int = 3) -> Optional[int]:
        """
        Deteksi otomatis user yang baru saja memanggil tool MCP dalam kurun waktu N menit terakhir,
        dengan verifikasi bahwa user tersebut memiliki slot yang belum terisi board lain.
        """
        clean_mac = normalize_mac_address(device_mac) if device_mac else ""
        conn = self._get_conn()
        try:
            cur = conn.execute(
                """
                SELECT owner_id, MAX(id) as last_call_id
                FROM chat_history
                WHERE datetime(created_at) >= datetime('now', '-' || ? || ' minutes')
                GROUP BY owner_id
                ORDER BY last_call_id DESC
                LIMIT 5
                """,
                (int(minutes),),
            )
            candidates = [dict(r) for r in cur.fetchall()]
            for cand in candidates:
                cand_id = cand.get("owner_id")
                if not cand_id:
                    continue
                cur_tok = conn.execute(
                    "SELECT slot_number, board_mac FROM xiaozhi_tokens WHERE user_id = ? AND is_active = 1 ORDER BY slot_number ASC",
                    (int(cand_id),),
                )
                tokens = [dict(r) for r in cur_tok.fetchall()]
                if not tokens:
                    continue
                has_matching = any(
                    (t.get("board_mac") or "").replace(":", "").lower() == clean_mac.replace(":", "").lower()
                    for t in tokens
                ) if clean_mac else False
                has_empty = any(not (t.get("board_mac") or "").strip() for t in tokens)
                if has_matching or has_empty:
                    return int(cand_id)
        except Exception as e:
            logger.debug("Error finding recent tool caller: %s", e)
        return None

    def find_active_user_for_unassigned_device(self, device_mac: str, query: str = "", video_id: str = "") -> Optional[int]:
        """
        Jika board belum terikat ke slot manapun:
        Cari user yang baru saja memanggil pemutaran lagu INI di audio_queue dalam kurun waktu 30 detik terakhir.
        Wajib match persis (video_id atau judul lagu yang relevan).
        Jika tidak cocok persis dalam 30 detik, kembalikan None (jangan pernah mengaitkan board ke sembarang user).
        """
        conn = self._get_conn()
        # 1. Cek berdasarkan video_id yang sama persis dalam 30 detik terakhir
        if video_id:
            row = conn.execute(
                """
                SELECT owner_id FROM audio_queue
                WHERE video_id = ? AND datetime(created_at) >= datetime('now', '-30 seconds')
                ORDER BY id DESC LIMIT 1
                """,
                (video_id,),
            ).fetchone()
            if row and row["owner_id"]:
                return int(row["owner_id"])

        # 2. Cek berdasarkan title / search query yang cocok persis dalam 30 detik terakhir
        if query and len(query) >= 3:
            clean_q = query.strip()
            patterns = [
                r'^(kan|tolong|coba|mohon|harap|bisa|bisakah)\s+(lagu|putarkan|putar|mainkan)?\s*',
                r'^(putarkan|putar|mainkan|nyalakan|play)\s+(lagu|musik)?\s*',
                r'\s+(di\s+youtube|di\s+yt|sekarang|dong|ya|oke|ok|please)[\?\!\.\,]*$',
            ]
            stripped_q = clean_q
            changed = True
            while changed:
                before = stripped_q
                for p in patterns:
                    stripped_q = re.sub(p, '', stripped_q, flags=re.IGNORECASE).strip()
                stripped_q = re.sub(r'[\?\!\.\,]+$', '', stripped_q).strip()
                changed = (stripped_q != before)

            row = conn.execute(
                """
                SELECT owner_id FROM audio_queue
                WHERE (title LIKE ? OR (length(?) >= 3 AND title LIKE ?)) AND datetime(created_at) >= datetime('now', '-30 seconds')
                ORDER BY id DESC LIMIT 1
                """,
                (f"%{clean_q}%", stripped_q, f"%{stripped_q}%"),
            ).fetchone()
            if row and row["owner_id"]:
                return int(row["owner_id"])

        return None

    def expire_audio_commands(self, minutes: int = 30) -> int:
        conn = self._get_conn()
        cursor = conn.execute(
            """
            UPDATE audio_queue 
            SET status = 'played' 
            WHERE status = 'pending' 
              AND datetime(created_at) < datetime('now', ? || ' minutes')
            """,
            (f"-{abs(minutes)}",),
        )
        conn.commit()
        return cursor.rowcount

    def ping(self) -> bool:
        conn = self._get_conn()
        conn.execute("SELECT 1")
        return True

    def is_device_owned_by(self, device_id: str, owner_id: int) -> bool:
        dev = self.find_device_by_id(device_id)
        if not dev:
            return False
        return bool(dev.get("owner_id") is not None and int(dev.get("owner_id")) == int(owner_id))

    # ── Feature Settings ───────────────────────────────────────────────────

    def get_feature_settings(self, owner_id: int) -> Dict[str, Any]:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM feature_settings WHERE user_id = ?", (owner_id,)).fetchone()
        if not row:
            return {
                "virtual_smarthome_enabled": True,
                "youtube_music_enabled": True,
                "is_trial": False,
                "trial_plays_max": 0,
                "trial_plays_used": 0,
                "trial_unlocked_at": None,
            }
        return {
            "virtual_smarthome_enabled": bool(row["virtual_smarthome_enabled"]),
            "youtube_music_enabled": bool(row["youtube_music_enabled"]),
            "is_trial": bool(row["is_trial"]) if "is_trial" in row.keys() else False,
            "trial_plays_max": int(row["trial_plays_max"]) if "trial_plays_max" in row.keys() else 0,
            "trial_plays_used": int(row["trial_plays_used"]) if "trial_plays_used" in row.keys() else 0,
            "trial_unlocked_at": row["trial_unlocked_at"] if "trial_unlocked_at" in row.keys() else None,
        }

    def set_feature_setting(self, owner_id: int, key: str, value: bool) -> None:
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO feature_settings (user_id, {key}, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET {key}=excluded.{key}, updated_at=excluded.updated_at
        """.format(key=key), (owner_id, int(value), utc_now()))
        conn.commit()

    def get_user_features(self, owner_id: int) -> Dict[str, Any]:
        settings = self.get_feature_settings(owner_id)
        return {
            "youtube_music": settings.get("youtube_music_enabled", True),
            "virtual_smarthome": settings.get("virtual_smarthome_enabled", True),
            "is_trial": settings.get("is_trial", False),
            "trial_plays_max": settings.get("trial_plays_max", 0),
            "trial_plays_used": settings.get("trial_plays_used", 0),
            "trial_unlocked_at": settings.get("trial_unlocked_at"),
        }

    def set_user_feature(self, owner_id: int, feature: str, enabled: bool) -> None:
        key = f"{feature}_enabled"
        self.set_feature_setting(owner_id, key, enabled)

    def set_trial_settings(self, owner_id: int, plays_max: int) -> None:
        """Set user to trial mode with specified playback quota in SQLite."""
        max_quota = max(1, min(25, int(plays_max)))
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO feature_settings (user_id, youtube_music_enabled, is_trial, trial_plays_max, trial_plays_used, updated_at)
            VALUES (?, 1, 1, ?, 0, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                youtube_music_enabled = 1,
                is_trial = 1,
                trial_plays_max = excluded.trial_plays_max,
                trial_plays_used = 0,
                updated_at = excluded.updated_at
        """, (owner_id, max_quota, utc_now()))
        conn.commit()

    def consume_trial_playback(self, owner_id: int) -> Dict[str, Any]:
        """Record YouTube playback consumption for a trial user in SQLite."""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM feature_settings WHERE user_id = ?", (owner_id,)).fetchone()
        if not row:
            return {"allowed": True, "is_trial": False}

        is_trial = bool(row["is_trial"]) if "is_trial" in row.keys() else False
        yt_enabled = bool(row["youtube_music_enabled"])

        if not is_trial:
            if not yt_enabled:
                return {
                    "allowed": False,
                    "is_trial": False,
                    "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."
                }
            return {"allowed": True, "is_trial": False}

        used = int(row["trial_plays_used"]) if "trial_plays_used" in row.keys() else 0
        max_plays = int(row["trial_plays_max"]) if "trial_plays_max" in row.keys() else 0

        if used >= max_plays or not yt_enabled:
            if yt_enabled:
                conn.execute(
                    "UPDATE feature_settings SET youtube_music_enabled = 0, updated_at = ? WHERE user_id = ?",
                    (utc_now(), owner_id)
                )
                conn.commit()
            return {
                "allowed": False,
                "is_trial": True,
                "used": used,
                "max": max_plays,
                "reason": "trial_expired",
                "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."
            }

        new_used = used + 1
        should_disable = (new_used >= max_plays)
        new_yt = 0 if should_disable else 1

        conn.execute("""
            UPDATE feature_settings 
            SET trial_plays_used = ?,
                youtube_music_enabled = ?,
                updated_at = ?
            WHERE user_id = ?
        """, (new_used, new_yt, utc_now(), owner_id))
        conn.commit()

        return {
            "allowed": True,
            "is_trial": True,
            "used": new_used,
            "max": max_plays,
            "exhausted": should_disable,
        }

    def unlock_trial_user(self, owner_id: int, admin_id: Optional[int] = None) -> bool:
        """Unlock a trial user permanently in SQLite."""
        conn = self._get_conn()
        conn.execute("""
            UPDATE feature_settings
            SET is_trial = 0,
                youtube_music_enabled = 1,
                trial_unlocked_at = ?,
                updated_at = ?
            WHERE user_id = ?
        """, (utc_now(), utc_now(), owner_id))
        conn.commit()
        return True

    # ── User Limits ────────────────────────────────────────────────────────

    def user_quota(self, owner_id: int) -> Dict[str, Any]:
        conn = self._get_conn()
        is_admin = self._is_admin(owner_id)
        usage = {
            "materials": conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ?", (owner_id,)).fetchone()[0],
            "live_apis": conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ? AND source_type = ?", (owner_id, LIVE_API_SOURCE_TYPE)).fetchone()[0],
            "relay_rooms": conn.execute("SELECT COUNT(*) FROM relay_rooms WHERE owner_id = ?", (owner_id,)).fetchone()[0],
        }
        if is_admin:
            return {
                "is_admin": True,
                "limits": {k: 0 for k in USER_LIMIT_DEFAULTS},
                "usage": usage,
                "materials": self._quota_item(usage["materials"], 0),
                "words_per_material": self._quota_item(0, 0),
                "live_apis": self._quota_item(usage["live_apis"], 0),
                "relay_rooms": self._quota_item(usage["relay_rooms"], 0),
                "alerts": [],
                "features": self.get_user_features(owner_id),
            }

        limits = self._get_user_limits_dict(owner_id)
        quota = {
            "is_admin": False,
            "limits": limits,
            "usage": usage,
            "materials": self._quota_item(usage["materials"], limits["max_materials"]),
            "words_per_material": self._quota_item(0, limits["max_words_per_material"]),
            "live_apis": self._quota_item(usage["live_apis"], limits["max_live_apis"]),
            "relay_rooms": self._quota_item(usage["relay_rooms"], limits["max_relay_rooms"]),
            "alerts": [],
            "features": self.get_user_features(owner_id),
        }
        if quota["materials"]["reached"]:
            quota["alerts"].append("Batas total materi sudah tercapai.")
        if quota["live_apis"]["reached"]:
            quota["alerts"].append("Batas API realtime sudah tercapai.")
        if quota["relay_rooms"]["reached"]:
            quota["alerts"].append("Batas perangkat Relay Nyata sudah tercapai.")
        return quota

    @staticmethod
    def _quota_item(used: int, limit: int) -> Dict[str, Any]:
        used = max(0, int(used or 0))
        limit = max(0, int(limit or 0))
        unlimited = limit == 0
        remaining = None if unlimited else max(0, limit - used)
        return {
            "used": used,
            "limit": limit,
            "unlimited": unlimited,
            "remaining": remaining,
            "reached": bool(limit and used >= limit),
            "label": "Tanpa batas" if unlimited else f"{used}/{limit}",
        }

    def set_user_limits(self, target_user_id: int, **kwargs) -> Dict[str, int]:
        conn = self._get_conn()
        limits = {k: parse_limit_value(v, field=k) for k, v in kwargs.items()}
        conn.execute("""
            INSERT INTO user_limits (user_id, max_materials, max_words_per_material, max_live_apis, max_relay_rooms, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                max_materials=excluded.max_materials,
                max_words_per_material=excluded.max_words_per_material,
                max_live_apis=excluded.max_live_apis,
                max_relay_rooms=excluded.max_relay_rooms,
                updated_at=excluded.updated_at
        """, (target_user_id, limits.get("max_materials", 3), limits.get("max_words_per_material", 6000), limits.get("max_live_apis", 2), limits.get("max_relay_rooms", 7), utc_now(), utc_now()))
        conn.commit()
        return limits

    def list_admin_manageable_users(self, admin_username: str = "") -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM users WHERE role != 'admin' ORDER BY id DESC").fetchall()
        result = []

        # Get all MCP connection states (import here to avoid circular import)
        try:
            from xiaozhi.services.mcp_service import mcp_connection_states, mcp_state_lock
            with mcp_state_lock:
                all_mcp_states = {str(k): dict(state) for k, state in mcp_connection_states.items()}
        except ImportError:
            all_mcp_states = {}

        for row in rows:
            user_id = row["id"]
            usage = {
                "materials": conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ?", (user_id,)).fetchone()[0],
                "live_apis": conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ? AND source_type = ?", (user_id, LIVE_API_SOURCE_TYPE)).fetchone()[0],
                "relay_rooms": conn.execute("SELECT COUNT(*) FROM relay_rooms WHERE owner_id = ?", (user_id,)).fetchone()[0],
            }
            limits_row = conn.execute("SELECT * FROM user_limits WHERE user_id = ?", (user_id,)).fetchone()
            limits = dict(USER_LIMIT_DEFAULTS)
            if limits_row:
                limits_dict = dict(limits_row)
                limits = {k: limits_dict.get(k, v) for k, v in USER_LIMIT_DEFAULTS.items()}

            # Get registered device / MAC address
            dev_row = conn.execute(
                "SELECT device_id, device_name FROM registered_devices WHERE owner_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,)
            ).fetchone()
            device_mac = str(dev_row["device_id"]).upper() if dev_row and dev_row["device_id"] else ""
            device_name = dev_row["device_name"] if dev_row and dev_row["device_name"] else ""

            # Detail 3 slot XiaoZhi tokens
            tok_rows = conn.execute(
                "SELECT slot_number, device_label, board_mac, token_hash FROM xiaozhi_tokens WHERE user_id = ? ORDER BY slot_number ASC",
                (user_id,)
            ).fetchall()
            user_slots = []
            for tr in tok_rows:
                s_num = int(tr["slot_number"] or 1)
                s_mac = (tr["board_mac"] or "").strip().upper()
                s_label = tr["device_label"] or f"Slot {s_num}"
                s_hash = tr["token_hash"] or ""
                s_state = all_mcp_states.get(f"{user_id}:{s_num}", {})
                s_connected = bool(s_state.get("connected", False))
                user_slots.append({
                    "slot_number": s_num,
                    "device_label": s_label,
                    "board_mac": s_mac,
                    "is_locked": bool(s_mac),
                    "connected": s_connected,
                    "message": s_state.get("message", ""),
                    "token_hash": s_hash,
                })

            if not device_mac and user_slots:
                for s_item in user_slots:
                    if s_item["board_mac"]:
                        device_mac = s_item["board_mac"]
                        break

            # Check if user is currently playing music in playback_tracker
            active_session = None
            try:
                from xiaozhi.services.playback_tracker import playback_tracker
                active_session = playback_tracker.get_session_by_user(user_id)
                if not active_session and device_mac:
                    active_session = playback_tracker.get_session_by_mac(device_mac)
            except Exception:
                pass

            is_playing = active_session is not None
            current_track = active_session.title if active_session else ""
            if not device_mac and active_session and active_session.device_mac:
                sess_mac = str(active_session.device_mac).strip()
                if len(sess_mac) >= 11 and not sess_mac.lower().startswith("esp32 board"):
                    clean_mac = sess_mac[6:] if sess_mac.lower().startswith("esp32-") else sess_mac
                    clean_mac = clean_mac.strip().upper()
                    if len(clean_mac) >= 11:
                        device_mac = clean_mac
                        device_name = f"ESP32 ({device_mac[-5:]})"
                        try:
                            self.register_device(user_id, device_id=device_mac, name=device_name)
                        except Exception:
                            pass

            if not device_mac:
                try:
                    from xiaozhi.services.playback_tracker import playback_tracker
                    last = playback_tracker.get_last_played(user_id)
                    if last and last.get("device_mac"):
                        last_mac = str(last["device_mac"]).strip()
                        if len(last_mac) >= 11 and not last_mac.lower().startswith("esp32 board"):
                            clean_mac = last_mac[6:] if last_mac.lower().startswith("esp32-") else last_mac
                            clean_mac = clean_mac.strip().upper()
                            if len(clean_mac) >= 11:
                                device_mac = clean_mac
                                device_name = f"ESP32 ({device_mac[-5:]})"
                                self.register_device(user_id, device_id=device_mac, name=device_name)
                except Exception:
                    pass

            # Check MCP status from real-time connection states
            mcp_state = all_mcp_states.get(str(user_id), {}) or all_mcp_states.get(f"{user_id}:1", {})
            has_token = len(user_slots) > 0
            is_connected = any(s["connected"] for s in user_slots) if user_slots else mcp_state.get("connected", False)

            user_email = (row["google_email"] if "google_email" in row.keys() and row["google_email"] else "") or (row["firebase_email"] if "firebase_email" in row.keys() and row["firebase_email"] else "") or ""
            result.append({
                "id": user_id,
                "username": row["username"],
                "email": user_email.strip().lower(),
                "google_email": row["google_email"] if "google_email" in row.keys() and row["google_email"] else "",
                "firebase_email": row["firebase_email"] if "firebase_email" in row.keys() and row["firebase_email"] else "",
                "role": row["role"],
                "created_at": row["created_at"],
                "limits": limits,
                "usage": usage,
                "features": self.get_user_features(user_id),
                "device_mac": device_mac,
                "device_name": device_name,
                "slots": user_slots,
                "is_playing": is_playing,
                "current_track": current_track,
                "mcp_status": {
                    "has_token": has_token,
                    "connected": is_connected,
                    "message": mcp_state.get("message", ""),
                    "updated_at": mcp_state.get("updated_at", ""),
                },
            })
        # Prioritas Urutan Tampilan Admin:
        # 1. Paling atas: User yang sedang memutar YouTube Music
        # 2. Kedua: User yang sudah terhubung ke MCP
        # 3. Ketiga: User lainnya (diurutkan berdasarkan user baru / id desc)
        result.sort(key=lambda u: (
            0 if u.get("is_playing") else 1,
            0 if u.get("mcp_status", {}).get("connected") else 1,
            -int(u.get("id", 0))
        ))
        return result

    def get_pending_relay_commands(self, owner_id: int, room_id: int) -> List[Dict[str, Any]]:
        return []

    # ── Reminders ─────────────────────────────────────────────────────────

    def add_reminder(self, owner_id: int, reminder_id: str, message: str, scheduled_at: str) -> Dict[str, Any]:
        conn = self._get_conn()
        now = utc_now()
        conn.execute(
            "INSERT INTO reminders (id, owner_id, message, scheduled_at, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (reminder_id, owner_id, message, scheduled_at, now)
        )
        conn.commit()
        return {
            "id": reminder_id,
            "owner_id": owner_id,
            "message": message,
            "scheduled_at": scheduled_at,
            "status": "pending",
            "created_at": now,
        }

    def list_reminders(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM reminders WHERE owner_id = ? ORDER BY scheduled_at",
            (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_reminder(self, owner_id: int, reminder_id: str, *, pending_only: bool = False) -> bool:
        conn = self._get_conn()
        sql = "DELETE FROM reminders WHERE id = ? AND owner_id = ?"
        if pending_only:
            sql += " AND status = 'pending'"
        cursor = conn.execute(sql, (reminder_id, owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def get_due_reminders(self) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        now = utc_now()
        rows = conn.execute(
            "UPDATE reminders SET status = 'triggered' "
            "WHERE status = 'pending' AND julianday(scheduled_at) <= julianday(?) RETURNING *",
            (now,)
        ).fetchall()
        conn.commit()
        return [dict(row) for row in rows]

    def mark_reminder_sent(self, reminder_id: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE reminders SET status = 'sent', sent_at = ? WHERE id = ?",
            (utc_now(), reminder_id)
        )
        conn.commit()

    # ── MCP User Settings ─────────────────────────────────────────────────

    def get_mcp_settings(self, user_id: int) -> Dict[str, Any]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM mcp_user_settings WHERE user_id = ?",
            (user_id,)
        ).fetchone()
        if not row:
            return {"user_id": user_id, "mcp_blocked": False, "blocked_at": None, "blocked_reason": None}
        return {
            "user_id": row["user_id"],
            "mcp_blocked": bool(row["mcp_blocked"]),
            "blocked_at": row["blocked_at"],
            "blocked_reason": row["blocked_reason"],
        }

    def set_mcp_blocked(self, user_id: int, blocked: bool, reason: str = "") -> None:
        conn = self._get_conn()
        now = utc_now()
        conn.execute("""
            INSERT INTO mcp_user_settings (user_id, mcp_blocked, blocked_at, blocked_reason, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                mcp_blocked=excluded.mcp_blocked,
                blocked_at=excluded.blocked_at,
                blocked_reason=excluded.blocked_reason,
                updated_at=excluded.updated_at
        """, (user_id, int(blocked), now if blocked else None, reason if blocked else "", now, now))
        conn.commit()

    def is_mcp_blocked(self, user_id: int) -> bool:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT mcp_blocked FROM mcp_user_settings WHERE user_id = ?",
            (user_id,)
        ).fetchone()
        return bool(row["mcp_blocked"]) if row else False

    # ── MCP Tool Toggles ──────────────────────────────────────────────────

    def get_mcp_tool_toggles(self, user_id: int) -> Dict[str, bool]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT tool_name, enabled FROM mcp_tool_toggles WHERE user_id = ?",
            (user_id,)
        ).fetchall()
        return {row["tool_name"]: bool(row["enabled"]) for row in rows}

    def set_mcp_tool_toggle(self, user_id: int, tool_name: str, enabled: bool) -> None:
        conn = self._get_conn()
        now = utc_now()
        conn.execute("""
            INSERT INTO mcp_tool_toggles (user_id, tool_name, enabled, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, tool_name) DO UPDATE SET
                enabled=excluded.enabled,
                updated_at=excluded.updated_at
        """, (user_id, tool_name, int(enabled), now, now))
        conn.commit()

    def is_mcp_tool_enabled(self, user_id: int, tool_name: str) -> bool:
        """Check if a specific MCP tool is enabled for a user. Default: True."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT enabled FROM mcp_tool_toggles WHERE user_id = ? AND tool_name = ?",
            (user_id, tool_name)
        ).fetchone()
        # Default is True (enabled) if no record exists
        return bool(row["enabled"]) if row else True

    def get_all_mcp_settings_for_admin(self) -> List[Dict[str, Any]]:
        """Get MCP settings for all users (admin view)."""
        conn = self._get_conn()
        rows = conn.execute("""
            SELECT u.id as user_id, u.username,
                   COALESCE(s.mcp_blocked, 0) as mcp_blocked,
                   s.blocked_at, s.blocked_reason
            FROM users u
            LEFT JOIN mcp_user_settings s ON u.id = s.user_id
            WHERE u.role != 'admin'
            ORDER BY u.username
        """).fetchall()
        return [dict(row) for row in rows]

    # ── Community Chat ────────────────────────────────────────────────────

    def add_community_chat(
        self,
        user_id: int,
        username: str,
        role: str,
        content: str = "",
        msg_type: str = "text",
        voice_filename: Optional[str] = None,
        voice_duration: int = 0,
        reply_to_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Add a new community chat message and return full message dictionary."""
        conn = self._get_conn()
        now_dt = datetime.now()
        created_at = utc_now()
        created_date = now_dt.strftime("%Y-%m-%d")

        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO community_chats (
                user_id, username, role, content, msg_type,
                voice_filename, voice_duration, reply_to_id, created_at, created_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                username,
                role,
                content or "",
                msg_type,
                voice_filename,
                int(voice_duration or 0),
                reply_to_id,
                created_at,
                created_date,
            ),
        )
        message_id = cursor.lastrowid
        conn.commit()

        # Resolve reply_to if present
        reply_to = None
        if reply_to_id:
            reply_to = self.get_community_chat(reply_to_id)

        return {
            "id": message_id,
            "user_id": user_id,
            "username": username,
            "role": role,
            "content": content or "",
            "msg_type": msg_type,
            "voice_filename": voice_filename,
            "voice_duration": int(voice_duration or 0),
            "reply_to_id": reply_to_id,
            "reply_to": reply_to,
            "created_at": created_at,
            "created_date": created_date,
        }

    def get_community_chat(self, message_id: int) -> Optional[Dict[str, Any]]:
        """Get a specific community chat message by ID."""
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT c.*,
                   r.username AS reply_username,
                   r.role AS reply_role,
                   r.content AS reply_content,
                   r.msg_type AS reply_msg_type
            FROM community_chats c
            LEFT JOIN community_chats r ON c.reply_to_id = r.id
            WHERE c.id = ?
            """,
            (message_id,),
        ).fetchone()
        if not row:
            return None

        data = dict(row)
        reply_data = None
        if data.get("reply_to_id") and data.get("reply_username"):
            reply_data = {
                "id": data["reply_to_id"],
                "username": data["reply_username"],
                "role": data["reply_role"],
                "content": data["reply_content"],
                "msg_type": data["reply_msg_type"],
            }
        data["reply_to"] = reply_data
        return data

    def list_community_chats(
        self, limit: int = 100, before_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """List community chat messages in chronological order (oldest to newest)."""
        conn = self._get_conn()
        if before_id:
            rows = conn.execute(
                """
                SELECT c.*,
                       r.username AS reply_username,
                       r.role AS reply_role,
                       r.content AS reply_content,
                       r.msg_type AS reply_msg_type
                FROM community_chats c
                LEFT JOIN community_chats r ON c.reply_to_id = r.id
                WHERE c.id < ?
                ORDER BY c.id DESC
                LIMIT ?
                """,
                (before_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT c.*,
                       r.username AS reply_username,
                       r.role AS reply_role,
                       r.content AS reply_content,
                       r.msg_type AS reply_msg_type
                FROM community_chats c
                LEFT JOIN community_chats r ON c.reply_to_id = r.id
                ORDER BY c.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        messages = []
        for r in rows:
            data = dict(r)
            reply_data = None
            if data.get("reply_to_id") and data.get("reply_username"):
                reply_data = {
                    "id": data["reply_to_id"],
                    "username": data["reply_username"],
                    "role": data["reply_role"],
                    "content": data["reply_content"],
                    "msg_type": data["reply_msg_type"],
                }
            data["reply_to"] = reply_data
            messages.append(data)

        # Reverse so that oldest is first in the list (chronological order)
        messages.reverse()
        return messages

    def delete_community_chat(
        self, message_id: int, user_id: int, is_admin: bool = False
    ) -> bool:
        """Delete a community chat message if owned by user or if caller is admin."""
        conn = self._get_conn()
        msg = conn.execute(
            "SELECT user_id FROM community_chats WHERE id = ?", (message_id,)
        ).fetchone()
        if not msg:
            return False

        if not is_admin and msg["user_id"] != user_id:
            return False

        conn.execute("DELETE FROM community_chats WHERE id = ?", (message_id,))
        conn.commit()
        return True

    def get_unread_chat_count(self, user_id: int) -> int:
        """Get number of new community messages since user's last read message."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT last_read_message_id FROM user_chat_read_state WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        last_id = row["last_read_message_id"] if row else 0

        unread = conn.execute(
            "SELECT COUNT(*) as cnt FROM community_chats WHERE id > ? AND user_id != ?",
            (last_id, user_id),
        ).fetchone()
        return int(unread["cnt"]) if unread else 0

    def mark_chat_read(self, user_id: int, last_message_id: Optional[int] = None) -> None:
        """Update the user's last read community message ID."""
        conn = self._get_conn()
        now = utc_now()
        if last_message_id is None:
            max_row = conn.execute("SELECT MAX(id) as max_id FROM community_chats").fetchone()
            last_message_id = max_row["max_id"] if (max_row and max_row["max_id"]) else 0

        conn.execute(
            """
            INSERT INTO user_chat_read_state (user_id, last_read_message_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                last_read_message_id = MAX(user_chat_read_state.last_read_message_id, excluded.last_read_message_id),
                updated_at = excluded.updated_at
            """,
            (user_id, int(last_message_id or 0), now),
        )
        conn.commit()

    # ── User Playlists ─────────────────────────────────────────────────────

    def add_playlist_track(
        self, owner_id: int, title: str, youtube_url: str, video_id: str, artist: str = "", duration: str = ""
    ) -> Dict[str, Any]:
        conn = self._get_conn()
        cur = conn.execute(
            "SELECT COALESCE(MAX(track_number), 0) + 1 AS next_num FROM user_playlists WHERE owner_id = ?",
            (int(owner_id),),
        )
        next_num = cur.fetchone()["next_num"]
        now = utc_now()
        cursor = conn.execute(
            """
            INSERT INTO user_playlists (owner_id, track_number, title, youtube_url, video_id, artist, duration, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(owner_id),
                int(next_num),
                clean_text(title, max_len=200, field="Judul"),
                str(youtube_url).strip(),
                str(video_id).strip(),
                clean_text(artist or "", max_len=120, field="Artis"),
                clean_text(duration or "", max_len=30, field="Durasi"),
                now,
                now,
            ),
        )
        new_id = cursor.lastrowid
        conn.commit()
        row = conn.execute("SELECT * FROM user_playlists WHERE id = ?", (new_id,)).fetchone()
        return dict(row)

    def get_user_playlist(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM user_playlists WHERE owner_id = ? ORDER BY track_number ASC, id ASC",
            (int(owner_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_playlist_track(self, owner_id: int, track_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM user_playlists WHERE id = ? AND owner_id = ?",
            (int(track_id), int(owner_id)),
        ).fetchone()
        return dict(row) if row else None

    def update_playlist_track(
        self,
        owner_id: int,
        track_id: int,
        title: Optional[str] = None,
        youtube_url: Optional[str] = None,
        video_id: Optional[str] = None,
        artist: Optional[str] = None,
        track_number: Optional[int] = None,
        duration: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        updates = []
        params = []
        if title is not None:
            updates.append("title = ?")
            params.append(clean_text(title, max_len=200, field="Judul"))
        if youtube_url is not None:
            updates.append("youtube_url = ?")
            params.append(str(youtube_url).strip())
        if video_id is not None:
            updates.append("video_id = ?")
            params.append(str(video_id).strip())
        if artist is not None:
            updates.append("artist = ?")
            params.append(clean_text(artist, max_len=120, field="Artis"))
        if track_number is not None:
            updates.append("track_number = ?")
            params.append(int(track_number))
        if duration is not None:
            updates.append("duration = ?")
            params.append(clean_text(duration, max_len=50, field="Durasi"))
        if not updates:
            return self.get_playlist_track(owner_id, track_id)

        updates.append("updated_at = ?")
        params.append(utc_now())
        params.extend([int(track_id), int(owner_id)])

        conn = self._get_conn()
        conn.execute(
            f"UPDATE user_playlists SET {', '.join(updates)} WHERE id = ? AND owner_id = ?",
            params,
        )
        conn.commit()
        return self.get_playlist_track(owner_id, track_id)

    def delete_playlist_track(self, owner_id: int, track_id: int) -> bool:
        conn = self._get_conn()
        cur = conn.execute(
            "DELETE FROM user_playlists WHERE id = ? AND owner_id = ?",
            (int(track_id), int(owner_id)),
        )
        deleted = cur.rowcount > 0
        if deleted:
            rows = conn.execute(
                "SELECT id FROM user_playlists WHERE owner_id = ? ORDER BY track_number ASC, id ASC",
                (int(owner_id),),
            ).fetchall()
            for idx, r in enumerate(rows, start=1):
                conn.execute("UPDATE user_playlists SET track_number = ? WHERE id = ?", (idx, r["id"]))
        conn.commit()
        return deleted

    def is_video_id_in_any_playlist(self, video_id: str) -> bool:
        safe_vid = str(video_id or "").strip()
        if not safe_vid:
            return False
        conn = self._get_conn()
        row = conn.execute(
            "SELECT id FROM user_playlists WHERE video_id = ? LIMIT 1",
            (safe_vid,),
        ).fetchone()
        return row is not None

    def increment_playlist_play_count(
        self, owner_id: int, track_id: Optional[int] = None, video_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        if not track_id and not video_id:
            return None
        now = utc_now()
        conn = self._get_conn()
        if track_id:
            conn.execute(
                """
                UPDATE user_playlists
                SET play_count = play_count + 1, last_played_at = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (now, now, int(track_id), int(owner_id)),
            )
            conn.commit()
            return self.get_playlist_track(owner_id, track_id)
        else:
            conn.execute(
                """
                UPDATE user_playlists
                SET play_count = play_count + 1, last_played_at = ?, updated_at = ?
                WHERE video_id = ? AND owner_id = ?
                """,
                (now, now, str(video_id).strip(), int(owner_id)),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM user_playlists WHERE video_id = ? AND owner_id = ? LIMIT 1",
                (str(video_id).strip(), int(owner_id)),
            ).fetchone()
            return dict(row) if row else None

    def get_top_played_playlist(self, owner_id: int, limit: int = 5) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT * FROM user_playlists 
            WHERE owner_id = ? AND play_count > 0
            ORDER BY play_count DESC, last_played_at DESC, id ASC 
            LIMIT ?
            """,
            (int(owner_id), int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def find_playlist_track_by_video_id(self, video_id: str, owner_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if not video_id:
            return None
        conn = self._get_conn()
        if owner_id is not None:
            row = conn.execute(
                "SELECT * FROM user_playlists WHERE video_id = ? AND owner_id = ? LIMIT 1",
                (str(video_id).strip(), int(owner_id)),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM user_playlists WHERE video_id = ? LIMIT 1",
                (str(video_id).strip(),),
            ).fetchone()
        return dict(row) if row else None

    def find_playlist_track_by_query(self, owner_id: int, query: str) -> Optional[Dict[str, Any]]:
        raw_q = (query or "").strip()
        if not raw_q:
            return None

        import re
        from xiaozhi.core.utils import detect_media_url_source, extract_youtube_video_id, is_generic_playlist_query

        # Check track number in query: ONLY if query is literally a number (e.g. "1") or has explicit keyword ("nomor 2", "lagu 1", "track 3", "playlist 1")
        track_num = None
        if raw_q.isdigit():
            track_num = int(raw_q)
        else:
            explicit_track_match = re.search(r"\b(?:nomor|no\.?|ke-?|track|urutan|playlist|lagu|musik)\s*(\d+)\b", raw_q.lower())
            if explicit_track_match:
                track_num = int(explicit_track_match.group(1))

        conn = self._get_conn()
        if track_num is not None:
            row = conn.execute(
                "SELECT * FROM user_playlists WHERE owner_id = ? AND track_number = ?",
                (int(owner_id), track_num),
            ).fetchone()
            if row:
                return dict(row)

        # Check if query is Media URL or Video ID (YouTube, TikTok, atau internal stream URL)
        media_info = detect_media_url_source(raw_q)
        vid = media_info["video_id"] if media_info else extract_youtube_video_id(raw_q)
        if vid:
            row = conn.execute(
                "SELECT * FROM user_playlists WHERE owner_id = ? AND video_id = ?",
                (int(owner_id), vid),
            ).fetchone()
            if row:
                return dict(row)

        # Jika query hanya permintaan umum memutar playlist tanpa nama lagu spesifik, kembalikan None agar asisten bertanya
        if is_generic_playlist_query(raw_q):
            return None

        # Check by title / artist similarity
        clean_kw = re.sub(r"(?i)\b(putar|mainkan|setel|dengarkan|lagu|musik|dari playlist|di playlist|playlist|saya|favorit|pribadi)\b", "", raw_q).strip()
        target_q = clean_kw if clean_kw else raw_q
        if not target_q:
            return None

        row = conn.execute(
            """
            SELECT * FROM user_playlists 
            WHERE owner_id = ? AND (LOWER(title) LIKE ? OR LOWER(artist) LIKE ?)
            ORDER BY (LOWER(title) = ?) DESC, play_count DESC, id ASC
            LIMIT 1
            """,
            (int(owner_id), f"%{target_q.lower()}%", f"%{target_q.lower()}%", target_q.lower()),
        ).fetchone()
        return dict(row) if row else None

    # ── Akses Plus Management (Multi-Slot & Playlist Quotas) ───────────────────

    def get_user_access_plus(self, user_id: int) -> Dict[str, Any]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT mcp_multislot_allowed, playlist_quota_enabled, max_playlist_tracks, notes, updated_at FROM user_access_plus_settings WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if not row:
            return {
                "user_id": int(user_id),
                "mcp_multislot_allowed": True,
                "playlist_quota_enabled": False,
                "max_playlist_tracks": 15,
                "notes": "",
            }
        r = dict(row)
        return {
            "user_id": int(user_id),
            "mcp_multislot_allowed": bool(r["mcp_multislot_allowed"]),
            "playlist_quota_enabled": bool(r["playlist_quota_enabled"]),
            "max_playlist_tracks": int(r["max_playlist_tracks"] or 15),
            "notes": r.get("notes") or "",
        }

    def set_user_access_plus(
        self,
        user_id: int,
        mcp_multislot_allowed: Optional[bool] = None,
        playlist_quota_enabled: Optional[bool] = None,
        max_playlist_tracks: Optional[int] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = utc_now()
        current = self.get_user_access_plus(user_id)
        new_multislot = current["mcp_multislot_allowed"] if mcp_multislot_allowed is None else bool(mcp_multislot_allowed)
        new_quota_enabled = current["playlist_quota_enabled"] if playlist_quota_enabled is None else bool(playlist_quota_enabled)
        new_max_tracks = current["max_playlist_tracks"] if max_playlist_tracks is None else int(max_playlist_tracks)
        new_notes = current["notes"] if notes is None else str(notes).strip()

        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO user_access_plus_settings (user_id, mcp_multislot_allowed, playlist_quota_enabled, max_playlist_tracks, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                mcp_multislot_allowed = excluded.mcp_multislot_allowed,
                playlist_quota_enabled = excluded.playlist_quota_enabled,
                max_playlist_tracks = excluded.max_playlist_tracks,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (int(user_id), 1 if new_multislot else 0, 1 if new_quota_enabled else 0, new_max_tracks, new_notes, now, now),
        )

        if not new_multislot:
            conn.execute(
                "UPDATE xiaozhi_tokens SET is_active = 0, updated_at = ? WHERE user_id = ? AND slot_number IN (2, 3)",
                (now, int(user_id)),
            )
        else:
            conn.execute(
                "UPDATE xiaozhi_tokens SET is_active = 1, updated_at = ? WHERE user_id = ? AND slot_number IN (2, 3)",
                (now, int(user_id)),
            )

        if new_quota_enabled:
            conn.execute(
                """
                UPDATE user_playlists
                SET is_active = CASE WHEN track_number <= ? THEN 1 ELSE 0 END, updated_at = ?
                WHERE owner_id = ?
                """,
                (new_max_tracks, now, int(user_id)),
            )
        else:
            conn.execute(
                "UPDATE user_playlists SET is_active = 1, updated_at = ? WHERE owner_id = ?",
                (now, int(user_id)),
            )
        conn.commit()

        return {
            "user_id": int(user_id),
            "mcp_multislot_allowed": new_multislot,
            "playlist_quota_enabled": new_quota_enabled,
            "max_playlist_tracks": new_max_tracks,
            "notes": new_notes,
        }

    def set_user_slot_active(self, user_id: int, slot: int, is_active: bool) -> bool:
        now = utc_now()
        conn = self._get_conn()
        cur = conn.execute(
            "UPDATE xiaozhi_tokens SET is_active = ?, updated_at = ? WHERE user_id = ? AND slot_number = ?",
            (1 if is_active else 0, now, int(user_id), int(slot)),
        )
        conn.commit()
        return cur.rowcount > 0

    def set_user_playlist_track_active(self, user_id: int, track_id: int, is_active: bool) -> bool:
        now = utc_now()
        conn = self._get_conn()
        cur = conn.execute(
            "UPDATE user_playlists SET is_active = ?, updated_at = ? WHERE owner_id = ? AND id = ?",
            (1 if is_active else 0, now, int(user_id), int(track_id)),
        )
        conn.commit()
        return cur.rowcount > 0

    def count_user_playlist_tracks(self, owner_id: int, active_only: bool = False) -> int:
        conn = self._get_conn()
        if active_only:
            row = conn.execute("SELECT COUNT(*) as cnt FROM user_playlists WHERE owner_id = ? AND COALESCE(is_active, 1) = 1", (int(owner_id),)).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) as cnt FROM user_playlists WHERE owner_id = ?", (int(owner_id),)).fetchone()
        return int(row["cnt"]) if row else 0

    def list_access_plus_overview(self) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        users = [dict(r) for r in conn.execute("SELECT id, username, role, google_email, firebase_email, created_at FROM users WHERE role != 'admin' ORDER BY id ASC").fetchall()]
        settings_map = {int(r["user_id"]): dict(r) for r in conn.execute("SELECT * FROM user_access_plus_settings").fetchall()}
        
        token_rows = [dict(r) for r in conn.execute("SELECT user_id, slot_number, device_label, board_mac, token_ciphertext, token_hash, COALESCE(is_active, 1) as is_active FROM xiaozhi_tokens").fetchall()]
        tokens_by_user = {}
        for r in token_rows:
            uid = int(r["user_id"])
            tokens_by_user.setdefault(uid, []).append(r)

        playlist_rows = [dict(r) for r in conn.execute("""
            SELECT owner_id,
                   COUNT(*) as total_tracks,
                   SUM(CASE WHEN COALESCE(is_active, 1) = 1 THEN 1 ELSE 0 END) as active_tracks,
                   SUM(CASE WHEN COALESCE(is_active, 1) = 0 THEN 1 ELSE 0 END) as disabled_tracks
            FROM user_playlists
            GROUP BY owner_id
        """).fetchall()]
        playlist_map = {int(r["owner_id"]): r for r in playlist_rows}

        result = []
        for u in users:
            uid = u["id"]
            plus_cfg = settings_map.get(uid, {})
            u_tokens = tokens_by_user.get(uid, [])
            pl_stats = playlist_map.get(uid, {"total_tracks": 0, "active_tracks": 0, "disabled_tracks": 0})
            u_email = ((u.get("google_email") or "") or (u.get("firebase_email") or "")).strip().lower()

            slot_map = {}
            for t in u_tokens:
                s_num = int(t.get("slot_number", 1) or 1)
                cipher = t.get("token_ciphertext", "")
                plain = decrypt_secret(cipher) if cipher else ""
                preview = f"{plain[:4]}...{plain[-4:]}" if len(plain) > 8 else plain
                slot_map[s_num] = {
                    "slot_number": s_num,
                    "device_label": t.get("device_label") or f"Slot {s_num}",
                    "board_mac": (t.get("board_mac") or "").upper(),
                    "preview": preview,
                    "token_hash": t.get("token_hash", ""),
                    "is_active": bool(t.get("is_active", 1)),
                }

            has_multislot = len(u_tokens) > 1 or 2 in slot_map or 3 in slot_map
            mcp_multislot_allowed = bool(plus_cfg.get("mcp_multislot_allowed", 1))
            playlist_quota_enabled = bool(plus_cfg.get("playlist_quota_enabled", 0))
            max_playlist_tracks = int(plus_cfg.get("max_playlist_tracks", 15) or 15)

            result.append({
                "user_id": uid,
                "username": u["username"],
                "email": u_email,
                "role": u["role"],
                "created_at": u.get("created_at", ""),
                "mcp_multislot_allowed": mcp_multislot_allowed,
                "playlist_quota_enabled": playlist_quota_enabled,
                "max_playlist_tracks": max_playlist_tracks,
                "notes": plus_cfg.get("notes", ""),
                "slots": slot_map,
                "total_slots": len(u_tokens),
                "has_multislot": has_multislot,
                "playlist": {
                    "has_playlist": int(pl_stats["total_tracks"] or 0) > 0,
                    "total_tracks": int(pl_stats["total_tracks"] or 0),
                    "active_tracks": int(pl_stats["active_tracks"] or 0),
                    "disabled_tracks": int(pl_stats["disabled_tracks"] or 0),
                },
                "is_restricted": (not mcp_multislot_allowed) or playlist_quota_enabled,
            })
        return result




