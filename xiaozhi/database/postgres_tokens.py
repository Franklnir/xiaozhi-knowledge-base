"""Token slots and board binding for PostgresStore."""
import logging
from typing import Any, Dict, List, Optional

from xiaozhi.database.postgres_relay import _format_ts

from xiaozhi.core.security import (
    decrypt_secret,
    encrypt_secret,
    xiaozhi_token_hash,
)
from xiaozhi.core.utils import (
    normalize_mac_address,
    utc_now,
)


logger = logging.getLogger("xiaozhi.postgres")


class PostgresTokenMixin:
    def set_xiaozhi_token(self, owner_id: int, token: str, slot: int = 1, device_label: str = "", request_id: str = "") -> None:
        slot_num = int(slot or 1)
        if slot_num < 1 or slot_num > 3:
            raise ValueError("Slot token XiaoZhi hanya diizinkan untuk Slot 1, 2, atau 3.")
        token_clean = token.strip()
        t_hash = xiaozhi_token_hash(token_clean)
        t_cipher = encrypt_secret(token_clean)
        now = utc_now()

        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                # Dapatkan data eksisting di slot ini
                cur.execute(
                    "SELECT token_hash, board_mac, device_label FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s",
                    (int(owner_id), slot_num),
                )
                existing = cur.fetchone()

                # Resolusi label default
                cur.execute("SELECT username FROM users WHERE id = %s", (int(owner_id),))
                u_row = cur.fetchone()
                username = u_row["username"] if u_row else f"user_{owner_id}"

                default_label = f"{username} - Slot 1" if slot_num == 1 else f"XiaoZhi {slot_num}"
                label_clean = (device_label or "").strip()[:60] or (existing.get("device_label") if existing else "") or default_label

                new_board_mac = ""
                if existing:
                    old_hash = existing.get("token_hash", "")
                    old_mac = existing.get("board_mac", "")
                    if old_hash == t_hash:
                        # Token sama: pertahankan board_mac yang sudah terkunci
                        new_board_mac = old_mac
                    else:
                        # Token baru: board_mac dilepas otomatis karena endpoint baru
                        new_board_mac = ""
                        if old_mac:
                            cur.execute(
                                """
                                UPDATE board_binding_history
                                SET unlinked_at = %s, status = 'UNLINKED',
                                    notes = COALESCE(notes, '') || ' | Token diperbarui [Req: ' || %s || ']'
                                WHERE user_id = %s AND device_mac = %s AND status = 'ACTIVE'
                                """,
                                (now, request_id or "renew", int(owner_id), old_mac),
                            )
                else:
                    new_board_mac = ""

                cur.execute(
                    """
                    INSERT INTO xiaozhi_tokens (user_id, slot_number, device_label, board_mac, token_ciphertext, token_hash, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT(user_id, slot_number) DO UPDATE SET
                        device_label = EXCLUDED.device_label,
                        board_mac = EXCLUDED.board_mac,
                        token_ciphertext = EXCLUDED.token_ciphertext,
                        token_hash = EXCLUDED.token_hash,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (int(owner_id), slot_num, label_clean, new_board_mac, t_cipher, t_hash, now, now),
                )
            conn.commit()

    def bind_board_to_slot(self, owner_id: int, slot: int = 1, device_mac: str = "", request_id: str = "") -> Dict[str, Any]:
        """Kunci board hardware MAC ke slot tertentu secara read-only (anti-spoofing)."""
        norm_mac = normalize_mac_address(device_mac)
        if not norm_mac:
            return {"success": False, "detail": "Format MAC address tidak valid."}
        slot_num = int(slot or 1)
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT board_mac, device_label FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s FOR UPDATE",
                    (int(owner_id), slot_num),
                )
                row = cur.fetchone()
                if not row:
                    return {"success": False, "detail": f"Slot {slot_num} belum tersimpan endpoint MCP."}

                current_mac = (row.get("board_mac") or "").strip().upper()
                label = row.get("device_label") or f"Slot {slot_num}"
                if current_mac and current_mac != norm_mac:
                    # Slot sudah terkunci ke MAC lain -> dilarang override manual
                    return {
                        "success": False,
                        "detail": f"Slot {slot_num} ({label}) telah terkunci ke board MAC {current_mac}. Lepaskan board terlebih dahulu.",
                        "current_mac": current_mac,
                        "is_locked": True,
                    }

                # Dapatkan username untuk audit log
                cur.execute("SELECT username FROM users WHERE id = %s", (int(owner_id),))
                u_row = cur.fetchone()
                username = u_row["username"] if u_row else f"user_{owner_id}"

                # Cross-account claims are checked by the device service in this transaction.
                self.set_rls_context(cur, owner_id, user_role="system")
                claimed = self._claim_registered_board(cur, int(owner_id), norm_mac, label, "esp32", False, now, refresh_name=False)
                self.set_rls_context(cur, owner_id)
                if not claimed:
                    return {"success": False, "detail": "Board masih tertaut pada akun lain. Lepaskan dari akun tersebut terlebih dahulu."}

                # Kunci MAC ke slot user saat ini
                cur.execute(
                    """
                    UPDATE xiaozhi_tokens
                    SET board_mac = %s, updated_at = %s
                    WHERE user_id = %s AND slot_number = %s
                    """,
                    (norm_mac, now, int(owner_id), slot_num),
                )

                # Rekam ke audit history jika belum aktif
                cur.execute(
                    """
                    SELECT id FROM board_binding_history
                    WHERE (LOWER(device_mac) = LOWER(%s) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(%s, ':', ''), '-', '')))
                      AND user_id = %s AND status = 'ACTIVE'
                    LIMIT 1
                    """,
                    (norm_mac, norm_mac, int(owner_id)),
                )
                hist_active = cur.fetchone()
                if not hist_active:
                    cur.execute(
                        """
                        INSERT INTO board_binding_history
                        (device_mac, user_id, username, device_name, device_type, slot_number, request_id, linked_at, last_active_at, status, notes)
                        VALUES (%s, %s, %s, %s, 'ESP32_SLOT', %s, %s, %s, %s, 'ACTIVE', %s)
                        """,
                        (norm_mac, int(owner_id), username, label, slot_num, request_id or "", now, now, f"Terkunci ke Slot {slot_num} ({label})"),
                    )

            conn.commit()
        return {"success": True, "slot": slot_num, "board_mac": norm_mac, "label": label, "is_locked": True, "request_id": request_id}

    def detach_board_from_slot(self, owner_id: int, slot: int = 1, request_id: str = "") -> Dict[str, Any]:
        """Lepaskan board MAC dari slot (memungkinkan board baru ditautkan)."""
        slot_num = int(slot or 1)
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT board_mac, device_label FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s",
                    (int(owner_id), slot_num),
                )
                row = cur.fetchone()
                if not row or not row.get("board_mac"):
                    return {"success": False, "detail": f"Tidak ada board yang tertaut pada Slot {slot_num}."}
                old_mac = row["board_mac"]
                cur.execute(
                    """
                    UPDATE xiaozhi_tokens
                    SET board_mac = '', updated_at = %s
                    WHERE user_id = %s AND slot_number = %s
                    """,
                    (now, int(owner_id), slot_num),
                )
                cur.execute(
                    """
                    UPDATE board_binding_history
                    SET unlinked_at = %s, status = 'DETACHED',
                        notes = COALESCE(notes, '') || ' | Dilepas dari Slot ' || %s || ' [Req: ' || %s || ']'
                    WHERE user_id = %s AND (LOWER(device_mac) = LOWER(%s) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(%s, ':', ''), '-', ''))) AND status = 'ACTIVE'
                    """,
                    (now, str(slot_num), request_id or "manual", int(owner_id), old_mac, old_mac),
                )
                # Lepaskan juga dari registered_devices untuk user ini
                cur.execute("SELECT public.release_owned_boards(%s, %s::timestamptz)", (old_mac, now))
            conn.commit()
        return {"success": True, "slot": slot_num, "detached": True, "device_mac": old_mac, "request_id": request_id}

    def update_slot_label(self, owner_id: int, slot: int = 1, device_label: str = "", request_id: str = "") -> bool:
        """Perbarui nama/ruangan slot tanpa mereset token atau melepas MAC yang terkunci."""
        slot_num = int(slot or 1)
        label_clean = (device_label or "").strip()[:60] or f"Slot {slot_num}"
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE xiaozhi_tokens
                    SET device_label = %s, updated_at = %s
                    WHERE user_id = %s AND slot_number = %s
                    """,
                    (label_clean, now, int(owner_id), slot_num),
                )
                affected = cur.rowcount > 0
            conn.commit()
        return affected

    def get_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None) -> Optional[str]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                if slot is not None:
                    cur.execute(
                        "SELECT token_ciphertext FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s",
                        (int(owner_id), int(slot)),
                    )
                else:
                    cur.execute(
                        "SELECT token_ciphertext FROM xiaozhi_tokens WHERE user_id = %s ORDER BY slot_number ASC LIMIT 1",
                        (int(owner_id),),
                    )
                row = cur.fetchone()
                if row and row.get("token_ciphertext"):
                    return decrypt_secret(row["token_ciphertext"])
        return None

    def get_xiaozhi_token_info(self, owner_id: int, slot: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                if slot is not None:
                    cur.execute(
                        "SELECT slot_number, device_label, board_mac, token_ciphertext, token_hash, COALESCE(is_active, TRUE) as is_active, created_at, updated_at FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s",
                        (int(owner_id), int(slot)),
                    )
                else:
                    cur.execute(
                        "SELECT slot_number, device_label, board_mac, token_ciphertext, token_hash, COALESCE(is_active, TRUE) as is_active, created_at, updated_at FROM xiaozhi_tokens WHERE user_id = %s ORDER BY slot_number ASC LIMIT 1",
                        (int(owner_id),),
                    )
                row = cur.fetchone()
                if not row:
                    return None
                token = decrypt_secret(row["token_ciphertext"])
                preview = f"{token[:4]}...{token[-4:]}" if len(token) > 8 else token
                board_mac = (row.get("board_mac") or "").strip().upper()
                return {
                    "slot_number": row.get("slot_number", 1) or 1,
                    "device_label": row.get("device_label", "XiaoZhi 1") or "XiaoZhi 1",
                    "board_mac": board_mac,
                    "is_locked": bool(board_mac),
                    "is_active": bool(row.get("is_active", True)),
                    "preview": preview,
                    "token_hash": row["token_hash"],
                    "created_at": _format_ts(row["created_at"]) if "created_at" in row else "",
                    "updated_at": _format_ts(row.get("updated_at")) if "updated_at" in row else "",
                }

    def list_user_xiaozhi_tokens(self, owner_id: int) -> List[Dict[str, Any]]:
        """List all active token slots (up to 3) for a specific user with board MAC lock status."""
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT slot_number, device_label, board_mac, token_ciphertext, token_hash, COALESCE(is_active, TRUE) as is_active, created_at, updated_at
                    FROM xiaozhi_tokens
                    WHERE user_id = %s
                    ORDER BY slot_number ASC
                    """,
                    (int(owner_id),),
                )
                rows = cur.fetchall()
        result = []
        for row in rows:
            token = decrypt_secret(row["token_ciphertext"])
            preview = f"{token[:4]}...{token[-4:]}" if len(token) > 8 else token
            board_mac = (row.get("board_mac") or "").strip().upper()
            result.append({
                "slot_number": row.get("slot_number", 1) or 1,
                "device_label": row.get("device_label", f"XiaoZhi {row.get('slot_number', 1)}") or f"XiaoZhi {row.get('slot_number', 1)}",
                "board_mac": board_mac,
                "is_locked": bool(board_mac),
                "is_active": bool(row.get("is_active", True)),
                "preview": preview,
                "token_hash": row["token_hash"],
                "created_at": _format_ts(row["created_at"]) if "created_at" in row else "",
                "updated_at": _format_ts(row.get("updated_at")) if "updated_at" in row else "",
            })
        return result

    def delete_xiaozhi_token(self, owner_id: int, slot: Optional[int] = None, request_id: str = "") -> bool:
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                # Dapatkan board_mac yang terhubung sebelum dihapus
                if slot is not None:
                    cur.execute("SELECT board_mac FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s", (int(owner_id), int(slot)))
                    row = cur.fetchone()
                    if row and row.get("board_mac"):
                        b_mac = row["board_mac"]
                        cur.execute(
                            """
                            UPDATE board_binding_history
                            SET unlinked_at = %s, status = 'UNLINKED',
                                notes = COALESCE(notes, '') || ' | Slot ' || %s || ' dihapus [Req: ' || %s || ']'
                            WHERE user_id = %s AND (LOWER(device_mac) = LOWER(%s) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(%s, ':', ''), '-', ''))) AND status = 'ACTIVE'
                            """,
                            (now, str(slot), request_id or "delete_slot", int(owner_id), b_mac, b_mac),
                        )
                        # Lepaskan juga board dari registered_devices untuk user ini
                        cur.execute("SELECT public.release_owned_boards(%s, %s::timestamptz)", (b_mac, now))
                    cur.execute("DELETE FROM xiaozhi_tokens WHERE user_id = %s AND slot_number = %s", (int(owner_id), int(slot)))
                else:
                    cur.execute("SELECT board_mac FROM xiaozhi_tokens WHERE user_id = %s", (int(owner_id),))
                    rows = cur.fetchall()
                    for r in rows:
                        if r.get("board_mac"):
                            b_mac = r["board_mac"]
                            cur.execute(
                                """
                                UPDATE board_binding_history
                                SET unlinked_at = %s, status = 'UNLINKED',
                                    notes = COALESCE(notes, '') || ' | Semua slot dihapus [Req: ' || %s || ']'
                                WHERE user_id = %s AND (LOWER(device_mac) = LOWER(%s) OR LOWER(REPLACE(REPLACE(device_mac, ':', ''), '-', '')) = LOWER(REPLACE(REPLACE(%s, ':', ''), '-', ''))) AND status = 'ACTIVE'
                                """,
                                (now, request_id or "delete_all", int(owner_id), b_mac, b_mac),
                            )
                            cur.execute("SELECT public.release_owned_boards(%s, %s::timestamptz)", (b_mac, now))
                    cur.execute("DELETE FROM xiaozhi_tokens WHERE user_id = %s", (int(owner_id),))
                affected = cur.rowcount > 0
                cur.execute("SELECT COUNT(*) as cnt FROM xiaozhi_tokens WHERE user_id = %s", (int(owner_id),))
                rem_row = cur.fetchone()
                remaining = rem_row["cnt"] if rem_row else 0
            conn.commit()

        if remaining == 0:
            try:
                self.detach_user_devices(int(owner_id), reason="Semua slot MCP Xiaozhi diputus / dihapus")
            except Exception as exc:
                logger.warning("Gagal memisahkan device saat hapus token user %s: %s", owner_id, exc)
        return affected

    def delete_xiaozhi_token_by_hash(self, token: str) -> bool:
        t_hash = xiaozhi_token_hash(token)
        target_user_id = None
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT user_id FROM xiaozhi_tokens WHERE token_hash = %s", (t_hash,))
                row = cur.fetchone()
                if row:
                    target_user_id = row["user_id"]
                cur.execute("DELETE FROM xiaozhi_tokens WHERE token_hash = %s", (t_hash,))
                affected = cur.rowcount > 0
            conn.commit()
        if target_user_id:
            try:
                with self._get_resource_conn(role="system") as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT COUNT(*) as cnt FROM xiaozhi_tokens WHERE user_id = %s", (int(target_user_id),))
                        rem = cur.fetchone()
                        if rem and rem["cnt"] == 0:
                            self.detach_user_devices(target_user_id, reason="MCP Token dihapus by hash")
            except Exception as exc:
                logger.warning("Gagal memisahkan device saat hapus token hash user %s: %s", target_user_id, exc)
        return affected

    def list_xiaozhi_tokens(self) -> List[Dict[str, Any]]:
        return self._list_xiaozhi_tokens()

    def list_active_mcp_tokens(self) -> List[Dict[str, Any]]:
        return self._list_xiaozhi_tokens(only_active=True)

    def _list_xiaozhi_tokens(self, *, only_active: bool = False) -> List[Dict[str, Any]]:
        scope = self._get_resource_conn(db_role="app_mcp_connector") if only_active else self._get_resource_conn(role="admin")
        with scope as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT user_id, slot_number, device_label, board_mac, token_ciphertext, token_hash, COALESCE(is_active, TRUE) as is_active FROM xiaozhi_tokens ORDER BY user_id, slot_number")
                rows = cur.fetchall()
        result = []
        for row in rows:
            token = decrypt_secret(row["token_ciphertext"])
            if token:
                result.append({
                    "user_id": row["user_id"],
                    "slot_number": row.get("slot_number", 1) or 1,
                    "device_label": row.get("device_label", "XiaoZhi 1") or "XiaoZhi 1",
                    "board_mac": row.get("board_mac") or "",
                    "token": token,
                    "token_hash": row["token_hash"],
                    "is_active": bool(row.get("is_active", True)),
                })
        return result

    def find_user_by_mcp_token(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        t_hash = xiaozhi_token_hash(token)
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.*, t.slot_number, t.device_label FROM users u
                    JOIN xiaozhi_tokens t ON u.id = t.user_id
                    WHERE t.token_hash = %s
                    """,
                    (t_hash,),
                )
                return cur.fetchone()
