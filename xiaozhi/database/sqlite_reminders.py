"""Reminders persistence for SQLiteStore."""
import logging
from typing import Any, Dict, List

from xiaozhi.core.utils import (
    utc_now,
)




logger = logging.getLogger("xiaozhi.sqlite")


class SQLiteRemindersMixin:
    def add_reminder(self, owner_id: int, reminder_id: str, message: str, scheduled_at: str) -> Dict[str, Any]:
        conn = self._get_conn()
        now = utc_now()
        conn.execute(
            "INSERT INTO reminders (id, owner_id, message, scheduled_at, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (reminder_id, owner_id, message, scheduled_at, now)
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
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM reminders WHERE owner_id = ? ORDER BY scheduled_at",
            (owner_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_reminder(self, owner_id: int, reminder_id: str, *, pending_only: bool = False) -> bool:
        conn = self._get_conn()
        sql = "DELETE FROM reminders WHERE id = ? AND owner_id = ?"
        if pending_only:
            sql += " AND status = 'pending'"
        cursor = conn.execute(sql, (reminder_id, owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def get_due_reminders(self) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        now = utc_now()
        rows = conn.execute(
            "UPDATE reminders SET status = 'triggered' "
            "WHERE status = 'pending' AND julianday(scheduled_at) <= julianday(?) RETURNING *",
            (now,)
        ).fetchall()
        conn.commit()
        return [dict(row) for row in rows]

    def mark_reminder_sent(self, reminder_id: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE reminders SET status = 'sent', sent_at = ? WHERE id = ?",
            (utc_now(), reminder_id)
        )
        conn.commit()
