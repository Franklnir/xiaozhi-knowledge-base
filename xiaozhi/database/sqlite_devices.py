"""Device and board-binding persistence for SQLiteStore."""

import sqlite3
from typing import Any, Dict, List, Optional

from xiaozhi.core.utils import normalize_mac_address, utc_now
from xiaozhi.database.device_constants import PROTECTED_DEVICE_MACS


class SQLiteDeviceMixin:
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
