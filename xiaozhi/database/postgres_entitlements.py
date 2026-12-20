"""Feature access and quotas for PostgresStore."""
import logging
from typing import Any, Dict, List, Optional

from psycopg import sql
from xiaozhi.database.postgres_relay import _format_ts
from xiaozhi.database.feature_views import user_feature_summary

from xiaozhi.config import (
    LIVE_API_SOURCE_TYPE,
    USER_LIMIT_DEFAULTS,
)
from xiaozhi.core.utils import (
    parse_limit_value,
    utc_now,
)



logger = logging.getLogger("xiaozhi.postgres")


class PostgresEntitlementsMixin:
    def get_feature_settings(self, owner_id: int) -> Dict[str, Any]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM feature_settings WHERE user_id = %s", (int(owner_id),))
                row = cur.fetchone()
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
                    "is_trial": bool(row.get("is_trial", False)),
                    "trial_plays_max": int(row.get("trial_plays_max", 0) or 0),
                    "trial_plays_used": int(row.get("trial_plays_used", 0) or 0),
                    "trial_unlocked_at": str(row.get("trial_unlocked_at") or "") if row.get("trial_unlocked_at") else None,
                }

    def set_feature_setting(self, owner_id: int, key: str, value: bool, *, admin: bool = False) -> None:
        if key not in ("virtual_smarthome_enabled", "youtube_music_enabled"):
            raise ValueError(f"Feature setting '{key}' tidak dikenali.")
        with self._get_resource_conn(owner_id, role="admin" if admin else "user") as conn:
            with conn.cursor() as cur:
                query = sql.SQL("""
                    INSERT INTO feature_settings (user_id, {field}, updated_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT(user_id) DO UPDATE SET
                        {field} = EXCLUDED.{field},
                        updated_at = EXCLUDED.updated_at
                """).format(field=sql.Identifier(key))
                cur.execute(query, (int(owner_id), bool(value), utc_now()))
            conn.commit()

    def get_user_features(self, owner_id: int) -> Dict[str, Any]:
        return user_feature_summary(self.get_feature_settings(owner_id))

    def set_user_feature(self, owner_id: int, feature: str, enabled: bool) -> None:
        key = f"{feature}_enabled"
        self.set_feature_setting(owner_id, key, enabled, admin=True)

    def set_trial_settings(self, owner_id: int, plays_max: int) -> None:
        """Set user to trial mode with specified playback quota."""
        max_quota = max(1, min(25, int(plays_max)))
        with self._get_resource_conn(owner_id, role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO feature_settings (user_id, youtube_music_enabled, is_trial, trial_plays_max, trial_plays_used, updated_at)
                    VALUES (%s, TRUE, TRUE, %s, 0, %s)
                    ON CONFLICT(user_id) DO UPDATE SET
                        youtube_music_enabled = TRUE,
                        is_trial = TRUE,
                        trial_plays_max = EXCLUDED.trial_plays_max,
                        trial_plays_used = 0,
                        updated_at = EXCLUDED.updated_at
                """, (int(owner_id), max_quota, utc_now()))
            conn.commit()

    def consume_trial_playback(self, owner_id: int) -> Dict[str, Any]:
        """
        Record a YouTube playback consumption for a trial user.
        If user is non-trial, verifies youtube_music_enabled.
        If user is trial:
            - If trial_plays_used >= trial_plays_max: auto-disables youtube_music_enabled = False and returns allowed=False.
            - Otherwise increments trial_plays_used. If it reaches trial_plays_max, auto-disables youtube_music_enabled = False.
        """
        with self._get_resource_conn(owner_id, role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM feature_settings WHERE user_id = %s FOR UPDATE", (int(owner_id),))
                row = cur.fetchone()
                if not row:
                    return {"allowed": True, "is_trial": False}

                is_trial = bool(row.get("is_trial", False))
                yt_enabled = bool(row.get("youtube_music_enabled", True))

                if not is_trial:
                    if not yt_enabled:
                        return {
                            "allowed": False,
                            "is_trial": False,
                            "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."
                        }
                    return {"allowed": True, "is_trial": False}

                used = int(row.get("trial_plays_used", 0) or 0)
                max_plays = int(row.get("trial_plays_max", 0) or 0)

                if used >= max_plays or not yt_enabled:
                    if yt_enabled:
                        cur.execute(
                            "UPDATE feature_settings SET youtube_music_enabled = FALSE, updated_at = %s WHERE user_id = %s",
                            (utc_now(), int(owner_id))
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
                new_yt = False if should_disable else True

                cur.execute("""
                    UPDATE feature_settings
                    SET trial_plays_used = %s,
                        youtube_music_enabled = %s,
                        updated_at = %s
                    WHERE user_id = %s
                """, (new_used, new_yt, utc_now(), int(owner_id)))
                conn.commit()

                return {
                    "allowed": True,
                    "is_trial": True,
                    "used": new_used,
                    "max": max_plays,
                    "exhausted": should_disable,
                }

    def unlock_trial_user(self, owner_id: int, admin_id: Optional[int] = None) -> bool:
        """Unlock a trial user permanently: is_trial=False, youtube_music_enabled=True, trial_unlocked_at=now."""
        with self._get_resource_conn(owner_id, role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE feature_settings
                    SET is_trial = FALSE,
                        youtube_music_enabled = TRUE,
                        trial_unlocked_at = %s,
                        updated_at = %s
                    WHERE user_id = %s
                """, (utc_now(), utc_now(), int(owner_id)))
            conn.commit()
        return True

    def user_quota(self, owner_id: int) -> Dict[str, Any]:
        is_admin = self._is_admin(owner_id)
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) as cnt FROM materials WHERE owner_id = %s", (int(owner_id),))
                mat_cnt = cur.fetchone()["cnt"]
                cur.execute(
                    "SELECT COUNT(*) as cnt FROM materials WHERE owner_id = %s AND source_type = %s",
                    (int(owner_id), LIVE_API_SOURCE_TYPE),
                )
                api_cnt = cur.fetchone()["cnt"]
                cur.execute("SELECT COUNT(*) as cnt FROM relay_rooms WHERE owner_id = %s", (int(owner_id),))
                relay_cnt = cur.fetchone()["cnt"]

        usage = {"materials": mat_cnt, "live_apis": api_cnt, "relay_rooms": relay_cnt}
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
        limits = {k: parse_limit_value(v, field=k) for k, v in kwargs.items()}
        now = utc_now()
        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO user_limits (user_id, max_materials, max_words_per_material, max_live_apis, max_relay_rooms, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(user_id) DO UPDATE SET
                        max_materials = EXCLUDED.max_materials,
                        max_words_per_material = EXCLUDED.max_words_per_material,
                        max_live_apis = EXCLUDED.max_live_apis,
                        max_relay_rooms = EXCLUDED.max_relay_rooms,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        int(target_user_id),
                        limits.get("max_materials", 3),
                        limits.get("max_words_per_material", 6000),
                        limits.get("max_live_apis", 2),
                        limits.get("max_relay_rooms", 7),
                        now,
                        now,
                    ),
                )
            conn.commit()
        return limits

    def list_admin_manageable_users(self, admin_username: str = "") -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE role != 'admin' ORDER BY id DESC")
                rows = cur.fetchall()

        if not rows:
            return []

        # Get all MCP connection states once
        try:
            from xiaozhi.services.mcp_service import mcp_connection_states, mcp_state_lock
            with mcp_state_lock:
                all_mcp_states = {str(k): dict(state) for k, state in mcp_connection_states.items()}
        except ImportError:
            all_mcp_states = {}

        # Bulk-fetch all per-user data in 6 constant queries instead of 7*N N+1 queries
        mat_counts: Dict[int, tuple[int, int]] = {}
        relay_counts: Dict[int, int] = {}
        limits_by_uid: Dict[int, Dict[str, Any]] = {}
        devices_by_uid: Dict[int, tuple[str, str]] = {}
        tokens_by_uid: Dict[int, List[Dict[str, Any]]] = {}
        features_by_uid: Dict[int, Dict[str, Any]] = {}

        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT owner_id,
                           COUNT(*) AS mat_cnt,
                           COUNT(*) FILTER (WHERE source_type = %s) AS api_cnt
                    FROM materials
                    WHERE owner_id IS NOT NULL
                    GROUP BY owner_id
                    """,
                    (LIVE_API_SOURCE_TYPE,),
                )
                for r in cur.fetchall():
                    if r.get("owner_id") is not None:
                        mat_counts[int(r["owner_id"])] = (int(r["mat_cnt"] or 0), int(r["api_cnt"] or 0))

                cur.execute(
                    "SELECT owner_id, COUNT(*) AS cnt FROM relay_rooms WHERE owner_id IS NOT NULL GROUP BY owner_id"
                )
                for r in cur.fetchall():
                    if r.get("owner_id") is not None:
                        relay_counts[int(r["owner_id"])] = int(r["cnt"] or 0)

                cur.execute("SELECT * FROM user_limits WHERE user_id IS NOT NULL")
                for r in cur.fetchall():
                    if r.get("user_id") is not None:
                        limits_by_uid[int(r["user_id"])] = {
                            k: r.get(k, v) for k, v in USER_LIMIT_DEFAULTS.items()
                        }

                cur.execute(
                    """
                    SELECT DISTINCT ON (owner_id) owner_id, device_id, device_name
                    FROM registered_devices
                    WHERE owner_id IS NOT NULL
                    ORDER BY owner_id, id DESC
                    """
                )
                for r in cur.fetchall():
                    if r.get("owner_id") is not None:
                        mac = str(r["device_id"]).upper() if r.get("device_id") else ""
                        devices_by_uid[int(r["owner_id"])] = (mac, r.get("device_name") or "")

                cur.execute(
                    """
                    SELECT user_id, slot_number, device_label, board_mac, token_hash
                    FROM xiaozhi_tokens
                    WHERE user_id IS NOT NULL
                    ORDER BY user_id, slot_number ASC
                    """
                )
                for tr in cur.fetchall():
                    if tr.get("user_id") is not None:
                        tokens_by_uid.setdefault(int(tr["user_id"]), []).append(tr)

                cur.execute("SELECT * FROM feature_settings WHERE user_id IS NOT NULL")
                for fr in cur.fetchall():
                    if fr.get("user_id") is not None:
                        features_by_uid[int(fr["user_id"])] = {
                            "virtual_smarthome_enabled": bool(fr["virtual_smarthome_enabled"]),
                            "youtube_music_enabled": bool(fr["youtube_music_enabled"]),
                            "is_trial": bool(fr.get("is_trial", False)),
                            "trial_plays_max": int(fr.get("trial_plays_max", 0) or 0),
                            "trial_plays_used": int(fr.get("trial_plays_used", 0) or 0),
                            "trial_unlocked_at": (
                                str(fr.get("trial_unlocked_at") or "") if fr.get("trial_unlocked_at") else None
                            ),
                        }

        default_feature_settings = {
            "virtual_smarthome_enabled": True,
            "youtube_music_enabled": True,
            "is_trial": False,
            "trial_plays_max": 0,
            "trial_plays_used": 0,
            "trial_unlocked_at": None,
        }

        try:
            from xiaozhi.services.playback_tracker import playback_tracker
        except ImportError:
            playback_tracker = None

        result = []
        for row in rows:
            user_id = int(row["id"])
            mat_cnt, api_cnt = mat_counts.get(user_id, (0, 0))
            usage = {
                "materials": mat_cnt,
                "live_apis": api_cnt,
                "relay_rooms": relay_counts.get(user_id, 0),
            }
            limits = limits_by_uid.get(user_id) or dict(USER_LIMIT_DEFAULTS)
            device_mac, device_name = devices_by_uid.get(user_id, ("", ""))

            user_slots = []
            for tr in tokens_by_uid.get(user_id, []):
                s_num = int(tr.get("slot_number", 1) or 1)
                s_mac = (tr.get("board_mac") or "").strip().upper()
                s_label = tr.get("device_label") or f"Slot {s_num}"
                s_hash = tr.get("token_hash", "")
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

            active_session = None
            if playback_tracker is not None:
                try:
                    active_session = playback_tracker.get_session_by_user(user_id)
                    if not active_session and device_mac:
                        active_session = playback_tracker.get_session_by_mac(device_mac)
                except Exception:
                    pass
            is_playing = active_session is not None
            current_track = active_session.title if active_session else ""

            mcp_state = all_mcp_states.get(str(user_id), {}) or all_mcp_states.get(f"{user_id}:1", {})
            has_token = len(user_slots) > 0
            is_connected = any(s["connected"] for s in user_slots) if user_slots else mcp_state.get("connected", False)

            feat_settings = features_by_uid.get(user_id, default_feature_settings)
            user_email = (row.get("google_email") or row.get("firebase_email") or row.get("email") or "").strip().lower()
            result.append({
                "id": user_id,
                "username": row["username"],
                "email": user_email,
                "google_email": row.get("google_email") or "",
                "firebase_email": row.get("firebase_email") or "",
                "role": row["role"],
                "created_at": _format_ts(row.get("created_at")) or "",
                "limits": limits,
                "usage": usage,
                "features": user_feature_summary(feat_settings),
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

        result.sort(key=lambda u: (
            0 if u.get("is_playing") else 1,
            0 if u.get("mcp_status", {}).get("connected") else 1,
            -int(u.get("id", 0))
        ))
        return result
