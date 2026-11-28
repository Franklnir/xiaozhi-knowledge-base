"""Feature access and quotas for HFJsonStore."""
import logging
from typing import Any, Dict, List, Optional


# Optional HuggingFace Hub imports
try:
    from huggingface_hub import HfApi, hf_hub_download
except ImportError:
    HfApi = None
    hf_hub_download = None

from xiaozhi.config import (
    ADMIN_USERNAME,
    LIVE_API_SOURCE_TYPE,
    USER_FEATURE_FLAGS,
    USER_LIMIT_DEFAULTS,
)
from xiaozhi.core.security import (
    normalize_username,
)
from xiaozhi.core.utils import (
    count_text_words,
    parse_limit_value,
    utc_now,
)
from xiaozhi.services.mcp_service import mcp_connection_states



logger = logging.getLogger("xiaozhi.store")


class HFEntitlementsMixin:
    @staticmethod
    def _limits_from_row(row: Optional[Dict[str, Any]]) -> Dict[str, int]:
        limits = dict(USER_LIMIT_DEFAULTS)
        if row:
            for key in USER_LIMIT_DEFAULTS:
                try:
                    limits[key] = max(0, int(row.get(key, limits[key]) or 0))
                except (TypeError, ValueError):
                    limits[key] = USER_LIMIT_DEFAULTS[key]
        return limits

    def _limits_for_user_unlocked(self, data: Dict[str, Any], owner_id: int) -> Dict[str, int]:
        row = next(
            (item for item in data["user_limits"] if int(item.get("user_id", 0)) == int(owner_id)),
            None,
        )
        return self._limits_from_row(row)

    def _usage_for_user_unlocked(self, data: Dict[str, Any], owner_id: int) -> Dict[str, int]:
        user_id = int(owner_id)
        materials = [item for item in data["materials"] if int(item.get("owner_id", 0)) == user_id]
        return {
            "materials": len(materials),
            "live_apis": sum(1 for item in materials if item.get("source_type") == LIVE_API_SOURCE_TYPE),
            "relay_rooms": sum(1 for item in data["relay_rooms"] if int(item.get("owner_id", 0)) == user_id),
        }

    def _owner_is_admin_unlocked(self, data: Dict[str, Any], owner_id: int) -> bool:
        user = next((item for item in data["users"] if int(item.get("id", 0)) == int(owner_id)), None)
        return self._is_admin_user(user)

    def _enforce_material_word_limit_unlocked(self, data: Dict[str, Any], owner_id: int, content: str) -> None:
        if self._owner_is_admin_unlocked(data, owner_id):
            return
        limit = self._limits_for_user_unlocked(data, owner_id)["max_words_per_material"]
        words = count_text_words(content)
        if limit and words > limit:
            raise ValueError(f"Isi materi terlalu panjang. Maksimal {limit} kata per materi. Saat ini {words} kata.")

    def _enforce_material_total_limit_unlocked(self, data: Dict[str, Any], owner_id: int, additional: int = 1) -> None:
        if additional <= 0 or self._owner_is_admin_unlocked(data, owner_id):
            return
        limit = self._limits_for_user_unlocked(data, owner_id)["max_materials"]
        current = self._usage_for_user_unlocked(data, owner_id)["materials"]
        if limit and current + additional > limit:
            raise ValueError(f"Batas total materi akun ini adalah {limit}. Hapus materi lama atau minta admin menaikkan limit.")

    def _enforce_live_api_limit_unlocked(self, data: Dict[str, Any], owner_id: int, additional: int = 1) -> None:
        if additional <= 0 or self._owner_is_admin_unlocked(data, owner_id):
            return
        limit = self._limits_for_user_unlocked(data, owner_id)["max_live_apis"]
        current = self._usage_for_user_unlocked(data, owner_id)["live_apis"]
        if limit and current + additional > limit:
            raise ValueError(f"Batas API realtime akun ini adalah {limit} endpoint.")

    def _enforce_relay_room_limit_unlocked(self, data: Dict[str, Any], owner_id: int, additional: int = 1) -> None:
        if additional <= 0 or self._owner_is_admin_unlocked(data, owner_id):
            return
        limit = self._limits_for_user_unlocked(data, owner_id)["max_relay_rooms"]
        current = self._usage_for_user_unlocked(data, owner_id)["relay_rooms"]
        if limit and current + additional > limit:
            raise ValueError(
                f"Batas perangkat Relay Nyata akun ini adalah {limit} ruangan. "
                "Hubungi admin jika ingin menambah kuota."
            )

    def list_admin_manageable_users(self, admin_username: str = ADMIN_USERNAME) -> List[Dict[str, Any]]:
        admin_username = normalize_username(admin_username)
        with self._lock:
            data = self._load()
            rows = []
            for user in data["users"]:
                if self._is_admin_user(user) or user.get("username") == admin_username:
                    continue
                user_id = int(user.get("id", 0))
                dev_mac = ""
                dev_name = ""
                for dev in data.get("registered_devices", []):
                    if int(dev.get("owner_id", 0)) == user_id:
                        dev_mac = str(dev.get("device_id", "")).upper()
                        dev_name = dev.get("device_name", "")
                        break

                # Check active playback in playback_tracker
                active_session = None
                try:
                    from xiaozhi.services.playback_tracker import playback_tracker
                    active_session = playback_tracker.get_session_by_user(user_id)
                except Exception:
                    pass

                is_playing = active_session is not None
                current_track = active_session.title if active_session else ""
                if not dev_mac and active_session and active_session.device_mac:
                    dev_mac = str(active_session.device_mac).upper()
                    dev_name = f"ESP32 ({dev_mac[-5:]})"

                # MCP status for this user
                has_token = any(
                    int(t.get("user_id", 0)) == user_id
                    for t in data.get("xiaozhi_tokens", [])
                )
                mcp_state = mcp_connection_states.get(user_id, {})
                mcp_connected = bool(mcp_state.get("connected"))
                mcp_message = mcp_state.get("message", "")
                rows.append(
                    {
                        **self._public_user(user),
                        "created_at": user.get("created_at", ""),
                        "limits": self._limits_for_user_unlocked(data, user_id),
                        "usage": self._usage_for_user_unlocked(data, user_id),
                        "features": self.get_user_features(user_id),
                        "device_mac": dev_mac,
                        "device_name": dev_name,
                        "is_playing": is_playing,
                        "current_track": current_track,
                        "mcp_status": {
                            "has_token": has_token,
                            "connected": mcp_connected,
                            "message": mcp_message,
                            "updated_at": mcp_state.get("updated_at", ""),
                        },
                    }
                )
            # Prioritas Urutan Tampilan Admin:
            # 1. Paling atas: User yang sedang memutar YouTube Music
            # 2. Kedua: User yang sudah terhubung ke MCP
            # 3. Ketiga: User lainnya (diurutkan berdasarkan user baru / id desc)
            return sorted(rows, key=lambda u: (
                0 if u.get("is_playing") else 1,
                0 if u.get("mcp_status", {}).get("connected") else 1,
                -int(u.get("id", 0))
            ))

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

    def get_user_features(self, owner_id: int) -> Dict[str, Any]:
        """Get feature flags for user. Admin always gets all enabled."""
        with self._lock:
            data = self._load()
            is_admin = self._owner_is_admin_unlocked(data, owner_id)
        if is_admin:
            res = {k: True for k in USER_FEATURE_FLAGS}
            res.update({"is_trial": False, "trial_plays_max": 0, "trial_plays_used": 0, "trial_unlocked_at": None})
            return res
        row = next(
            (item for item in data.get("user_limits", []) if int(item.get("user_id", 0)) == int(owner_id)),
            None,
        )
        features = dict(USER_FEATURE_FLAGS)
        if row:
            for key in USER_FEATURE_FLAGS:
                if f"feature_{key}" in row:
                    features[key] = bool(row[f"feature_{key}"])
            features["is_trial"] = bool(row.get("is_trial", False))
            features["trial_plays_max"] = int(row.get("trial_plays_max", 0))
            features["trial_plays_used"] = int(row.get("trial_plays_used", 0))
            features["trial_unlocked_at"] = row.get("trial_unlocked_at")
        else:
            features["is_trial"] = False
            features["trial_plays_max"] = 0
            features["trial_plays_used"] = 0
            features["trial_unlocked_at"] = None
        return features

    def set_trial_settings(self, owner_id: int, plays_max: int) -> None:
        max_quota = max(1, min(25, int(plays_max)))
        with self._lock:
            data = self._load()
            row = next((item for item in data.get("user_limits", []) if int(item.get("user_id", 0)) == int(owner_id)), None)
            if row:
                row["feature_youtube_music"] = True
                row["is_trial"] = True
                row["trial_plays_max"] = max_quota
                row["trial_plays_used"] = 0
            self._commit(data, "Set user trial settings")

    def consume_trial_playback(self, owner_id: int) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
            row = next((item for item in data.get("user_limits", []) if int(item.get("user_id", 0)) == int(owner_id)), None)
            if not row:
                return {"allowed": True, "is_trial": False}
            is_trial = bool(row.get("is_trial", False))
            yt_enabled = bool(row.get("feature_youtube_music", True))
            if not is_trial:
                if not yt_enabled:
                    return {"allowed": False, "is_trial": False, "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."}
                return {"allowed": True, "is_trial": False}
            used = int(row.get("trial_plays_used", 0))
            max_plays = int(row.get("trial_plays_max", 0))
            if used >= max_plays or not yt_enabled:
                if yt_enabled:
                    row["feature_youtube_music"] = False
                    self._commit(data, "Auto-disable exhausted trial")
                return {"allowed": False, "is_trial": True, "used": used, "max": max_plays, "reason": "trial_expired", "message": "Silakan hubungi admin untuk mengaktifkan pemutaran audio YouTube."}
            new_used = used + 1
            should_disable = (new_used >= max_plays)
            row["trial_plays_used"] = new_used
            if should_disable:
                row["feature_youtube_music"] = False
            self._commit(data, "Consume trial playback")
            return {"allowed": True, "is_trial": True, "used": new_used, "max": max_plays, "exhausted": should_disable}

    def unlock_trial_user(self, owner_id: int, admin_id: Optional[int] = None) -> bool:
        with self._lock:
            data = self._load()
            row = next((item for item in data.get("user_limits", []) if int(item.get("user_id", 0)) == int(owner_id)), None)
            if row:
                row["is_trial"] = False
                row["feature_youtube_music"] = True
                row["trial_unlocked_at"] = utc_now()
                self._commit(data, "Unlock trial user")
        return True

    def set_user_feature(self, owner_id: int, feature: str, enabled: bool) -> None:
        if feature not in USER_FEATURE_FLAGS:
            raise ValueError(f"Feature tidak dikenal: {feature}")
        with self._lock:
            data = self._load()
            row = next(
                (item for item in data.get("user_limits", []) if int(item.get("user_id", 0)) == int(owner_id)),
                None,
            )
            if row:
                row[f"feature_{feature}"] = bool(enabled)
                row["updated_at"] = utc_now()
            else:
                data.setdefault("user_limits", []).append({
                    "user_id": int(owner_id),
                    **{k: v for k, v in USER_LIMIT_DEFAULTS.items()},
                    f"feature_{feature}": bool(enabled),
                    "created_at": utc_now(),
                    "updated_at": utc_now(),
                })
            self._commit(data, f"Set feature {feature}={enabled} for user {owner_id}")

    def user_quota(self, owner_id: int) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
            limits = self._limits_for_user_unlocked(data, owner_id)
            usage = self._usage_for_user_unlocked(data, owner_id)
            is_admin = self._owner_is_admin_unlocked(data, owner_id)
        if is_admin:
            admin_limits = {key: 0 for key in USER_LIMIT_DEFAULTS}
            return {
                "is_admin": True,
                "limits": admin_limits,
                "usage": usage,
                "materials": self._quota_item(usage["materials"], 0),
                "words_per_material": self._quota_item(0, 0),
                "live_apis": self._quota_item(usage["live_apis"], 0),
                "relay_rooms": self._quota_item(usage["relay_rooms"], 0),
                "alerts": [],
            }
        quota = {
            "is_admin": False,
            "limits": limits,
            "usage": usage,
            "materials": self._quota_item(usage["materials"], limits["max_materials"]),
            "words_per_material": self._quota_item(0, limits["max_words_per_material"]),
            "live_apis": self._quota_item(usage["live_apis"], limits["max_live_apis"]),
            "relay_rooms": self._quota_item(usage["relay_rooms"], limits["max_relay_rooms"]),
            "alerts": [],
        }
        if quota["materials"]["reached"]:
            quota["alerts"].append("Batas total materi sudah tercapai.")
        if quota["live_apis"]["reached"]:
            quota["alerts"].append("Batas API realtime sudah tercapai.")
        if quota["relay_rooms"]["reached"]:
            quota["alerts"].append("Batas perangkat Relay Nyata sudah tercapai.")
        quota["features"] = self.get_user_features(owner_id)
        return quota

    def set_user_limits(
        self,
        target_user_id: int,
        *,
        max_materials: Any,
        max_words_per_material: Any,
        max_live_apis: Any,
        max_relay_rooms: Any,
    ) -> Dict[str, int]:
        limits = {
            "max_materials": parse_limit_value(max_materials, field="Batas total materi"),
            "max_words_per_material": parse_limit_value(max_words_per_material, field="Batas kata per materi"),
            "max_live_apis": parse_limit_value(max_live_apis, field="Batas API realtime"),
            "max_relay_rooms": parse_limit_value(max_relay_rooms, field="Batas perangkat relay"),
        }
        with self._lock:
            data = self._load()
            target = next((user for user in data["users"] if int(user.get("id", 0)) == int(target_user_id)), None)
            if not target:
                raise ValueError("User tidak ditemukan.")
            if self._is_admin_user(target):
                raise ValueError("Batas akun admin tidak bisa diubah dari halaman ini.")
            row = next(
                (item for item in data["user_limits"] if int(item.get("user_id", 0)) == int(target_user_id)),
                None,
            )
            if row:
                row.update(limits)
                row["updated_at"] = utc_now()
            else:
                data["user_limits"].append(
                    {
                        "user_id": int(target_user_id),
                        **limits,
                        "created_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
            self._commit(data, "Update user limits")
        return limits

    def get_feature_settings(self, owner_id: int) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["feature_settings"] if int(item.get("user_id", 0)) == int(owner_id)),
                None,
            )
            if not existing:
                return {"virtual_smarthome_enabled": True}
            return {"virtual_smarthome_enabled": bool(existing.get("virtual_smarthome_enabled", True))}

    def set_virtual_smarthome_enabled(self, owner_id: int, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["feature_settings"] if int(item.get("user_id", 0)) == int(owner_id)),
                None,
            )
            if existing:
                existing["virtual_smarthome_enabled"] = bool(enabled)
                existing["updated_at"] = utc_now()
            else:
                data["feature_settings"].append(
                    {
                        "user_id": int(owner_id),
                        "virtual_smarthome_enabled": bool(enabled),
                        "created_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
            self._commit(data, "Update feature settings")
        return self.get_feature_settings(owner_id)
