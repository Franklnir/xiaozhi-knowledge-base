"""Conversation history, activity, and preferences for SQLiteStore."""
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from xiaozhi.core.utils import (
    utc_now,
)

logger = logging.getLogger("xiaozhi.sqlite")


class SQLiteConversationMixin:
    def add_chat_history(
        self,
        owner_id: int,
        *,
        source: str = "mcp_tool",
        tool_name: str,
        user_message: str = "",
        xiaozhi_answer: str = "",
        request_payload: Any = None,
        response_payload: Any = None,
        token_hash: str = "",
        slot_number: int = 1,
        device_mac: str = "",
        request_id: str = "",
    ) -> Dict[str, Any]:
        conn = self._get_conn()
        req_json = json.dumps(request_payload, default=str) if request_payload is not None else None
        res_json = json.dumps(response_payload, default=str) if response_payload is not None else None
        slot_num = int(slot_number or 1)
        clean_mac = (device_mac or "").strip().upper()
        clean_req_id = (request_id or "").strip()
        now = utc_now()
        cur = conn.execute(
            """INSERT INTO chat_history (owner_id, token_hash, source, tool_name, user_message, xiaozhi_answer, request_payload, response_payload, slot_number, device_mac, request_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (owner_id, token_hash or None, source, tool_name, user_message, xiaozhi_answer,
             req_json, res_json, slot_num, clean_mac, clean_req_id, now)
        )
        conn.commit()
        inserted_id = cur.lastrowid or 0
        record = {
            "id": inserted_id,
            "owner_id": int(owner_id),
            "token_hash": token_hash or "",
            "source": source,
            "tool_name": tool_name,
            "user_message": user_message,
            "xiaozhi_answer": xiaozhi_answer,
            "request_payload": req_json,
            "response_payload": res_json,
            "slot_number": slot_num,
            "device_mac": clean_mac,
            "request_id": clean_req_id,
            "created_at": now,
        }
        try:
            from xiaozhi.services.sse_service import broadcast_chat_history
            broadcast_chat_history(owner_id, record, event_type="new_chat")
        except Exception:
            pass
        return record

    def upsert_chat_transcript(
        self,
        owner_id: int,
        *,
        tool_name: str,
        user_message: str = "",
        xiaozhi_answer: str = "",
        payload: Any = None,
        response_payload: Any = None,
        token_hash: str = "",
        slot_number: int = 1,
        device_mac: str = "",
        request_id: str = "",
    ) -> Dict[str, Any]:
        user_message = str(user_message or "").strip()
        xiaozhi_answer = str(xiaozhi_answer or "").strip()
        res_json = json.dumps(response_payload, default=str) if response_payload is not None else None
        req_json = json.dumps(payload, default=str) if payload is not None else None
        slot_num = int(slot_number or 1)
        clean_mac = (device_mac or "").strip().upper()
        clean_req_id = (request_id or "").strip()

        if xiaozhi_answer and not user_message:
            conn = self._get_conn()
            pending = None
            if clean_req_id:
                pending = conn.execute(
                    """SELECT id, user_message, request_payload, created_at
                       FROM chat_history
                       WHERE owner_id = ? AND request_id = ? AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                       ORDER BY id DESC LIMIT 1""",
                    (owner_id, clean_req_id)
                ).fetchone()
            if not pending:
                if slot_num == 1:
                    pending = conn.execute(
                        """SELECT id, user_message, request_payload, created_at
                           FROM chat_history
                           WHERE owner_id = ? AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0) AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                           ORDER BY id DESC LIMIT 1""",
                        (owner_id,)
                    ).fetchone()
                else:
                    pending = conn.execute(
                        """SELECT id, user_message, request_payload, created_at
                           FROM chat_history
                           WHERE owner_id = ? AND slot_number = ? AND (xiaozhi_answer IS NULL OR xiaozhi_answer = '')
                           ORDER BY id DESC LIMIT 1""",
                        (owner_id, slot_num)
                    ).fetchone()
            if pending:
                p_id = pending["id"]
                conn.execute(
                    """UPDATE chat_history
                       SET xiaozhi_answer = ?,
                           response_payload = COALESCE(?, response_payload),
                           token_hash = COALESCE(?, token_hash),
                           slot_number = ?,
                           device_mac = CASE WHEN ? != '' THEN ? ELSE device_mac END,
                           request_id = CASE WHEN ? != '' THEN ? ELSE request_id END
                       WHERE id = ?""",
                    (xiaozhi_answer, res_json, token_hash or None, slot_num, clean_mac, clean_mac, clean_req_id, clean_req_id, p_id)
                )
                conn.commit()
                updated_row = conn.execute("SELECT * FROM chat_history WHERE id = ?", (p_id,)).fetchone()
                if updated_row:
                    rec = dict(updated_row)
                    try:
                        from xiaozhi.services.sse_service import broadcast_chat_history
                        broadcast_chat_history(owner_id, rec, event_type="update_chat")
                    except Exception:
                        pass
                    return rec

        return self.add_chat_history(
            owner_id,
            source="chat_transcript",
            tool_name=tool_name,
            user_message=user_message,
            xiaozhi_answer=xiaozhi_answer,
            request_payload=payload,
            response_payload=response_payload,
            token_hash=token_hash,
            slot_number=slot_num,
            device_mac=clean_mac,
            request_id=clean_req_id,
        )

    def list_chat_history(
        self,
        owner_id: int,
        query: str = "",
        limit: int = 100,
        token_hash: str = "",
        semantic: bool = False,
        date: str = "",
        offset: int = 0,
        tool_name: str = "",
        slot_number: Optional[int] = None,
        device_mac: str = "",
        strict_slot: bool = False,
    ) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]

        if date:
            sql += " AND DATE(created_at) = ?"
            params.append(date)

        if slot_number is not None:
            if strict_slot:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
            elif int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)

        if tool_name:
            sql += " AND tool_name = ?"
            params.append(tool_name)

        if device_mac:
            sql += " AND UPPER(device_mac) = ?"
            params.append(device_mac.strip().upper())

        # If semantic search is requested and query is provided, fetch a broader window and rank semantically
        if semantic and query.strip():
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(max(limit * 20, 250))
            rows = conn.execute(sql, params).fetchall()
            records = [dict(row) for row in rows]
            try:
                from xiaozhi.services.semantic_memory_service import rank_chat_history_semantically
                return rank_chat_history_semantically(query.strip(), records, top_k=limit)
            except Exception as e:
                logger.warning("Fallback semantic search to standard filter: %s", e)

        if query:
            sql += " AND (user_message LIKE ? OR xiaozhi_answer LIKE ?)"
            params.extend([f"%{query}%", f"%{query}%"])
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def chat_history_dates(self, owner_id: int, token_hash: str = "", slot_number: Optional[int] = None) -> List[Dict[str, Any]]:
        """Ambil daftar tanggal yang punya chat, dengan jumlah per hari."""
        conn = self._get_conn()
        sql = "SELECT DATE(created_at) as date, COUNT(*) as count FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if slot_number is not None:
            if int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)
        sql += " GROUP BY DATE(created_at) ORDER BY DATE(created_at) DESC LIMIT 60"
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def chat_history_stats(self, owner_id: int, token_hash: str = "", date: str = "", slot_number: Optional[int] = None) -> Dict[str, Any]:
        conn = self._get_conn()
        sql = "SELECT COUNT(*) as total FROM chat_history WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if date:
            sql += " AND DATE(created_at) = ?"
            params.append(date)
        if slot_number is not None:
            if int(slot_number) == 1:
                sql += " AND (slot_number = 1 OR slot_number IS NULL OR slot_number = 0)"
            else:
                sql += " AND slot_number = ?"
                params.append(int(slot_number))
        elif token_hash:
            sql += " AND (token_hash = ? OR token_hash = '' OR token_hash IS NULL)"
            params.append(token_hash)
        row = conn.execute(sql, params).fetchone()
        return {"total": row["total"] if row else 0}

    def clear_chat_history(self, owner_id: int, slot_number: Optional[int] = None) -> int:
        conn = self._get_conn()
        if slot_number is None:
            cursor = conn.execute("DELETE FROM chat_history WHERE owner_id = ?", (owner_id,))
        else:
            cursor = conn.execute(
                "DELETE FROM chat_history WHERE owner_id = ? AND slot_number = ?",
                (owner_id, int(slot_number)),
            )
        conn.commit()
        return cursor.rowcount

    def get_chat_history_item(self, chat_id: int, owner_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM chat_history WHERE id = ?"
        params: List[Any] = [int(chat_id)]
        if owner_id is not None:
            sql += " AND owner_id = ?"
            params.append(int(owner_id))
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def find_chat_compaction_candidates(
        self,
        older_than_days: int = 7,
        min_size_bytes: int = 2048,
        limit: int = 50,
        owner_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = '''
            SELECT id, owner_id, slot_number, tool_name, request_payload, response_payload, created_at
            FROM chat_history
            WHERE created_at <= datetime('now', '-' || ? || ' days')
              AND (
                (length(COALESCE(request_payload, '')) >= ? AND request_payload NOT LIKE '%"_archived": true%')
                OR
                (length(COALESCE(response_payload, '')) >= ? AND response_payload NOT LIKE '%"_archived": true%')
              )
        '''
        params: List[Any] = [int(older_than_days), int(min_size_bytes), int(min_size_bytes)]
        if owner_id is not None:
            sql += " AND owner_id = ?"
            params.append(int(owner_id))
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def update_chat_payloads(
        self,
        chat_id: int,
        owner_id: int,
        request_payload: Optional[Any] = None,
        response_payload: Optional[Any] = None,
    ) -> bool:
        conn = self._get_conn()
        updates = []
        params: List[Any] = []
        if request_payload is not None:
            updates.append("request_payload = ?")
            params.append(json.dumps(request_payload, default=str) if not isinstance(request_payload, str) else request_payload)
        if response_payload is not None:
            updates.append("response_payload = ?")
            params.append(json.dumps(response_payload, default=str) if not isinstance(response_payload, str) else response_payload)
        if not updates:
            return False
        params.extend([int(chat_id), int(owner_id)])
        sql = f"UPDATE chat_history SET {', '.join(updates)} WHERE id = ? AND owner_id = ?"
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0

    def delete_chat_history_item(self, owner_id: int, chat_id: int) -> bool:
        conn = self._get_conn()
        cursor = conn.execute("DELETE FROM chat_history WHERE id = ? AND owner_id = ?", (chat_id, owner_id))
        conn.commit()
        return cursor.rowcount > 0

    def get_today_users_activity(self, today_date: str = "") -> Dict[int, Dict[str, Any]]:
        """Ambil ringkasan aktivitas user hari ini (stream youtube, mcp tools yang terpanggil)."""
        if not today_date:
            from datetime import datetime, timezone, timedelta
            wib = timezone(timedelta(hours=7))
            today_date = datetime.now(wib).strftime("%Y-%m-%d")
        conn = self._get_conn()
        activity: Dict[int, Dict[str, Any]] = {}

        # 1. Chat history
        sql_chat = """
            SELECT owner_id, tool_name, source, user_message, xiaozhi_answer, created_at
            FROM chat_history
            WHERE (DATE(created_at) = ? OR created_at LIKE ?)
            ORDER BY id DESC
        """
        rows = conn.execute(sql_chat, (today_date, f"{today_date}%")).fetchall()
        for r in rows:
            uid = int(r["owner_id"]) if r["owner_id"] is not None else 0
            if not uid:
                continue
            if uid not in activity:
                activity[uid] = {
                    "tools_count": 0,
                    "youtube_count": 0,
                    "tools_list": [],
                    "last_tool": "",
                    "last_song": "",
                    "last_activity_time": "",
                    "last_activity_raw": "",
                    "last_message_preview": "",
                }
            tname = str(r["tool_name"] or "").strip()
            source = str(r["source"] or "").strip()
            is_yt = ("youtube" in tname.lower()) or ("youtube" in source.lower()) or ("audio" in tname.lower()) or ("playlist" in tname.lower())
            if is_yt:
                activity[uid]["youtube_count"] += 1
            if tname:
                activity[uid]["tools_count"] += 1
                if tname not in activity[uid]["tools_list"]:
                    activity[uid]["tools_list"].append(tname)
            if not activity[uid]["last_tool"] and tname:
                activity[uid]["last_tool"] = tname
            raw_time = str(r["created_at"] or "")
            if raw_time and raw_time > activity[uid].get("last_activity_raw", ""):
                activity[uid]["last_activity_raw"] = raw_time
                activity[uid]["last_activity_time"] = raw_time[11:16] if len(raw_time) >= 16 else raw_time
            if not activity[uid]["last_message_preview"]:
                msg = str(r["user_message"] or r["xiaozhi_answer"] or "")
                if msg:
                    activity[uid]["last_message_preview"] = msg[:60]

        # 2. Audio queue
        try:
            sql_audio = """
                SELECT owner_id, title, video_id, status, created_at
                FROM audio_queue
                WHERE (DATE(created_at) = ? OR created_at LIKE ?)
                ORDER BY id DESC
            """
            audio_rows = conn.execute(sql_audio, (today_date, f"{today_date}%")).fetchall()
            for a in audio_rows:
                uid = int(a["owner_id"]) if a["owner_id"] is not None else 0
                if not uid:
                    continue
                if uid not in activity:
                    activity[uid] = {
                        "tools_count": 0,
                        "youtube_count": 0,
                        "tools_list": [],
                        "last_tool": "",
                        "last_song": "",
                        "last_activity_time": "",
                        "last_activity_raw": "",
                        "last_message_preview": "",
                    }
                activity[uid]["youtube_count"] += 1
                if not activity[uid]["last_song"] and a["title"]:
                    activity[uid]["last_song"] = str(a["title"])
                raw_time = str(a["created_at"] or "")
                if raw_time and raw_time > activity[uid].get("last_activity_raw", ""):
                    activity[uid]["last_activity_raw"] = raw_time
                    activity[uid]["last_activity_time"] = raw_time[11:16] if len(raw_time) >= 16 else raw_time
        except Exception:
            pass

        return activity

    def get_daily_activity_monitor(
        self,
        target_date: str = "",
        owner_id: Optional[int] = None,
        activity_type: str = "all",
        search_query: str = "",
        limit: int = 500,
        status_filter: str = "all",
        range_filter: str = "1d",
        tool_filter: str = "",
    ) -> Dict[str, Any]:
        """Ambil detail aktivitas per hari atau rentang 7 hari (panggilan tool lengkap status sukses/gagal, ranking tools 1 minggu, lagu youtube) di SQLite."""
        import re
        import json
        from datetime import datetime, timezone, timedelta

        wib = timezone(timedelta(hours=7))
        now_wib = datetime.now(wib)
        if not target_date or not re.match(r"^\d{4}-\d{2}-\d{2}$", str(target_date).strip()):
            target_date = now_wib.strftime("%Y-%m-%d")
        else:
            target_date = str(target_date).strip()

        is_7d_range = str(range_filter).strip().lower() in ["7d", "week", "seminggu", "7_days"]
        search_clean = str(search_query or "").strip()
        search_pattern = f"%{search_clean}%" if search_clean else ""

        def _parse_tool_action_status(response_payload: Any, xiaozhi_answer: str = "") -> Tuple[str, str, str]:
            resp_obj = None
            if isinstance(response_payload, dict):
                resp_obj = response_payload
            elif isinstance(response_payload, str) and response_payload.strip():
                try:
                    resp_obj = json.loads(response_payload)
                except Exception:
                    resp_obj = None

            if isinstance(resp_obj, dict):
                if resp_obj.get("is_error") is True:
                    err = str(resp_obj.get("error") or resp_obj.get("message") or resp_obj.get("detail") or "Eksekusi tool error")
                    return "failed", "GAGAL", err
                if resp_obj.get("success") is False:
                    err = str(resp_obj.get("message") or resp_obj.get("error") or resp_obj.get("detail") or "Eksekusi tool gagal")
                    return "failed", "GAGAL", err
                if str(resp_obj.get("status", "")).lower() in ["error", "failed", "gagal"]:
                    err = str(resp_obj.get("message") or resp_obj.get("error") or resp_obj.get("detail") or "Status failed")
                    return "failed", "GAGAL", err
                if resp_obj.get("error"):
                    return "failed", "GAGAL", str(resp_obj.get("error"))
                return "success", "BERHASIL", ""

            ans_check = str(xiaozhi_answer or "").lower()
            if any(k in ans_check for k in ["gagal", "terjadi kesalahan saat", "belum ada koneksi xiaozhi", "error:"]):
                return "failed", "GAGAL", str(xiaozhi_answer)[:140]

            return "success", "BERHASIL", ""

        def _normalize_music_status(raw_status: str) -> Tuple[str, str, str]:
            s = str(raw_status or "pending").strip().lower()
            if s in ["error", "failed"]:
                return "failed", "GAGAL", "Audio stream gagal diputar / error stream"
            elif s in ["playing", "memutar"]:
                return "playing", "MEMUTAR", "Sedang diputar ke perangkat speaker"
            elif s in ["done", "played", "completed", "selesai"]:
                return "completed", "SELESAI", "Lagu selesai diputar"
            elif s in ["stopped", "berhenti"]:
                return "stopped", "BERHENTI", "Pemutaran dihentikan pengguna"
            elif s in ["cancelled", "dibatalkan"]:
                return "cancelled", "DIBATALKAN", "Antrean lagu dibatalkan"
            else:
                return "pending", "ANTREAN", "Dalam antrean pemutaran"

        conn = self._get_conn()

        # 1. Users map
        user_rows = conn.execute("SELECT id, username, google_email, role FROM users;").fetchall()
        users_map = {int(r["id"]): dict(r) for r in user_rows}

        # 2. Devices map
        dev_rows = conn.execute("SELECT owner_id, device_id, device_name, device_type FROM registered_devices;").fetchall()
        device_map: Dict[Any, str] = {}
        user_devices_map: Dict[int, List[str]] = {}
        for d in dev_rows:
            uid = int(d["owner_id"]) if d["owner_id"] is not None else None
            mac = str(d["device_id"] or "").strip().upper()
            name = d["device_name"] or d["device_type"] or mac
            if uid is not None:
                device_map[(uid, mac)] = name
                if uid not in user_devices_map:
                    user_devices_map[uid] = []
                display_dev = f"{name} ({mac})" if mac and mac not in name else name
                if display_dev not in user_devices_map[uid]:
                    user_devices_map[uid].append(display_dev)
            if mac:
                device_map[mac] = name

        # 3. Audio queue query
        if is_7d_range:
            audio_sql = """
                SELECT aq.id, aq.owner_id, aq.title, aq.video_id, aq.video_url, aq.stream_url, aq.status,
                       aq.created_at as time_wib, strftime('%s', aq.created_at) as epoch
                FROM audio_queue aq
                WHERE ((DATE(aq.created_at) >= DATE(?, '-6 days') AND DATE(aq.created_at) <= DATE(?))
                    OR (DATE(datetime(aq.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(aq.created_at, '+7 hours')) <= DATE(?)))
            """
            audio_params: List[Any] = [target_date, target_date, target_date, target_date]
        else:
            audio_sql = """
                SELECT aq.id, aq.owner_id, aq.title, aq.video_id, aq.video_url, aq.stream_url, aq.status,
                       aq.created_at as time_wib, strftime('%s', aq.created_at) as epoch
                FROM audio_queue aq
                WHERE (DATE(aq.created_at) = ? OR DATE(datetime(aq.created_at, '+7 hours')) = ? OR aq.created_at LIKE ?)
            """
            audio_params = [target_date, target_date, f"{target_date}%"]

        if owner_id:
            audio_sql += " AND aq.owner_id = ?"
            audio_params.append(int(owner_id))
        if search_clean:
            audio_sql += " AND (aq.title LIKE ? OR aq.video_id LIKE ?)"
            audio_params.extend([search_pattern, search_pattern])
        audio_sql += " ORDER BY aq.id DESC LIMIT ?"
        audio_params.append(int(limit))

        raw_audio_rows = [dict(r) for r in conn.execute(audio_sql, tuple(audio_params)).fetchall()]

        # 4. Chat history tool calls query
        if is_7d_range:
            chat_sql = """
                SELECT ch.id, ch.owner_id, ch.device_mac, ch.tool_name, ch.source,
                       ch.user_message, ch.xiaozhi_answer, ch.request_payload, ch.response_payload,
                       ch.created_at as time_wib, strftime('%s', ch.created_at) as epoch
                FROM chat_history ch
                WHERE ((DATE(ch.created_at) >= DATE(?, '-6 days') AND DATE(ch.created_at) <= DATE(?))
                    OR (DATE(datetime(ch.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(ch.created_at, '+7 hours')) <= DATE(?)))
                  AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
            """
            chat_params: List[Any] = [target_date, target_date, target_date, target_date]
        else:
            chat_sql = """
                SELECT ch.id, ch.owner_id, ch.device_mac, ch.tool_name, ch.source,
                       ch.user_message, ch.xiaozhi_answer, ch.request_payload, ch.response_payload,
                       ch.created_at as time_wib, strftime('%s', ch.created_at) as epoch
                FROM chat_history ch
                WHERE (DATE(ch.created_at) = ? OR DATE(datetime(ch.created_at, '+7 hours')) = ? OR ch.created_at LIKE ?)
                  AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
            """
            chat_params = [target_date, target_date, f"{target_date}%"]

        if owner_id:
            chat_sql += " AND ch.owner_id = ?"
            chat_params.append(int(owner_id))
        if search_clean:
            chat_sql += " AND (ch.user_message LIKE ? OR ch.tool_name LIKE ? OR ch.xiaozhi_answer LIKE ?)"
            chat_params.extend([search_pattern, search_pattern, search_pattern])
        chat_sql += " ORDER BY ch.id DESC LIMIT ?"
        chat_params.append(int(limit))

        raw_chat_rows = [dict(r) for r in conn.execute(chat_sql, tuple(chat_params)).fetchall()]

        # 5. Query urutan tools terbanyak dipanggil selama 7 hari terakhir (1 Minggu)
        weekly_sql = """
            SELECT ch.tool_name, ch.response_payload, ch.xiaozhi_answer, ch.created_at as time_wib
            FROM chat_history ch
            WHERE ((DATE(ch.created_at) >= DATE(?, '-6 days') AND DATE(ch.created_at) <= DATE(?))
                OR (DATE(datetime(ch.created_at, '+7 hours')) >= DATE(?, '-6 days') AND DATE(datetime(ch.created_at, '+7 hours')) <= DATE(?)))
              AND ((ch.tool_name IS NOT NULL AND ch.tool_name != '') OR ch.source = 'mcp')
        """
        weekly_params: List[Any] = [target_date, target_date, target_date, target_date]
        if owner_id:
            weekly_sql += " AND ch.owner_id = ?"
            weekly_params.append(int(owner_id))
        weekly_sql += " ORDER BY ch.id DESC LIMIT 2000"

        raw_weekly_rows = [dict(r) for r in conn.execute(weekly_sql, tuple(weekly_params)).fetchall()]

        # Format audio items dengan status lengkap
        music_items: List[Dict[str, Any]] = []
        for a in raw_audio_rows:
            uid = int(a["owner_id"]) if a.get("owner_id") is not None else 0
            u = users_map.get(uid, {})
            stream_url = str(a.get("stream_url") or "")
            mac_match = re.search(r"[?&]mac=([0-9a-fA-F:_-]+)", stream_url)
            mac_str = mac_match.group(1).upper() if mac_match else ""
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")

            m_status, m_label, m_reason = _normalize_music_status(a.get("status"))

            music_items.append({
                "id": f"music_{a['id']}",
                "raw_id": a["id"],
                "category": "music",
                "type": "music_stream",
                "type_label": "Pemutaran Lagu",
                "badge_color": "emerald",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "title": a.get("title") or "Lagu Tanpa Judul",
                "video_id": a.get("video_id") or "",
                "video_url": a.get("video_url") or (f"https://www.youtube.com/watch?v={a['video_id']}" if a.get("video_id") else ""),
                "thumbnail_url": f"https://img.youtube.com/vi/{a['video_id']}/mqdefault.jpg" if a.get("video_id") else "",
                "stream_url": stream_url,
                "status": m_status,
                "status_label": m_label,
                "status_reason": m_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": str(a.get("time_wib") or ""),
                "time_short": str(a.get("time_wib") or "")[11:19],
                "epoch": float(a.get("epoch") or 0),
            })

        # Format tool items dengan status eksekusi lengkap (termasuk gagal/error)
        tool_items: List[Dict[str, Any]] = []
        for c in raw_chat_rows:
            uid = int(c["owner_id"]) if c.get("owner_id") is not None else 0
            u = users_map.get(uid, {})
            tname = str(c.get("tool_name") or "").strip()
            mac_str = str(c.get("device_mac") or "").strip().upper()
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")
            is_music_tool = any(m in tname.lower() for m in ["youtube", "playlist", "audio", "music", "playback"])

            t_status, t_label, t_reason = _parse_tool_action_status(c.get("response_payload"), c.get("xiaozhi_answer"))

            tool_items.append({
                "id": f"tool_{c['id']}",
                "raw_id": c["id"],
                "category": "tool",
                "type": "music_tool" if is_music_tool else "tool_call",
                "type_label": f"Tool: {tname}" if tname else "MCP Tool",
                "badge_color": "sky" if is_music_tool else "amber",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "tool_name": tname,
                "source": c.get("source") or "mcp",
                "user_message": c.get("user_message") or "",
                "xiaozhi_answer": c.get("xiaozhi_answer") or "",
                "status": t_status,
                "status_label": t_label,
                "status_reason": t_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": str(c.get("time_wib") or ""),
                "time_short": str(c.get("time_wib") or "")[11:19],
                "epoch": float(c.get("epoch") or 0),
            })

        # Proses Agregasi Peringkat Tools Terbanyak Dipanggil Selama 7 Hari (1 Minggu)
        weekly_tools_map: Dict[str, Dict[str, Any]] = {}
        total_weekly_calls = 0
        for r in raw_weekly_rows:
            tname = str(r.get("tool_name") or "mcp_tool").strip()
            if not tname:
                tname = "mcp_tool"
            total_weekly_calls += 1
            if tname not in weekly_tools_map:
                weekly_tools_map[tname] = {
                    "tool_name": tname,
                    "total_calls": 0,
                    "success_count": 0,
                    "failed_count": 0,
                    "success_calls": 0,
                    "failed_calls": 0,
                    "last_called_time": str(r.get("time_wib") or "")[11:19],
                    "last_called_full": str(r.get("time_wib") or ""),
                }
            entry = weekly_tools_map[tname]
            entry["total_calls"] += 1
            w_status, _, _ = _parse_tool_action_status(r.get("response_payload"), r.get("xiaozhi_answer"))
            if w_status == "failed":
                entry["failed_count"] += 1
                entry["failed_calls"] += 1
            else:
                entry["success_count"] += 1
                entry["success_calls"] += 1

        weekly_tools_ranking = list(weekly_tools_map.values())
        weekly_tools_ranking.sort(key=lambda x: x["total_calls"], reverse=True)
        max_calls = weekly_tools_ranking[0]["total_calls"] if weekly_tools_ranking else 1
        for idx, item in enumerate(weekly_tools_ranking, 1):
            item["rank"] = idx
            item["percentage"] = round((item["total_calls"] / max_calls * 100), 1) if max_calls > 0 else 100.0

        # Unified timeline
        if activity_type == "music":
            timeline = list(music_items)
        elif activity_type == "tools":
            timeline = list(tool_items)
        else:
            timeline = music_items + tool_items
            timeline.sort(key=lambda x: x["epoch"], reverse=True)

        # Hitung statistik sebelum filter status/tool agar counter metrik akurat
        total_activities_all = len(timeline)
        total_success_all = sum(1 for x in timeline if x.get("status") in ["success", "completed"])
        total_failed_all = sum(1 for x in timeline if x.get("status") in ["failed", "error"])

        # Filter Tool Spesifik jika ada tool_filter
        if tool_filter:
            tf_clean = str(tool_filter).strip().lower()
            timeline = [x for x in timeline if x.get("category") == "tool" and tf_clean in str(x.get("tool_name", "")).lower()]

        # Filter Status (all, failed, success, active)
        sf_clean = str(status_filter or "all").strip().lower()
        if sf_clean in ["failed", "gagal", "error"]:
            timeline = [x for x in timeline if x.get("status") in ["failed", "error"]]
        elif sf_clean in ["success", "berhasil", "selesai", "completed"]:
            timeline = [x for x in timeline if x.get("status") in ["success", "completed"]]
        elif sf_clean in ["active", "aktif", "playing", "pending"]:
            timeline = [x for x in timeline if x.get("status") in ["playing", "pending"]]

        user_stats_dict: Dict[int, Dict[str, Any]] = {}
        tool_popularity: Dict[str, int] = {}
        song_popularity: Dict[str, int] = {}

        for m in music_items:
            uid = m["owner_id"]
            if uid not in user_stats_dict:
                user_stats_dict[uid] = {
                    "owner_id": uid,
                    "username": m["username"],
                    "email": m["email"],
                    "music_count": 0,
                    "tools_count": 0,
                    "failed_count": 0,
                    "total_events": 0,
                    "devices": list(user_devices_map.get(uid, [])),
                    "last_active_time": m["time_short"],
                    "last_epoch": m["epoch"],
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["music_count"] += 1
            st["total_events"] += 1
            if m.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            if m["epoch"] > st["last_epoch"]:
                st["last_epoch"] = m["epoch"]
                st["last_active_time"] = m["time_short"]
            if m["title"] not in st["recent_songs"] and len(st["recent_songs"]) < 5:
                st["recent_songs"].append(m["title"])
            if m["device_name"] and m["device_name"] != "-" and m["device_name"] not in st["devices"]:
                st["devices"].append(m["device_name"])

            song_popularity[m["title"]] = song_popularity.get(m["title"], 0) + 1

        for t in tool_items:
            uid = t["owner_id"]
            if uid not in user_stats_dict:
                user_stats_dict[uid] = {
                    "owner_id": uid,
                    "username": t["username"],
                    "email": t["email"],
                    "music_count": 0,
                    "tools_count": 0,
                    "failed_count": 0,
                    "total_events": 0,
                    "devices": list(user_devices_map.get(uid, [])),
                    "last_active_time": t["time_short"],
                    "last_epoch": t["epoch"],
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["tools_count"] += 1
            st["total_events"] += 1
            if t.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            if t["epoch"] > st["last_epoch"]:
                st["last_epoch"] = t["epoch"]
                st["last_active_time"] = t["time_short"]
            tname = t["tool_name"] or "mcp"
            st["tools_called"][tname] = st["tools_called"].get(tname, 0) + 1
            if t["device_name"] and t["device_name"] != "-" and t["device_name"] not in st["devices"]:
                st["devices"].append(t["device_name"])

            tool_popularity[tname] = tool_popularity.get(tname, 0) + 1

        user_summaries = list(user_stats_dict.values())
        user_summaries.sort(key=lambda u: u["total_events"], reverse=True)

        for u in user_summaries:
            u["top_tools"] = sorted(u["tools_called"].keys(), key=lambda k: u["tools_called"][k], reverse=True)[:4]

        popular_tools_list = [
            {"tool": k, "count": v}
            for k, v in sorted(tool_popularity.items(), key=lambda item: item[1], reverse=True)[:10]
        ]
        popular_songs_list = [
            {"song": k, "count": v}
            for k, v in sorted(song_popularity.items(), key=lambda item: item[1], reverse=True)[:10]
        ]

        formatted_date = target_date
        try:
            d_obj = datetime.strptime(target_date, "%Y-%m-%d")
            if is_7d_range:
                start_7d = (d_obj - timedelta(days=6)).strftime("%d %b")
                formatted_date = f"7 Hari ({start_7d} - {d_obj.strftime('%d %b %Y')})"
            else:
                formatted_date = d_obj.strftime("%d %b %Y")
        except Exception:
            pass

        return {
            "target_date": target_date,
            "target_date_formatted": formatted_date,
            "range_filter": range_filter,
            "status_filter": status_filter,
            "tool_filter": tool_filter,
            "totals": {
                "total_activities": len(timeline),
                "total_activities_all": total_activities_all,
                "total_music": len(music_items),
                "total_tools": len(tool_items),
                "total_success": total_success_all,
                "total_failed": total_failed_all,
                "active_users": len(user_summaries),
                "weekly_total_tool_calls": total_weekly_calls,
            },
            "user_summaries": user_summaries,
            "weekly_tools_ranking": weekly_tools_ranking,
            "timeline": timeline,
            "popular_tools": popular_tools_list,
            "popular_songs": popular_songs_list,
            "users_list": [
                {"id": u["id"], "username": u.get("username", f"user-{u['id']}")}
                for u in sorted(users_map.values(), key=lambda x: str(x.get("username", "")))
            ]
        }

    def save_user_preference(
        self,
        owner_id: int,
        category: str,
        preference_key: str,
        preference_value: str,
        confidence: float = 1.0
    ) -> Dict[str, Any]:
        conn = self._get_conn()
        now = utc_now()
        cat_clean = str(category or "informasi_pribadi").strip().lower()
        key_clean = str(preference_key or "").strip()
        val_clean = str(preference_value or "").strip()
        conf_val = max(0.1, min(float(confidence or 1.0), 1.0))

        conn.execute("""
            INSERT INTO user_persona (owner_id, category, preference_key, preference_value, confidence, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(owner_id, preference_key) DO UPDATE SET
                category=excluded.category,
                preference_value=excluded.preference_value,
                confidence=excluded.confidence,
                updated_at=excluded.updated_at
        """, (owner_id, cat_clean, key_clean, val_clean, conf_val, now, now))
        conn.commit()
        return {
            "success": True,
            "owner_id": owner_id,
            "category": cat_clean,
            "preference_key": key_clean,
            "preference_value": val_clean,
            "confidence": conf_val,
            "updated_at": now
        }

    def get_user_persona(self, owner_id: int, category: str = "") -> List[Dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM user_persona WHERE owner_id = ?"
        params: List[Any] = [owner_id]
        if category:
            sql += " AND category = ?"
            params.append(category.strip().lower())
        sql += " ORDER BY category ASC, updated_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def delete_user_preference(self, owner_id: int, preference_key: str) -> bool:
        conn = self._get_conn()
        cursor = conn.execute(
            "DELETE FROM user_persona WHERE owner_id = ? AND preference_key = ?",
            (owner_id, preference_key.strip())
        )
        conn.commit()
        return cursor.rowcount > 0

    def get_user_persona_analysis(self, owner_id: int, slot_number: Optional[int] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Runs RAG & Vector Semantic profiling on the user's chat history & stored personas.
        """
        from xiaozhi.services.semantic_memory_service import analyze_user_persona_from_chats
        try:
            cache_key = f"sqlite:{owner_id}:{slot_number or 0}"
            chats = self.list_chat_history(owner_id, limit=300, slot_number=slot_number)
            stored_personas = self.get_user_persona(owner_id)
            return analyze_user_persona_from_chats(chats, stored_personas, cache_key=cache_key, force_refresh=force_refresh)
        except Exception as e:
            logger.exception("Error analyzing user persona for owner %s: %s", owner_id, e)
            return {
                "total_chats_analyzed": 0,
                "confidence_level": "Data Awal",
                "personality": {
                    "primary_trait": "Ambivert Seimbang",
                    "introvert_percent": 50,
                    "extrovert_percent": 50,
                    "dominant": "ambivert",
                    "description": "Sedang mempelajari kepribadian Anda melalui percakapan."
                },
                "hobbies": [],
                "challenges": [],
                "activities": [],
                "preferences": []
            }
