"""Device and board-binding persistence for PostgresStore."""

from typing import Any, Dict, List, Optional

from xiaozhi.core.utils import normalize_mac_address, utc_now
from xiaozhi.database.device_constants import PROTECTED_DEVICE_MACS
from xiaozhi.database.postgres_relay import _format_ts


class PostgresDeviceMixin:
    def get_user_mac_address(self, user_id: int) -> Optional[str]:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                # 1. Registered devices (non-detached)
                cur.execute(
                    "SELECT device_id FROM registered_devices WHERE owner_id = %s AND (status IS NULL OR status != 'DETACHED') ORDER BY id DESC LIMIT 1",
                    (int(user_id),),
                )
                row = cur.fetchone()
                if row and row.get("device_id"):
                    return str(row["device_id"]).upper()

                # 2. Token slot MAC from xiaozhi_tokens
                cur.execute(
                    "SELECT board_mac FROM xiaozhi_tokens WHERE user_id = %s AND board_mac != '' AND board_mac IS NOT NULL AND COALESCE(is_active, TRUE) = TRUE ORDER BY slot_number ASC LIMIT 1",
                    (int(user_id),),
                )
                row_t = cur.fetchone()
                if row_t and row_t.get("board_mac"):
                    return str(row_t["board_mac"]).upper()
                return None

    def list_registered_devices(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM registered_devices WHERE owner_id = %s ORDER BY created_at DESC",
                    (int(owner_id),),
                )
                return cur.fetchall()

    def list_devices(self, owner_id: int) -> List[Dict[str, Any]]:
        return self.list_registered_devices(owner_id)

    def is_device_protected(self, device_id: str) -> bool:
        if not device_id:
            return False
        norm = normalize_mac_address(device_id)
        if norm in PROTECTED_DEVICE_MACS:
            return True
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT is_protected FROM registered_devices WHERE LOWER(device_id) = %s LIMIT 1",
                    (norm.lower(),)
                )
                row = cur.fetchone()
                return bool(row and row.get("is_protected"))

    @staticmethod
    def _claim_registered_board(cur, owner_id, mac, name, device_type, protected, now, *, refresh_name=True):
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("board:" + mac,))
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM xiaozhi_tokens
                WHERE user_id != %s AND is_active
                  AND LOWER(TRANSLATE(board_mac, ':-', '')) = LOWER(TRANSLATE(%s, ':-', ''))
            ) OR EXISTS (
                SELECT 1 FROM registered_devices
                WHERE owner_id != %s AND status IS DISTINCT FROM 'DETACHED'
                  AND LOWER(TRANSLATE(device_id, ':-', '')) = LOWER(TRANSLATE(%s, ':-', ''))
            ) AS owned_by_other
            """,
            (owner_id, mac, owner_id, mac),
        )
        if cur.fetchone()["owned_by_other"]:
            return None
        cur.execute(
            """
            INSERT INTO registered_devices (owner_id, device_id, device_name, device_type, is_protected, status, created_at, last_active_at)
            VALUES (%s, %s, %s, %s, %s, 'ACTIVE', %s, %s)
            ON CONFLICT(device_id) DO UPDATE SET
                owner_id = EXCLUDED.owner_id,
                device_name = CASE WHEN %s THEN EXCLUDED.device_name ELSE registered_devices.device_name END,
                device_type = CASE WHEN %s THEN EXCLUDED.device_type ELSE registered_devices.device_type END,
                is_protected = EXCLUDED.is_protected OR registered_devices.is_protected,
                status = 'ACTIVE',
                last_active_at = EXCLUDED.last_active_at
            WHERE registered_devices.owner_id IS NULL OR registered_devices.owner_id = EXCLUDED.owner_id
                OR registered_devices.status = 'DETACHED'
            RETURNING id, is_protected
            """,
            (owner_id, mac, name, device_type, protected, now, now, refresh_name, refresh_name),
        )
        return cur.fetchone()

    def register_device(
        self, owner_id: int, device_id: str = "", mac_address: str = "", name: str = "", device_name: str = "", device_type: str = "", notes: str = ""
    ) -> Dict[str, Any]:
        raw_mac = device_id or mac_address
        normalized_id = normalize_mac_address(raw_mac)
        if not normalized_id:
            raise ValueError("Device ID / MAC address diperlukan.")
        dev_name = (name or device_name).strip() if (name or device_name) else f"ESP32 ({normalized_id[-5:]})"
        dev_type = device_type.strip() if device_type else "esp32"
        is_protected = (normalized_id in PROTECTED_DEVICE_MACS)
        now = utc_now()
        hist_notes = notes.strip() if notes else "Tautan aktif (Device Registered)"

        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                # 1. Ambil username untuk audit history
                cur.execute("SELECT username FROM users WHERE id = %s", (int(owner_id),))
                u_row = cur.fetchone()
                username = u_row["username"] if u_row else f"user_{owner_id}"

                ret_row = self._claim_registered_board(cur, int(owner_id), normalized_id, dev_name, dev_type, is_protected, now)
                if not ret_row:
                    return {"success": False, "device_id": normalized_id, "detail": "Perangkat masih tertaut pada akun lain."}
                self.set_rls_context(cur, owner_id)
                dev_db_id = ret_row["id"]
                final_is_protected = ret_row["is_protected"]

                # 4. Catat riwayat ke board_binding_history
                cur.execute(
                    """
                    SELECT id FROM board_binding_history
                    WHERE LOWER(device_mac) = %s AND user_id = %s AND status = 'ACTIVE'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (normalized_id.lower(), int(owner_id)),
                )
                hist_row = cur.fetchone()
                if hist_row:
                    cur.execute(
                        """
                        UPDATE board_binding_history
                        SET last_active_at = %s, device_name = %s, device_type = %s, username = %s,
                            notes = CASE WHEN %s != '' THEN %s ELSE notes END
                        WHERE id = %s
                        """,
                        (now, dev_name, dev_type, username, (notes or "").strip(), (notes or "").strip(), hist_row["id"]),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO board_binding_history
                        (device_mac, user_id, username, device_name, device_type, linked_at, last_active_at, status, notes)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, 'ACTIVE', %s)
                        """,
                        (normalized_id, int(owner_id), username, dev_name, dev_type, now, now, hist_notes),
                    )
            conn.commit()
        return {"id": dev_db_id, "device_id": normalized_id, "name": dev_name, "is_protected": final_is_protected}

    def detach_device(self, device_id: str, owner_id: Optional[int] = None, reason: str = "Tautan dipisahkan") -> bool:
        normalized_id = normalize_mac_address(device_id)
        if not normalized_id:
            return False
        now = utc_now()
        with self._get_resource_conn(owner_id, role="admin" if owner_id is None else "user") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, owner_id FROM registered_devices WHERE LOWER(device_id) = %s FOR UPDATE", (normalized_id.lower(),))
                dev = cur.fetchone()
                if not dev:
                    return False
                dev_owner = dev.get("owner_id")
                if owner_id is not None and dev_owner and int(dev_owner) != int(owner_id):
                    return False

                # Update riwayat tautan
                cur.execute(
                    """
                    UPDATE board_binding_history
                    SET status = 'DETACHED', unlinked_at = %s, notes = %s
                    WHERE LOWER(device_mac) = %s AND user_id = %s AND status = 'ACTIVE'
                    """,
                    (now, reason, normalized_id.lower(), dev_owner),
                )

                # Pisahkan dari user: set owner_id = NULL (JANGAN PERNAH HAPUS ROW-NYA!)
                if owner_id is not None:
                    cur.execute(
                        "SELECT public.release_owned_boards(%s, %s::timestamptz) AS affected",
                        (normalized_id, now),
                    )
                    affected = cur.fetchone()["affected"] > 0
                else:
                    cur.execute(
                        """
                        UPDATE registered_devices
                        SET owner_id = NULL, status = 'DETACHED', last_active_at = %s
                        WHERE id = %s
                        """,
                        (now, dev["id"]),
                    )
                    affected = cur.rowcount > 0
            conn.commit()
        return affected

    def detach_user_devices(self, user_id: int, reason: str = "MCP diputuskan") -> List[str]:
        now = utc_now()
        detached_macs = []
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT device_id FROM registered_devices WHERE owner_id = %s", (int(user_id),))
                devices = cur.fetchall()
                for d in devices:
                    mac = str(d["device_id"])
                    detached_macs.append(mac)
                    cur.execute(
                        """
                        UPDATE board_binding_history
                        SET status = 'DETACHED', unlinked_at = %s, notes = %s
                        WHERE LOWER(device_mac) = %s AND user_id = %s AND status = 'ACTIVE'
                        """,
                        (now, reason, mac.lower(), int(user_id)),
                    )
                if detached_macs:
                    cur.execute("SELECT public.release_owned_boards(%s, %s::timestamptz)", (None, now))
            conn.commit()
        return detached_macs

    def delete_device(self, owner_id: int, device_id: str) -> bool:
        normalized_id = normalize_mac_address(device_id)
        if not normalized_id:
            return False
        # Board ID Master E8:3D:C1:9B:B5:14 dan board berstatus protected JANGAN PERNAH DIHAPUS!
        if normalized_id in PROTECTED_DEVICE_MACS or self.is_device_protected(normalized_id):
            return self.detach_device(normalized_id, owner_id=owner_id, reason="Perangkat terlindungi (protected) - dipisahkan bukan dihapus")

        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE board_binding_history
                    SET status = 'DETACHED', unlinked_at = %s, notes = %s
                    WHERE LOWER(device_mac) = %s AND user_id = %s AND status = 'ACTIVE'
                    """,
                    (now, "Device dihapus dari sistem", normalized_id.lower(), int(owner_id)),
                )
                cur.execute(
                    "DELETE FROM registered_devices WHERE LOWER(device_id) = %s AND owner_id = %s",
                    (normalized_id.lower(), int(owner_id)),
                )
                affected = cur.rowcount > 0
            conn.commit()
        return affected

    def record_device_activity(self, device_id: str, owner_id: Optional[int] = None) -> None:
        norm = normalize_mac_address(device_id)
        if not norm:
            return
        now = utc_now()
        with self._get_resource_conn(owner_id, role="system" if owner_id is None else "user") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE registered_devices SET last_active_at = %s WHERE LOWER(device_id) = %s",
                    (now, norm.lower()),
                )
                if owner_id:
                    cur.execute(
                        """
                        UPDATE board_binding_history
                        SET last_active_at = %s
                        WHERE LOWER(device_mac) = %s AND user_id = %s AND status = 'ACTIVE'
                        """,
                        (now, norm.lower(), int(owner_id)),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE board_binding_history
                        SET last_active_at = %s
                        WHERE LOWER(device_mac) = %s AND status = 'ACTIVE'
                        """,
                        (now, norm.lower()),
                    )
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

        with self._get_resource_conn(user_id, role="admin" if user_id is None else "user") as conn:
            with conn.cursor() as cur:
                sql = """
                    SELECT
                        bbh.id,
                        bbh.device_mac,
                        bbh.user_id,
                        bbh.username,
                        bbh.device_name,
                        bbh.device_type,
                        bbh.slot_number,
                        bbh.request_id,
                        bbh.linked_at,
                        bbh.last_active_at,
                        bbh.unlinked_at,
                        bbh.status,
                        bbh.notes,
                        bbh.created_at,
                        rd.is_protected,
                        CASE
                            WHEN bbh.status = 'ACTIVE' THEN 'Sedang Tertaut'
                            ELSE 'Terputus / Riwayat Lampau'
                        END as status_label
                    FROM board_binding_history bbh
                    LEFT JOIN registered_devices rd ON LOWER(rd.device_id) = LOWER(bbh.device_mac)
                    WHERE 1=1
                """
                params: List[Any] = []
                if user_id is not None:
                    sql += " AND bbh.user_id = %s"
                    params.append(int(user_id))
                if target_slot is not None:
                    sql += " AND bbh.slot_number = %s"
                    params.append(int(target_slot))
                if device_mac:
                    norm = normalize_mac_address(device_mac) or str(device_mac).strip()
                    clean = norm.replace(":", "").replace("-", "").lower()
                    sql += " AND (LOWER(bbh.device_mac) = %s OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = %s)"
                    params.extend([norm.lower(), clean])
                sql += " ORDER BY bbh.id DESC LIMIT %s"
                params.append(int(limit or 50))
                cur.execute(sql, params)
                rows = cur.fetchall()
                res = []
                for r in rows:
                    item = dict(r)
                    item["linked_at_str"] = _format_ts(item.get("linked_at"))
                    item["last_active_str"] = _format_ts(item.get("last_active_at"))
                    item["unlinked_at_str"] = _format_ts(item.get("unlinked_at"))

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

        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                # 1. Cek xiaozhi_tokens aktif
                cur.execute(
                    """
                    SELECT xt.user_id, xt.slot_number, xt.device_label, u.username, 'ACTIVE' as status
                    FROM xiaozhi_tokens xt
                    JOIN users u ON u.id = xt.user_id
                    WHERE (LOWER(xt.board_mac) = %s OR LOWER(REPLACE(REPLACE(xt.board_mac, ':', ''), '-', '')) = %s)
                      AND COALESCE(xt.is_active, TRUE) = TRUE
                    ORDER BY xt.updated_at DESC LIMIT 1
                    """,
                    (norm.lower(), clean),
                )
                row = cur.fetchone()
                if row:
                    return dict(row)

                # 2. Cek registered_devices aktif
                cur.execute(
                    """
                    SELECT rd.owner_id as user_id, 1 as slot_number, rd.device_name as device_label, u.username, rd.status
                    FROM registered_devices rd
                    JOIN users u ON u.id = rd.owner_id
                    WHERE (LOWER(rd.device_id) = %s OR LOWER(REPLACE(REPLACE(rd.device_id, ':', ''), '-', '')) = %s)
                      AND rd.status = 'ACTIVE' AND rd.owner_id IS NOT NULL
                    ORDER BY rd.id DESC LIMIT 1
                    """,
                    (norm.lower(), clean),
                )
                row = cur.fetchone()
                if row:
                    return dict(row)

                # 3. Cek board_binding_history aktif
                cur.execute(
                    """
                    SELECT bbh.user_id, bbh.slot_number, bbh.device_name as device_label, bbh.username, bbh.status
                    FROM board_binding_history bbh
                    WHERE (LOWER(bbh.device_mac) = %s OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = %s)
                      AND bbh.status = 'ACTIVE'
                    ORDER BY bbh.id DESC LIMIT 1
                    """,
                    (norm.lower(), clean),
                )
                row = cur.fetchone()
                if row:
                    return dict(row)

                # 4. Deteksi riwayat paling baru jika sedang terputus
                cur.execute(
                    """
                    SELECT bbh.user_id, bbh.slot_number, bbh.device_name as device_label, bbh.username, bbh.status
                    FROM board_binding_history bbh
                    WHERE (LOWER(bbh.device_mac) = %s OR LOWER(REPLACE(REPLACE(bbh.device_mac, ':', ''), '-', '')) = %s)
                    ORDER BY bbh.id DESC LIMIT 1
                    """,
                    (norm.lower(), clean),
                )
                row = cur.fetchone()
                if row:
                    d = dict(row)
                    d["is_latest_historic"] = True
                    return d

        return None

    def get_user_board_history(self, user_id: int) -> List[Dict[str, Any]]:
        return self.get_board_binding_history(user_id=int(user_id))

    def list_all_devices(self) -> List[Dict[str, Any]]:
        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        rd.*,
                        u.username as owner_username
                    FROM registered_devices rd
                    LEFT JOIN users u ON rd.owner_id = u.id
                    ORDER BY rd.is_protected DESC, rd.created_at DESC
                    """
                )
                rows = cur.fetchall()
                res = []
                for r in rows:
                    item = dict(r)
                    item["created_at_str"] = _format_ts(item.get("created_at"))
                    item["last_active_str"] = _format_ts(item.get("last_active_at"))
                    res.append(item)
                return res

    def find_device_by_id(self, device_id: str) -> Optional[Dict[str, Any]]:
        if not device_id:
            return None
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM registered_devices WHERE LOWER(device_id) = %s", (device_id.lower().strip(),))
                return cur.fetchone()

    def find_device_by_mac(self, mac_address: str) -> Optional[Dict[str, Any]]:
        if not mac_address:
            return None
        raw = mac_address.strip().lower()
        clean = raw.replace(":", "").replace("-", "")
        parts = [clean[i:i+2] for i in range(0, len(clean), 2)] if len(clean) == 12 else []
        with_colons = ":".join(parts) if parts else raw
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT * FROM registered_devices
                    WHERE LOWER(device_id) = %s
                       OR LOWER(device_id) = %s
                       OR LOWER(REPLACE(REPLACE(device_id, ':', ''), '-', '')) = %s
                    ORDER BY id DESC LIMIT 1
                    """,
                    (raw, with_colons, clean),
                )
                row = cur.fetchone()
                return dict(row) if row else None
