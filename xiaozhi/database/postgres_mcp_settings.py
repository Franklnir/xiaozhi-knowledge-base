"""MCPSettings persistence for PostgresStore."""
import logging
from typing import Any, Dict, List


from xiaozhi.core.utils import (
    utc_now,
)




logger = logging.getLogger("xiaozhi.postgres")


class PostgresMCPSettingsMixin:
    def get_mcp_settings(self, user_id: int) -> Dict[str, Any]:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM mcp_user_settings WHERE user_id = %s", (int(user_id),))
                row = cur.fetchone()
                if not row:
                    return {"user_id": user_id, "mcp_blocked": False, "blocked_at": None, "blocked_reason": None}
                return {
                    "user_id": row["user_id"],
                    "mcp_blocked": bool(row["mcp_blocked"]),
                    "blocked_at": row["blocked_at"],
                    "blocked_reason": row["blocked_reason"],
                }

    def set_mcp_blocked(self, user_id: int, blocked: bool, reason: str = "") -> None:
        now = utc_now()
        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO mcp_user_settings (user_id, mcp_blocked, blocked_at, blocked_reason, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT(user_id) DO UPDATE SET
                        mcp_blocked = EXCLUDED.mcp_blocked,
                        blocked_at = EXCLUDED.blocked_at,
                        blocked_reason = EXCLUDED.blocked_reason,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (int(user_id), bool(blocked), now if blocked else None, reason if blocked else "", now, now),
                )
            conn.commit()

    def is_mcp_blocked(self, user_id: int) -> bool:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT mcp_blocked FROM mcp_user_settings WHERE user_id = %s", (int(user_id),))
                row = cur.fetchone()
                return bool(row["mcp_blocked"]) if row else False

    def get_mcp_tool_toggles(self, user_id: int) -> Dict[str, bool]:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT tool_name, enabled FROM mcp_tool_toggles WHERE user_id = %s", (int(user_id),))
                return {row["tool_name"]: bool(row["enabled"]) for row in cur.fetchall()}

    def set_mcp_tool_toggle(self, user_id: int, tool_name: str, enabled: bool) -> None:
        now = utc_now()
        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO mcp_tool_toggles (user_id, tool_name, enabled, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT(user_id, tool_name) DO UPDATE SET
                        enabled = EXCLUDED.enabled,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (int(user_id), tool_name, bool(enabled), now, now),
                )
            conn.commit()

    def is_mcp_tool_enabled(self, user_id: int, tool_name: str) -> bool:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT enabled FROM mcp_tool_toggles WHERE user_id = %s AND tool_name = %s",
                    (int(user_id), tool_name),
                )
                row = cur.fetchone()
                return bool(row["enabled"]) if row else True

    def get_all_mcp_settings_for_admin(self) -> List[Dict[str, Any]]:
        """Get MCP settings for all users (admin view)."""
        with self._get_resource_conn(role="admin") as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT u.id as user_id, u.username,
                           COALESCE(s.mcp_blocked, FALSE) as mcp_blocked,
                           s.blocked_at, s.blocked_reason
                    FROM users u
                    LEFT JOIN mcp_user_settings s ON u.id = s.user_id
                    WHERE u.role != 'admin'
                    ORDER BY u.username
                """)
                return cur.fetchall()
