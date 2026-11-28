"""Token slots and board binding for SQLiteStore."""
import logging
from typing import Any, Dict, List, Optional

from xiaozhi.core.security import (
    decrypt_secret,
    encrypt_secret,
    xiaozhi_token_hash,
)
from xiaozhi.core.utils import (
    normalize_mac_address,
    utc_now,
)


logger = logging.getLogger("xiaozhi.sqlite")


class SQLiteTokenMixin:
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
