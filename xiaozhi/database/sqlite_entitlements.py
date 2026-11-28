"""Feature access and quotas for SQLiteStore."""
import logging
from typing import Any, Dict, List, Optional

from xiaozhi.config import (
    LIVE_API_SOURCE_TYPE,
    USER_LIMIT_DEFAULTS,
)
from xiaozhi.core.utils import (
    parse_limit_value,
    utc_now,
)
from xiaozhi.database.feature_views import user_feature_summary



logger = logging.getLogger("xiaozhi.sqlite")


class SQLiteEntitlementsMixin:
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

    def set_feature_setting(self, owner_id: int, key: str, value: bool, *, admin: bool = False) -> None:
        if key not in ("virtual_smarthome_enabled", "youtube_music_enabled"):
            raise ValueError(f"Feature setting '{key}' tidak dikenali.")
        conn = self._get_conn()
        conn.execute("""
            INSERT INTO feature_settings (user_id, {key}, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET {key}=excluded.{key}, updated_at=excluded.updated_at
        """.format(key=key), (owner_id, int(value), utc_now()))
        conn.commit()

    def get_user_features(self, owner_id: int) -> Dict[str, Any]:
        return user_feature_summary(self.get_feature_settings(owner_id))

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
