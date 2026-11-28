"""Reminders persistence for PostgresStore."""
import logging
from typing import Any, Dict, List

from xiaozhi.database.postgres_relay import _format_ts

from xiaozhi.core.utils import (
    utc_now,
)




logger = logging.getLogger("xiaozhi.postgres")


class PostgresRemindersMixin:
    def add_reminder(self, owner_id: int, reminder_id: str, message: str, scheduled_at: str) -> Dict[str, Any]:
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO reminders (id, owner_id, message, scheduled_at, status, created_at)
                    VALUES (%s, %s, %s, %s, 'pending', %s)
                    """,
                    (reminder_id, int(owner_id), message.strip(), scheduled_at, now),
                )
            conn.commit()
        return {
            "id": reminder_id,
            "owner_id": owner_id,
            "message": message,
            "scheduled_at": scheduled_at,
            "status": "pending",
            "created_at": now,
        }

    def list_reminders(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM reminders WHERE owner_id = %s ORDER BY scheduled_at ASC", (int(owner_id),))
                rows = [dict(r) for r in cur.fetchall()]
                for r in rows:
                    if "created_at" in r:
                        r["created_at"] = _format_ts(r["created_at"]) or ""
                return rows

    def delete_reminder(self, owner_id: int, reminder_id: str, *, pending_only: bool = False) -> bool:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                sql = "DELETE FROM reminders WHERE id = %s AND owner_id = %s"
                if pending_only:
                    sql += " AND status = 'pending'"
                cur.execute(sql, (reminder_id, int(owner_id)))
                affected = cur.rowcount > 0
            conn.commit()
        return affected

    def get_due_reminders(self) -> List[Dict[str, Any]]:
        now = utc_now()
        with self._get_resource_conn(db_role="app_reminder_worker") as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE reminders SET status = 'processing' "
                    "WHERE status = 'pending' AND scheduled_at <= %s RETURNING *",
                    (now,),
                )
                reminders = [dict(r) for r in cur.fetchall()]
                for r in reminders:
                    if "created_at" in r:
                        r["created_at"] = _format_ts(r["created_at"]) or ""
            conn.commit()
        return sorted(reminders, key=lambda row: row["scheduled_at"])

    def mark_reminder_sent(self, reminder_id: str) -> None:
        with self._get_resource_conn(db_role="app_reminder_worker") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT public.complete_due_reminder(%s, %s::timestamptz)", (reminder_id, utc_now()))
            conn.commit()
