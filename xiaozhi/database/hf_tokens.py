"""Token slots and board binding for HFJsonStore."""
import logging
from typing import Any, Dict, List, Optional


# Optional HuggingFace Hub imports
try:
    from huggingface_hub import HfApi, hf_hub_download
except ImportError:
    HfApi = None
    hf_hub_download = None

from xiaozhi.core.security import (
    decrypt_secret,
    encrypt_secret,
    normalize_token_hash,
    xiaozhi_token_hash,
)
from xiaozhi.core.utils import (
    clean_multiline,
    utc_now,
    normalize_mac_address,
)


logger = logging.getLogger("xiaozhi.store")


class HFTokenMixin:
    def set_xiaozhi_token(self, owner_id: int, token: str, slot: int = 1, device_label: str = "") -> None:
        slot_num = int(slot or 1)
        if slot_num < 1 or slot_num > 3:
            raise ValueError("Slot token XiaoZhi hanya diizinkan untuk Slot 1, 2, atau 3.")
        token = clean_multiline(token, max_len=2000, min_len=10, field="Endpoint Xiaozhi")
        if not token.startswith("wss://"):
            raise ValueError("Endpoint Xiaozhi harus diawali wss://")
        encrypted = encrypt_secret(token)
        token_hash = xiaozhi_token_hash(token)
        label_clean = (device_label or "").strip()[:60] or f"XiaoZhi {slot_num}"
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == slot_num),
                None,
            )
            u_row = next((u for u in data.get("users", []) if int(u.get("id", 0)) == int(owner_id)), None)
            username = u_row["username"] if u_row else f"user_{owner_id}"
            default_label = f"{username} - Slot 1" if slot_num == 1 else f"XiaoZhi {slot_num}"
            label_clean = (device_label or "").strip()[:60] or (existing.get("device_label") if existing else "") or default_label

            if existing:
                if existing.get("token_hash") != token_hash:
                    # Token berubah -> lepas board_mac
                    existing["board_mac"] = ""
                existing["token_ciphertext"] = encrypted
                existing["token_hash"] = token_hash
                existing["device_label"] = label_clean
                existing["updated_at"] = utc_now()
            else:
                data["xiaozhi_tokens"].append(
                    {
                        "user_id": int(owner_id),
                        "slot_number": slot_num,
                        "device_label": label_clean,
                        "board_mac": "",
                        "token_ciphertext": encrypted,
                        "token_hash": token_hash,
                        "created_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
            self._commit(data, "Save Xiaozhi token")

    def bind_board_to_slot(self, owner_id: int, slot: int = 1, device_mac: str = "", request_id: str = "") -> Dict[str, Any]:
        """Kunci board hardware MAC ke slot tertentu secara read-only (anti-spoofing)."""
        norm_mac = normalize_mac_address(device_mac)
        if not norm_mac:
            return {"success": False, "detail": "Format MAC address tidak valid."}
        slot_num = int(slot or 1)
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == slot_num),
                None,
            )
            if not existing:
                return {"success": False, "detail": f"Slot {slot_num} belum tersimpan endpoint MCP."}

            current_mac = (existing.get("board_mac") or "").strip().upper()
            label = existing.get("device_label") or f"Slot {slot_num}"
            if current_mac and current_mac != norm_mac:
                return {
                    "success": False,
                    "detail": f"Slot {slot_num} ({label}) telah terkunci ke board MAC {current_mac}. Lepaskan board terlebih dahulu.",
                    "current_mac": current_mac,
                    "is_locked": True,
                }

            # Anti-hijacking: Cek apakah MAC ini sedang aktif tertaut di slot user lain
            for other in data.get("xiaozhi_tokens", []):
                if int(other.get("user_id", 0)) != int(owner_id):
                    other_mac = normalize_mac_address(other.get("board_mac", ""))
                    if other_mac and other_mac.lower() == norm_mac.lower() and other.get("is_active", True):
                        logger.warning(
                            f"[SLOT BIND BLOCKED] Board {norm_mac} sedang aktif terkunci di slot {other.get('slot_number')} user {other.get('user_id')}. "
                            f"Permintaan penautan oleh user {owner_id} ditolak."
                        )
                        return {
                            "success": False,
                            "detail": f"Board {norm_mac} sedang aktif tertaut pada akun user lain (ID: {other.get('user_id')}). Lepaskan terlebih dahulu dari akun tersebut.",
                        }

            existing["board_mac"] = norm_mac
            existing["updated_at"] = utc_now()

            for dev in data.get("registered_devices", []):
                d_mac = normalize_mac_address(dev.get("device_id", "") or dev.get("mac_address", ""))
                if d_mac and d_mac.lower() == norm_mac.lower() and int(dev.get("owner_id", 0)) == int(owner_id):
                    dev["status"] = "ACTIVE"
                    dev["last_active_at"] = utc_now()

            self._commit(data, f"Bind board {norm_mac} to slot {slot_num}")
        return {"success": True, "slot": slot_num, "board_mac": norm_mac, "label": label, "is_locked": True}

    def detach_board_from_slot(self, owner_id: int, slot: int = 1, request_id: str = "") -> bool:
        slot_num = int(slot or 1)
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == slot_num),
                None,
            )
            if not existing or not existing.get("board_mac"):
                return False
            old_mac = normalize_mac_address(existing.get("board_mac", ""))
            existing["board_mac"] = ""
            existing["updated_at"] = utc_now()
            if old_mac:
                for dev in data.get("registered_devices", []):
                    d_mac = normalize_mac_address(dev.get("device_id", "") or dev.get("mac_address", ""))
                    if d_mac and d_mac.lower() == old_mac.lower() and int(dev.get("owner_id", 0)) == int(owner_id):
                        dev["owner_id"] = None
                        dev["status"] = "DETACHED"
                        dev["last_active_at"] = utc_now()
            self._commit(data, f"Detach board from slot {slot_num}")
        return True

    def update_slot_label(self, owner_id: int, slot: int = 1, device_label: str = "", request_id: str = "") -> bool:
        slot_num = int(slot or 1)
        label_clean = (device_label or "").strip()[:60] or f"Slot {slot_num}"
        with self._lock:
            data = self._load()
            existing = next(
                (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == slot_num),
                None,
            )
            if not existing:
                return False
            existing["device_label"] = label_clean
            existing["updated_at"] = utc_now()
            self._commit(data, f"Update slot {slot_num} label")
        return True

    def get_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None) -> Optional[str]:
        with self._lock:
            data = self._load()
            if slot is not None:
                existing = next(
                    (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == int(slot)),
                    None,
                )
            else:
                user_tokens = [item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id)]
                user_tokens.sort(key=lambda x: int(x.get("slot_number", 1)))
                existing = user_tokens[0] if user_tokens else None
            if not existing:
                return None
            return decrypt_secret(existing.get("token_ciphertext", ""))

    def get_xiaozhi_token_info(self, owner_id: int, slot: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            if slot is not None:
                existing = next(
                    (item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == int(slot)),
                    None,
                )
            else:
                user_tokens = [item for item in data["xiaozhi_tokens"] if int(item.get("user_id", 0)) == int(owner_id)]
                user_tokens.sort(key=lambda x: int(x.get("slot_number", 1)))
                existing = user_tokens[0] if user_tokens else None
            if not existing:
                return None
            token = decrypt_secret(existing.get("token_ciphertext", ""))
            if not token:
                return None
            token_hash = normalize_token_hash(existing.get("token_hash", "")) or xiaozhi_token_hash(token)
            slot_num = int(existing.get("slot_number", 1) or 1)
            board_mac = (existing.get("board_mac") or "").strip().upper()
            return {
                "user_id": int(owner_id),
                "slot_number": slot_num,
                "device_label": existing.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
                "board_mac": board_mac,
                "is_locked": bool(board_mac),
                "token": token,
                "token_hash": token_hash,
                "preview": f"{token[:4]}...{token[-4:]}" if len(token) > 8 else token,
                "created_at": existing.get("created_at", ""),
                "updated_at": existing.get("updated_at", ""),
            }

    def list_user_xiaozhi_tokens(self, owner_id: int) -> List[Dict[str, Any]]:
        """List all active token slots (up to 3) for a specific user."""
        with self._lock:
            data = self._load()
            tokens = []
            for item in data.get("xiaozhi_tokens", []):
                if int(item.get("user_id", 0)) == int(owner_id):
                    token = decrypt_secret(item.get("token_ciphertext", ""))
                    slot_num = int(item.get("slot_number", 1) or 1)
                    token_hash = normalize_token_hash(item.get("token_hash", "")) or xiaozhi_token_hash(token)
                    board_mac = (item.get("board_mac") or "").strip().upper()
                    tokens.append({
                        "slot_number": slot_num,
                        "device_label": item.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
                        "board_mac": board_mac,
                        "is_locked": bool(board_mac),
                        "preview": f"{token[:4]}...{token[-4:]}" if token and len(token) > 8 else token,
                        "token_hash": token_hash,
                        "created_at": item.get("created_at", ""),
                        "updated_at": item.get("updated_at", ""),
                    })
            tokens.sort(key=lambda x: x["slot_number"])
            return tokens

    def delete_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None, request_id: str = "") -> bool:
        with self._lock:
            data = self._load()
            before = len(data["xiaozhi_tokens"])
            detached_macs = []
            if slot is not None:
                for item in data["xiaozhi_tokens"]:
                    if int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == int(slot):
                        if item.get("board_mac"):
                            detached_macs.append(normalize_mac_address(item["board_mac"]))
                data["xiaozhi_tokens"] = [
                    item for item in data["xiaozhi_tokens"]
                    if not (int(item.get("user_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == int(slot))
                ]
            else:
                for item in data["xiaozhi_tokens"]:
                    if int(item.get("user_id", 0)) == int(owner_id) and item.get("board_mac"):
                        detached_macs.append(normalize_mac_address(item["board_mac"]))
                data["xiaozhi_tokens"] = [
                    item for item in data["xiaozhi_tokens"]
                    if int(item.get("user_id", 0)) != int(owner_id)
                ]
            for b_mac in detached_macs:
                if b_mac:
                    for dev in data.get("registered_devices", []):
                        d_mac = normalize_mac_address(dev.get("device_id", "") or dev.get("mac_address", ""))
                        if d_mac and d_mac.lower() == b_mac.lower() and int(dev.get("owner_id", 0)) == int(owner_id):
                            dev["owner_id"] = None
                            dev["status"] = "DETACHED"
                            dev["last_active_at"] = utc_now()
            changed = len(data["xiaozhi_tokens"]) != before
            if changed:
                self._commit(data, "Delete Xiaozhi token")
        remaining = any(int(item.get("user_id", 0)) == int(owner_id) for item in data.get("xiaozhi_tokens", []))
        if not remaining:
            try:
                self.detach_user_devices(int(owner_id), reason="Semua slot MCP Xiaozhi diputus / dihapus")
            except Exception as exc:
                logger.warning("Gagal detach devices memory user %s: %s", owner_id, exc)
        return changed

    def find_user_by_mcp_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Find user by MCP token hash. Returns user info if found."""
        token = str(token or "").strip()
        if not token or len(token) < 10:
            return None
        token_hash = xiaozhi_token_hash(token)
        with self._lock:
            data = self._load()
            for item in data.get("xiaozhi_tokens", []):
                stored_hash = normalize_token_hash(item.get("token_hash", ""))
                if stored_hash and stored_hash == token_hash:
                    user_id = int(item.get("user_id", 0))
                    user = next(
                        (u for u in data["users"] if int(u.get("id", 0)) == user_id),
                        None,
                    )
                    if user:
                        return {
                            "user_id": user_id,
                            "slot_number": int(item.get("slot_number", 1) or 1),
                            "device_label": item.get("device_label", "XiaoZhi 1"),
                            "username": user.get("username", ""),
                            "role": user.get("role", "user"),
                            "created_at": item.get("created_at", ""),
                            "updated_at": item.get("updated_at", ""),
                        }
        return None

    def delete_xiaozhi_token_by_hash(self, token: str) -> bool:
        """Delete MCP token by matching hash."""
        token = str(token or "").strip()
        if not token:
            return False
        token_hash = xiaozhi_token_hash(token)
        with self._lock:
            data = self._load()
            before = len(data.get("xiaozhi_tokens", []))
            data["xiaozhi_tokens"] = [
                item for item in data.get("xiaozhi_tokens", [])
                if normalize_token_hash(item.get("token_hash", "")) != token_hash
            ]
            changed = len(data["xiaozhi_tokens"]) != before
            if changed:
                self._commit(data, "Delete MCP token by lookup")
            return changed

    def list_xiaozhi_tokens(self) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            tokens = []
            for item in data.get("xiaozhi_tokens", []):
                token = decrypt_secret(item.get("token_ciphertext", ""))
                if token:
                    token_hash = normalize_token_hash(item.get("token_hash", "")) or xiaozhi_token_hash(token)
                    slot_num = int(item.get("slot_number", 1) or 1)
                    tokens.append({
                        "user_id": int(item.get("user_id", 0)),
                        "slot_number": slot_num,
                        "device_label": item.get("device_label", f"XiaoZhi {slot_num}") or f"XiaoZhi {slot_num}",
                        "board_mac": item.get("board_mac") or "",
                        "token": token,
                        "token_hash": token_hash,
                        "is_active": item.get("is_active", True),
                    })
            return tokens
