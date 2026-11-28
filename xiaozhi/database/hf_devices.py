"""Device and board-binding persistence for HFJsonStore."""

import logging
import secrets
from typing import Any, Dict, List, Optional

from xiaozhi.core.utils import clean_text, normalize_mac_address, utc_now
from xiaozhi.database.device_constants import PROTECTED_DEVICE_MACS

logger = logging.getLogger("xiaozhi.store")


class HFDeviceMixin:
    def is_device_protected(self, device_id: str) -> bool:
        if not device_id:
            return False
        norm = normalize_mac_address(device_id)
        if norm in PROTECTED_DEVICE_MACS:
            return True
        with self._lock:
            data = self._load()
            for d in data.get("registered_devices", []):
                stored_mac = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                if stored_mac and stored_mac.lower() == norm.lower():
                    return bool(d.get("is_protected"))
        return False

    def register_device(self, owner_id: int, device_id: str = "", mac_address: str = "", name: str = "", device_name: str = "", device_type: str = "", notes: str = "") -> Dict[str, Any]:
        raw_mac = device_id or mac_address
        normalized_id = normalize_mac_address(raw_mac)
        if not normalized_id:
            raise ValueError("Device ID / MAC address diperlukan.")
        dev_name = clean_text(name or device_name or f"ESP32 ({normalized_id[-5:]})", max_len=80, min_len=1, field="Nama device")
        dev_type = str(device_type or "esp32").strip()
        is_protected = (normalized_id in PROTECTED_DEVICE_MACS)
        now = utc_now()
        hist_notes = (notes or "").strip() or "Tautan aktif (Device Registered)"

        with self._lock:
            data = self._load()
            data.setdefault("registered_devices", [])
            data.setdefault("board_binding_history", [])

            # Lookup username
            username = f"user_{owner_id}"
            for u in data.get("users", []):
                if int(u.get("id", 0)) == int(owner_id):
                    username = u.get("username", username)
                    break

            existing = None
            for d in data["registered_devices"]:
                stored_mac = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                if stored_mac and stored_mac.lower() == normalized_id.lower():
                    existing = d
                    break

            if existing:
                prev_owner = existing.get("owner_id")
                if prev_owner and int(prev_owner) != int(owner_id) and existing.get("status") != "DETACHED":
                    logger.warning(
                        f"[DEVICE HIJACK PREVENTED] Board {normalized_id} sudah dimiliki user {prev_owner}. "
                        f"Menolak pendaftaran oleh user {owner_id}."
                    )
                    return {
                        "id": existing.get("id"),
                        "owner_id": prev_owner,
                        "device_id": normalized_id,
                        "success": False,
                        "detail": f"Perangkat {normalized_id} sudah terdaftar pada user {prev_owner}. Lepaskan terlebih dahulu dari akun lama.",
                    }

                existing["owner_id"] = int(owner_id)
                existing["mac_address"] = normalized_id
                existing["device_id"] = normalized_id
                existing["device_name"] = dev_name
                existing["device_type"] = dev_type
                existing["is_protected"] = bool(existing.get("is_protected") or is_protected)
                existing["status"] = "ACTIVE"
                existing["last_active_at"] = now
                existing["last_seen_at"] = now
                dev_res = existing
            else:
                dev_res = {
                    "id": secrets.token_hex(8),
                    "owner_id": int(owner_id),
                    "mac_address": normalized_id,
                    "device_id": normalized_id,
                    "device_name": dev_name,
                    "device_type": dev_type,
                    "is_protected": is_protected,
                    "status": "ACTIVE",
                    "is_audio_player": True,
                    "created_at": now,
                    "last_active_at": now,
                    "last_seen_at": now,
                }
                data["registered_devices"].append(dev_res)

            # Record history
            hist_found = False
            for h in data["board_binding_history"]:
                if (normalize_mac_address(h.get("device_mac", "")).lower() == normalized_id.lower()
                        and int(h.get("user_id", 0)) == int(owner_id)
                        and h.get("status") == "ACTIVE"):
                    h["last_active_at"] = now
                    h["device_name"] = dev_name
                    h["device_type"] = dev_type
                    h["username"] = username
                    if (notes or "").strip():
                        h["notes"] = (notes or "").strip()
                    hist_found = True
                    break

            if not hist_found:
                data["board_binding_history"].append({
                    "id": len(data["board_binding_history"]) + 1,
                    "device_mac": normalized_id,
                    "user_id": int(owner_id),
                    "username": username,
                    "device_name": dev_name,
                    "device_type": dev_type,
                    "linked_at": now,
                    "last_active_at": now,
                    "unlinked_at": None,
                    "status": "ACTIVE",
                    "notes": hist_notes,
                    "created_at": now,
                })

            self._commit(data, "Register/rebind device and update history")
            return dev_res

    def detach_device(self, device_id: str, owner_id: Optional[int] = None, reason: str = "Tautan dipisahkan") -> bool:
        norm = normalize_mac_address(device_id)
        if not norm:
            return False
        now = utc_now()
        with self._lock:
            data = self._load()
            data.setdefault("registered_devices", [])
            data.setdefault("board_binding_history", [])
            found = False
            for d in data["registered_devices"]:
                sm = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                if sm and sm.lower() == norm.lower():
                    if owner_id is not None and d.get("owner_id") and int(d.get("owner_id")) != int(owner_id):
                        return False
                    d["owner_id"] = None
                    d["status"] = "DETACHED"
                    d["last_active_at"] = now
                    found = True
                    break
            if found:
                for h in data["board_binding_history"]:
                    if normalize_mac_address(h.get("device_mac", "")).lower() == norm.lower() and h.get("status") == "ACTIVE":
                        h["status"] = "DETACHED"
                        h["unlinked_at"] = now
                        h["notes"] = reason
                self._commit(data, "Detach device")
            return found

    def detach_user_devices(self, user_id: int, reason: str = "MCP diputuskan") -> List[str]:
        now = utc_now()
        detached = []
        with self._lock:
            data = self._load()
            data.setdefault("registered_devices", [])
            data.setdefault("board_binding_history", [])
            for d in data["registered_devices"]:
                if d.get("owner_id") and int(d.get("owner_id")) == int(user_id):
                    mac = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                    d["owner_id"] = None
                    d["status"] = "DETACHED"
                    d["last_active_at"] = now
                    detached.append(mac)
                    for h in data["board_binding_history"]:
                        if (normalize_mac_address(h.get("device_mac", "")).lower() == mac.lower()
                                and int(h.get("user_id", 0)) == int(user_id)
                                and h.get("status") == "ACTIVE"):
                            h["status"] = "DETACHED"
                            h["unlinked_at"] = now
                            h["notes"] = reason
            if detached:
                self._commit(data, "Detach user devices")
        return detached

    def record_device_activity(self, device_id: str, owner_id: Optional[int] = None) -> None:
        norm = normalize_mac_address(device_id)
        if not norm:
            return
        now = utc_now()
        with self._lock:
            data = self._load()
            for d in data.get("registered_devices", []):
                sm = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                if sm and sm.lower() == norm.lower():
                    d["last_active_at"] = now
                    d["last_seen_at"] = now
            for h in data.get("board_binding_history", []):
                if normalize_mac_address(h.get("device_mac", "")).lower() == norm.lower() and h.get("status") == "ACTIVE":
                    if not owner_id or int(h.get("user_id", 0)) == int(owner_id):
                        h["last_active_at"] = now
            self._commit(data, "Record device activity")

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

        with self._lock:
            data = self._load()
            rows = []
            norm_filter = normalize_mac_address(device_mac).lower() if device_mac else ""
            clean_filter = device_mac.replace(":", "").replace("-", "").strip().lower() if device_mac else ""

            for h in data.get("board_binding_history", []):
                if user_id is not None and int(h.get("user_id", 0)) != int(user_id):
                    continue
                if target_slot is not None and int(h.get("slot_number", 1)) != int(target_slot):
                    continue
                if device_mac:
                    hmac = str(h.get("device_mac", "")).strip().lower()
                    hclean = hmac.replace(":", "").replace("-", "")
                    if hmac != norm_filter and hclean != clean_filter and hmac != device_mac.strip().lower():
                        continue
                rows.append(dict(h))
            rows.sort(key=lambda x: (str(x.get("linked_at", "")), int(x.get("id", 0))), reverse=True)
            res = rows[:limit]
            for r in res:
                r["linked_at_str"] = str(r.get("linked_at", ""))
                r["last_active_str"] = str(r.get("last_active_at", ""))
                r["unlinked_at_str"] = str(r.get("unlinked_at", "")) if r.get("unlinked_at") else None
                r["status_label"] = "Sedang Tertaut" if r.get("status") == "ACTIVE" else "Terputus / Riwayat Lampau"

                # Enrich current connection info & new account transfer detection
                mac = r.get("device_mac", "")
                current_owner = self.find_current_board_owner(mac)
                row_user_id = int(r.get("user_id") or 0)

                if current_owner:
                    cur_uid = int(current_owner.get("user_id") or 0)
                    cur_uname = current_owner.get("username") or ""
                    cur_slot = int(current_owner.get("slot_number", 1) or 1)
                    cur_status = current_owner.get("status", "ACTIVE")
                    is_historic = current_owner.get("is_latest_historic", False)

                    r["current_owner_id"] = cur_uid
                    r["current_owner_username"] = cur_uname
                    r["current_slot_number"] = cur_slot
                    r["current_status"] = cur_status

                    if cur_uid == row_user_id:
                        if cur_status == "ACTIVE" and not is_historic:
                            r["is_transferred"] = False
                            r["is_current_owner"] = True
                            r["current_connection_text"] = f"Aktif di Akun Anda (Slot {cur_slot})"
                        else:
                            r["is_transferred"] = False
                            r["is_current_owner"] = False
                            r["current_connection_text"] = "Terputus (Belum terhubung ke siapapun)"
                    else:
                        r["is_transferred"] = True
                        r["is_current_owner"] = False
                        if cur_status == "ACTIVE" and not is_historic:
                            r["current_connection_text"] = f"Tersambung ke akun baru: @{cur_uname} (Slot {cur_slot})"
                        else:
                            r["current_connection_text"] = f"Pernah dialihkan ke @{cur_uname} (Saat ini terputus)"
                else:
                    r["current_owner_id"] = None
                    r["current_owner_username"] = None
                    r["current_slot_number"] = None
                    r["current_status"] = "UNASSIGNED"
                    r["is_transferred"] = False
                    r["is_current_owner"] = False
                    r["current_connection_text"] = "Belum terhubung ke akun manapun (Bebas)"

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
        with self._lock:
            data = self._load()
            user_map = {int(u.get("id", 0)): u.get("username", "") for u in data.get("users", [])}

            # 1. Cek xiaozhi_tokens
            for t in reversed(data.get("xiaozhi_tokens", [])):
                t_mac = str(t.get("board_mac", "")).strip().lower()
                t_clean = t_mac.replace(":", "").replace("-", "")
                if (t_mac == norm.lower() or t_clean == clean) and t.get("is_active", True):
                    uid = int(t.get("user_id", 0))
                    return {
                        "user_id": uid,
                        "slot_number": int(t.get("slot_number", 1)),
                        "device_label": t.get("device_label", "XiaoZhi"),
                        "username": user_map.get(uid, ""),
                        "status": "ACTIVE",
                    }

            # 2. Cek registered_devices
            for rd in reversed(data.get("registered_devices", [])):
                rd_mac = str(rd.get("device_id", "")).strip().lower()
                rd_clean = rd_mac.replace(":", "").replace("-", "")
                if (rd_mac == norm.lower() or rd_clean == clean) and rd.get("status") == "ACTIVE" and rd.get("owner_id"):
                    uid = int(rd.get("owner_id", 0))
                    return {
                        "user_id": uid,
                        "slot_number": 1,
                        "device_label": rd.get("device_name", "ESP32 Board"),
                        "username": user_map.get(uid, ""),
                        "status": "ACTIVE",
                    }

            # 3. Cek board_binding_history aktif
            for bbh in reversed(data.get("board_binding_history", [])):
                b_mac = str(bbh.get("device_mac", "")).strip().lower()
                b_clean = b_mac.replace(":", "").replace("-", "")
                if (b_mac == norm.lower() or b_clean == clean) and bbh.get("status") == "ACTIVE":
                    uid = int(bbh.get("user_id", 0))
                    return {
                        "user_id": uid,
                        "slot_number": int(bbh.get("slot_number", 1)),
                        "device_label": bbh.get("device_name", "ESP32 Board"),
                        "username": bbh.get("username") or user_map.get(uid, ""),
                        "status": "ACTIVE",
                    }

            # 4. Deteksi riwayat paling baru jika terputus
            for bbh in reversed(data.get("board_binding_history", [])):
                b_mac = str(bbh.get("device_mac", "")).strip().lower()
                b_clean = b_mac.replace(":", "").replace("-", "")
                if b_mac == norm.lower() or b_clean == clean:
                    uid = int(bbh.get("user_id", 0))
                    return {
                        "user_id": uid,
                        "slot_number": int(bbh.get("slot_number", 1)),
                        "device_label": bbh.get("device_name", "ESP32 Board"),
                        "username": bbh.get("username") or user_map.get(uid, ""),
                        "status": bbh.get("status", "DETACHED"),
                        "is_latest_historic": True,
                    }

        return None

    def get_user_board_history(self, user_id: int) -> List[Dict[str, Any]]:
        return self.get_board_binding_history(user_id=int(user_id))

    def list_all_devices(self) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            user_map = {int(u.get("id", 0)): u.get("username", "") for u in data.get("users", [])}
            res = []
            for d in data.get("registered_devices", []):
                item = dict(d)
                if item.get("owner_id"):
                    item["owner_username"] = user_map.get(int(item["owner_id"]), "")
                res.append(item)
            res.sort(key=lambda x: (not x.get("is_protected", False), str(x.get("created_at", ""))), reverse=False)
            return res

    def list_devices(self, owner_id: int) -> list:
        with self._lock:
            data = self._load()
            return [d for d in data.get("registered_devices", []) if d.get("owner_id") is not None and int(d.get("owner_id")) == int(owner_id)]

    def get_user_mac_address(self, user_id: int) -> Optional[str]:
        with self._lock:
            data = self._load()
            for dev in data.get("registered_devices", []):
                if dev.get("owner_id") is not None and int(dev.get("owner_id")) == int(user_id):
                    return str(dev.get("device_id", "")).upper()
            return None

    def list_registered_devices(self, owner_id: int) -> list:
        return self.list_devices(owner_id)

    def find_device_by_mac(self, mac_address: str) -> Optional[Dict[str, Any]]:
        normalized_id = normalize_mac_address(mac_address)
        if not normalized_id:
            return None
        with self._lock:
            data = self._load()
            for d in data.get("registered_devices", []):
                stored_mac = normalize_mac_address(d.get("mac_address", "") or d.get("device_id", ""))
                if stored_mac and stored_mac.lower() == normalized_id.lower():
                    d["last_seen_at"] = utc_now()
                    self._commit(data, "Device heartbeat")
                    return d
            return None

    def find_device_by_id(self, device_id: str) -> Optional[Dict[str, Any]]:
        device_id = str(device_id or "").strip()
        if not device_id:
            return None
        with self._lock:
            data = self._load()
            for d in data.get("registered_devices", []):
                if d.get("id") == device_id or d.get("mac_address", "").lower() == device_id.lower():
                    return d
            return None

    def is_device_owned_by(self, device_id: str, owner_id: int) -> bool:
        dev = self.find_device_by_id(device_id)
        if not dev:
            return False
        return bool(dev.get("owner_id") is not None and int(dev.get("owner_id")) == int(owner_id))

    def delete_device(self, owner_id: int, device_id: str) -> bool:
        norm = normalize_mac_address(device_id)
        if norm in PROTECTED_DEVICE_MACS or self.is_device_protected(norm):
            return self.detach_device(norm, owner_id=owner_id, reason="Perangkat terlindungi (protected) - dipisahkan bukan dihapus")
        with self._lock:
            data = self._load()
            data.setdefault("registered_devices", [])
            data.setdefault("board_binding_history", [])
            now = utc_now()
            for h in data["board_binding_history"]:
                if normalize_mac_address(h.get("device_mac", "")).lower() == norm.lower() and h.get("status") == "ACTIVE":
                    h["status"] = "DETACHED"
                    h["unlinked_at"] = now
                    h["notes"] = "Device dihapus dari sistem"
            before = len(data.get("registered_devices", []))
            data["registered_devices"] = [
                d for d in data.get("registered_devices", [])
                if not ((d.get("id") == device_id or normalize_mac_address(d.get("device_id", "") or d.get("mac_address", "")).lower() == norm.lower())
                        and int(d.get("owner_id", 0)) == int(owner_id))
            ]
            changed = len(data.get("registered_devices", [])) != before
            if changed:
                self._commit(data, "Delete registered device")
            return changed
