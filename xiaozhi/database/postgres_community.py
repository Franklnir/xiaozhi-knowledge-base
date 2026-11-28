"""Community chat persistence for PostgresStore."""
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from xiaozhi.database.postgres_relay import _format_ts

from xiaozhi.core.utils import (
    utc_now,
)


logger = logging.getLogger("xiaozhi.postgres")


class PostgresCommunityMixin:
    def add_community_chat(
        self,
        user_id: int,
        username: str,
        role: str,
        content: str = "",
        msg_type: str = "text",
        voice_filename: Optional[str] = None,
        voice_duration: int = 0,
        reply_to_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Insert a community chat message and broadcast notification event."""
        now_dt = datetime.now()
        created_at = utc_now()
        created_date = now_dt.strftime("%Y-%m-%d")

        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO community_chats (
                        user_id, username, role, content, msg_type,
                        voice_filename, voice_duration, reply_to_id, created_at, created_date
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        int(user_id),
                        username,
                        role,
                        content or "",
                        msg_type,
                        voice_filename,
                        int(voice_duration or 0),
                        reply_to_id,
                        created_at,
                        created_date,
                    ),
                )
                message_id = cur.fetchone()["id"]
                # Send lightweight NOTIFY signal (only message ID)
                cur.execute("SELECT pg_notify('community_chat', %s)", (json.dumps({"id": message_id}),))
            conn.commit()

        reply_to = None
        if reply_to_id:
            reply_to = self.get_community_chat(reply_to_id)

        return {
            "id": message_id,
            "user_id": user_id,
            "username": username,
            "role": role,
            "content": content or "",
            "msg_type": msg_type,
            "voice_filename": voice_filename,
            "voice_duration": int(voice_duration or 0),
            "reply_to_id": reply_to_id,
            "reply_to": reply_to,
            "created_at": created_at,
            "created_date": created_date,
        }

    def get_community_chat(self, message_id: int) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT c.*,
                           r.username AS reply_username,
                           r.role AS reply_role,
                           r.content AS reply_content,
                           r.msg_type AS reply_msg_type
                    FROM community_chats c
                    LEFT JOIN community_chats r ON c.reply_to_id = r.id
                    WHERE c.id = %s
                    """,
                    (int(message_id),),
                )
                row = cur.fetchone()
                if not row:
                    return None
                data = dict(row)
                if "created_at" in data:
                    data["created_at"] = _format_ts(data["created_at"]) or ""
                reply_data = None
                if data.get("reply_to_id") and data.get("reply_username"):
                    reply_data = {
                        "id": data["reply_to_id"],
                        "username": data["reply_username"],
                        "role": data["reply_role"],
                        "content": data["reply_content"],
                        "msg_type": data["reply_msg_type"],
                    }
                data["reply_to"] = reply_data
                return data

    def list_community_chats(self, limit: int = 100, before_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Retrieve chats using Keyset cursor pagination (before_id) for O(1) performance."""
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                if before_id:
                    cur.execute(
                        """
                        SELECT c.*,
                               r.username AS reply_username,
                               r.role AS reply_role,
                               r.content AS reply_content,
                               r.msg_type AS reply_msg_type
                        FROM community_chats c
                        LEFT JOIN community_chats r ON c.reply_to_id = r.id
                        WHERE c.id < %s
                        ORDER BY c.id DESC
                        LIMIT %s
                        """,
                        (int(before_id), limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT c.*,
                               r.username AS reply_username,
                               r.role AS reply_role,
                               r.content AS reply_content,
                               r.msg_type AS reply_msg_type
                        FROM community_chats c
                        LEFT JOIN community_chats r ON c.reply_to_id = r.id
                        ORDER BY c.id DESC
                        LIMIT %s
                        """,
                        (limit,),
                    )
                rows = cur.fetchall()

        messages = []
        for r in rows:
            data = dict(r)
            if "created_at" in data:
                data["created_at"] = _format_ts(data["created_at"]) or ""
            reply_data = None
            if data.get("reply_to_id") and data.get("reply_username"):
                reply_data = {
                    "id": data["reply_to_id"],
                    "username": data["reply_username"],
                    "role": data["reply_role"],
                    "content": data["reply_content"],
                    "msg_type": data["reply_msg_type"],
                }
            data["reply_to"] = reply_data
            messages.append(data)

        messages.reverse()
        return messages

    def delete_community_chat(self, message_id: int, user_id: int, is_admin: bool = False) -> bool:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT user_id FROM community_chats WHERE id = %s", (int(message_id),))
                msg = cur.fetchone()
                if not msg:
                    return False
                if not is_admin and msg["user_id"] != user_id:
                    return False
                cur.execute("DELETE FROM community_chats WHERE id = %s", (int(message_id),))
                cur.execute("SELECT pg_notify('community_chat', %s)", (json.dumps({"delete_id": message_id}),))
            conn.commit()
        return True

    def get_unread_chat_count(self, user_id: int) -> int:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*) as cnt
                    FROM community_chats
                    WHERE id > (
                        SELECT COALESCE(last_read_message_id, 0)
                        FROM user_chat_read_state
                        WHERE user_id = %s
                    ) AND user_id != %s
                    """,
                    (int(user_id), int(user_id)),
                )
                row = cur.fetchone()
                return int(row["cnt"]) if row else 0

    def mark_chat_read(self, user_id: int, last_message_id: Optional[int] = None) -> None:
        now = utc_now()
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                if last_message_id is None:
                    cur.execute("SELECT MAX(id) as max_id FROM community_chats")
                    max_row = cur.fetchone()
                    last_message_id = max_row["max_id"] if (max_row and max_row.get("max_id")) else 0
                cur.execute(
                    """
                    INSERT INTO user_chat_read_state (user_id, last_read_message_id, updated_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT(user_id) DO UPDATE SET
                        last_read_message_id = GREATEST(user_chat_read_state.last_read_message_id, EXCLUDED.last_read_message_id),
                        updated_at = EXCLUDED.updated_at
                    """,
                    (int(user_id), int(last_message_id or 0), now),
                )
            conn.commit()
