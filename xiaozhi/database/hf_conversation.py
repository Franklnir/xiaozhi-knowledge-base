"""Conversation history, activity, and preferences for HFJsonStore."""
import logging
from typing import Any, Dict, List, Optional, Tuple


# Optional HuggingFace Hub imports
try:
    from huggingface_hub import HfApi, hf_hub_download
except ImportError:
    HfApi = None
    hf_hub_download = None

from xiaozhi.config import (
    CHAT_HISTORY_DEFAULT_LIMIT,
)
from xiaozhi.core.security import (
    history_matches_token,
    normalize_token_hash,
)
from xiaozhi.core.utils import (
    clean_text,
    clamp_text_bytes,
    format_size_mb,
    serialize_history_value,
    utc_now,
    utf8_size,
)

logger = logging.getLogger("xiaozhi.store")


class HFConversationMixin:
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
        **kwargs,
    ) -> None:
        user_message = clamp_text_bytes(user_message) if user_message else ""
        xiaozhi_answer = clamp_text_bytes(xiaozhi_answer) if xiaozhi_answer else ""
        token_hash = normalize_token_hash(token_hash)
        row = {
            "owner_id": int(owner_id),
            "token_hash": token_hash,
            "source": clean_text(source or "mcp_tool", max_len=40, min_len=2, field="Sumber riwayat"),
            "tool_name": clean_text(tool_name or "unknown", max_len=80, min_len=2, field="Nama tool"),
            "user_message": user_message,
            "xiaozhi_answer": xiaozhi_answer,
            "request_payload": serialize_history_value(request_payload),
            "response_payload": serialize_history_value(response_payload),
            "slot_number": int(slot_number or 1),
            "device_mac": (device_mac or "").strip().upper(),
            "request_id": (request_id or "").strip(),
            "created_at": utc_now(),
        }
        with self._lock:
            data = self._load()
            row["id"] = self._next_id(data, "chat_history")
            data["chat_history"].append(row)
            self._commit(data, "Add Xiaozhi chat history")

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
        **kwargs,
    ) -> None:
        user_message = clamp_text_bytes(user_message) if user_message else ""
        xiaozhi_answer = clamp_text_bytes(xiaozhi_answer) if xiaozhi_answer else ""
        token_hash = normalize_token_hash(token_hash)
        slot_num = int(slot_number or 1)
        clean_mac = (device_mac or "").strip().upper()
        clean_req_id = (request_id or "").strip()
        with self._lock:
            data = self._load()
            if xiaozhi_answer and not user_message:
                for item in reversed(data["chat_history"]):
                    item_slot = int(item.get("slot_number", 1) or 1)
                    slot_matches = (item_slot in (0, 1)) if slot_num == 1 else (item_slot == slot_num)
                    if (
                        int(item.get("owner_id", 0)) == int(owner_id)
                        and item.get("source") == "chat_transcript"
                        and slot_matches
                        and item.get("user_message")
                        and not item.get("xiaozhi_answer")
                    ):
                        item["xiaozhi_answer"] = xiaozhi_answer
                        if token_hash:
                            item["token_hash"] = token_hash
                        item["slot_number"] = slot_num
                        if clean_mac:
                            item["device_mac"] = clean_mac
                        if clean_req_id:
                            item["request_id"] = clean_req_id
                        item["response_payload"] = serialize_history_value(response_payload if response_payload is not None else payload)
                        self._commit(data, "Update Xiaozhi chat transcript")
                        return
            row = {
                "id": self._next_id(data, "chat_history"),
                "owner_id": int(owner_id),
                "token_hash": token_hash,
                "source": "chat_transcript",
                "tool_name": clean_text(tool_name or "xiaozhi_ws", max_len=80, min_len=2, field="Nama tool"),
                "user_message": user_message,
                "xiaozhi_answer": xiaozhi_answer,
                "request_payload": serialize_history_value(payload if user_message else {}),
                "response_payload": serialize_history_value(response_payload if response_payload is not None else (payload if xiaozhi_answer else {})),
                "slot_number": slot_num,
                "device_mac": clean_mac,
                "request_id": clean_req_id,
                "created_at": utc_now(),
            }
            data["chat_history"].append(row)
            self._commit(data, "Add Xiaozhi chat transcript")

    def list_chat_history(
        self,
        owner_id: int,
        query: str = "",
        limit: int = CHAT_HISTORY_DEFAULT_LIMIT,
        token_hash: str = "",
        semantic: bool = False,
        date: str = "",
        slot_number: Optional[int] = None,
        device_mac: str = "",
        **kwargs,
    ) -> List[Dict[str, Any]]:
        query = clean_text(query, max_len=120, field="Pencarian riwayat") if query else ""
        limit = max(1, min(int(limit or CHAT_HISTORY_DEFAULT_LIMIT), 300))
        token_hash = normalize_token_hash(token_hash)
        clean_mac = (device_mac or "").strip().upper()
        with self._lock:
            data = self._load()
            rows = []
            for item in data.get("chat_history", []):
                if int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                if slot_number is not None:
                    item_slot = int(item.get("slot_number", 1) or 1)
                    if kwargs.get("strict_slot"):
                        if item_slot != int(slot_number):
                            continue
                    elif int(slot_number) == 1:
                        if item_slot not in (0, 1):
                            continue
                    else:
                        if item_slot != int(slot_number):
                            continue
                elif token_hash:
                    if not history_matches_token(item, token_hash):
                        continue
                if clean_mac and item.get("device_mac", "").upper() != clean_mac:
                    continue
                rows.append(dict(item))

        if date:
            rows = [
                item for item in rows
                if (item.get("created_at", "") or "")[:10] == date
            ]

        if semantic and query.strip():
            try:
                from xiaozhi.services.semantic_memory_service import rank_chat_history_semantically
                ranked = rank_chat_history_semantically(query.strip(), rows, top_k=limit)
                for item in ranked:
                    item["token_hash"] = normalize_token_hash(item.get("token_hash", ""))
                    item["request_size_label"] = format_size_mb(utf8_size(item.get("request_payload", "")))
                    item["response_size_label"] = format_size_mb(utf8_size(item.get("response_payload", "")))
                return ranked
            except Exception as e:
                logger.warning("Fallback semantic search in store.py: %s", e)

        if query:
            term = query.lower()
            rows = [
                item
                for item in rows
                if term
                in " ".join(
                    [
                        item.get("tool_name", ""),
                        item.get("source", ""),
                        item.get("user_message", ""),
                        item.get("xiaozhi_answer", ""),
                        item.get("request_payload", ""),
                        item.get("response_payload", ""),
                    ]
                ).lower()
            ]
        rows = sorted(rows, key=lambda item: int(item.get("id", 0)), reverse=True)[:limit]
        for item in rows:
            item["token_hash"] = normalize_token_hash(item.get("token_hash", ""))
            item["request_size_label"] = format_size_mb(utf8_size(item.get("request_payload", "")))
            item["response_size_label"] = format_size_mb(utf8_size(item.get("response_payload", "")))
        return rows

    def chat_history_dates(self, owner_id: int, token_hash: str = "", slot_number: Optional[int] = None, **kwargs) -> List[Dict[str, Any]]:
        """Ambil daftar tanggal yang punya chat, dengan jumlah per hari."""
        token_hash = normalize_token_hash(token_hash)
        with self._lock:
            data = self._load()
            rows = []
            for item in data.get("chat_history", []):
                if int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                if slot_number is not None:
                    item_slot = int(item.get("slot_number", 1) or 1)
                    if int(slot_number) == 1:
                        if item_slot not in (0, 1):
                            continue
                    else:
                        if item_slot != int(slot_number):
                            continue
                elif token_hash:
                    if not history_matches_token(item, token_hash):
                        continue
                rows.append(item)
        date_counts: Dict[str, int] = {}
        for item in rows:
            d = (item.get("created_at", "") or "")[:10]
            if d:
                date_counts[d] = date_counts.get(d, 0) + 1
        return sorted(
            [{"date": d, "count": c} for d, c in date_counts.items()],
            key=lambda x: x["date"],
            reverse=True,
        )[:60]

    def chat_history_stats(self, owner_id: int, token_hash: str = "", date: str = "", slot_number: Optional[int] = None, **kwargs) -> Dict[str, int]:
        token_hash = normalize_token_hash(token_hash)
        with self._lock:
            data = self._load()
            rows = []
            for item in data.get("chat_history", []):
                if int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                if slot_number is not None:
                    item_slot = int(item.get("slot_number", 1) or 1)
                    if int(slot_number) == 1:
                        if item_slot not in (0, 1):
                            continue
                    else:
                        if item_slot != int(slot_number):
                            continue
                elif token_hash:
                    if not history_matches_token(item, token_hash):
                        continue
                rows.append(item)
        if date:
            rows = [item for item in rows if (item.get("created_at", "") or "")[:10] == date]
        return {
            "total": len(rows),
            "transcript": sum(1 for item in rows if item.get("source") == "chat_transcript"),
            "tool": sum(1 for item in rows if item.get("source") == "mcp_tool"),
        }

    def clear_chat_history(self, owner_id: int, slot_number: Optional[int] = None) -> int:
        with self._lock:
            data = self._load()
            before = len(data.get("chat_history", []))
            if slot_number is None:
                data["chat_history"] = [
                    item
                    for item in data.get("chat_history", [])
                    if int(item.get("owner_id", 0)) != int(owner_id)
                ]
            else:
                s_num = int(slot_number)
                data["chat_history"] = [
                    item
                    for item in data.get("chat_history", [])
                    if not (int(item.get("owner_id", 0)) == int(owner_id) and int(item.get("slot_number", 1)) == s_num)
                ]
            removed = before - len(data["chat_history"])
            if removed:
                self._commit(data, "Clear Xiaozhi chat history")
            return removed

    def get_chat_history_item(self, chat_id: int, owner_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            for item in data.get("chat_history", []):
                if int(item.get("id", 0)) == int(chat_id):
                    if owner_id is None or int(item.get("owner_id", 0)) == int(owner_id):
                        return dict(item)
            return None

    def find_chat_compaction_candidates(
        self,
        older_than_days: int = 7,
        min_size_bytes: int = 2048,
        limit: int = 50,
        owner_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        from datetime import datetime, timezone, timedelta
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        cutoff_iso = cutoff.isoformat()
        with self._lock:
            data = self._load()
            candidates = []
            for item in data.get("chat_history", []):
                if owner_id is not None and int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                c_at = str(item.get("created_at") or "")
                if c_at > cutoff_iso:
                    continue
                req_p = str(item.get("request_payload") or "")
                res_p = str(item.get("response_payload") or "")
                is_req_large = len(req_p) >= min_size_bytes and '"_archived": true' not in req_p
                is_res_large = len(res_p) >= min_size_bytes and '"_archived": true' not in res_p
                if is_req_large or is_res_large:
                    candidates.append(dict(item))
                    if len(candidates) >= limit:
                        break
            return candidates

    def update_chat_payloads(
        self,
        chat_id: int,
        owner_id: int,
        request_payload: Optional[Any] = None,
        response_payload: Optional[Any] = None,
    ) -> bool:
        with self._lock:
            data = self._load()
            found = False
            for item in data.get("chat_history", []):
                if int(item.get("id", 0)) == int(chat_id) and int(item.get("owner_id", 0)) == int(owner_id):
                    if request_payload is not None:
                        item["request_payload"] = request_payload
                    if response_payload is not None:
                        item["response_payload"] = response_payload
                    found = True
                    break
            if found:
                self._commit(data, f"Update payloads for chat {chat_id}")
            return found

    def delete_chat_history_item(self, owner_id: int, chat_id: int) -> bool:
        with self._lock:
            data = self._load()
            before = len(data.get("chat_history", []))
            data["chat_history"] = [
                item for item in data.get("chat_history", [])
                if not (int(item.get("owner_id", 0)) == int(owner_id) and int(item.get("id", 0)) == int(chat_id))
            ]
            removed = before - len(data["chat_history"])
            if removed:
                self._commit(data, "Delete chat history item")
            return removed > 0

    def get_today_users_activity(self, today_date: str = "") -> Dict[int, Dict[str, Any]]:
        """Ambil ringkasan aktivitas user hari ini (stream youtube, mcp tools yang terpanggil)."""
        if not today_date:
            from datetime import datetime, timezone, timedelta
            wib = timezone(timedelta(hours=7))
            today_date = datetime.now(wib).strftime("%Y-%m-%d")
        data = self._load()
        activity: Dict[int, Dict[str, Any]] = {}
        for r in data.get("chat_history", []):
            created_at = str(r.get("created_at", ""))
            if not (created_at.startswith(today_date)):
                continue
            uid = int(r.get("owner_id", 0))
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
            tname = str(r.get("tool_name") or "").strip()
            source = str(r.get("source") or "").strip()
            is_yt = ("youtube" in tname.lower()) or ("youtube" in source.lower()) or ("audio" in tname.lower()) or ("playlist" in tname.lower())
            if is_yt:
                activity[uid]["youtube_count"] += 1
            if tname:
                activity[uid]["tools_count"] += 1
                if tname not in activity[uid]["tools_list"]:
                    activity[uid]["tools_list"].append(tname)
            if not activity[uid]["last_tool"] and tname:
                activity[uid]["last_tool"] = tname
            if created_at and created_at > activity[uid].get("last_activity_raw", ""):
                activity[uid]["last_activity_raw"] = created_at
                activity[uid]["last_activity_time"] = created_at[11:16] if len(created_at) >= 16 else created_at
            if not activity[uid]["last_message_preview"]:
                msg = str(r.get("user_message") or r.get("xiaozhi_answer") or "")
                if msg:
                    activity[uid]["last_message_preview"] = msg[:60]

        for a in data.get("audio_queue", []):
            created_at = str(a.get("created_at") or "")
            if not (created_at.startswith(today_date)):
                continue
            uid = int(a.get("owner_id", 0))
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
            if not activity[uid]["last_song"] and a.get("title"):
                activity[uid]["last_song"] = str(a["title"])
            if created_at and created_at > activity[uid].get("last_activity_raw", ""):
                activity[uid]["last_activity_raw"] = created_at
                activity[uid]["last_activity_time"] = created_at[11:16] if len(created_at) >= 16 else created_at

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
        """Ambil detail aktivitas per hari atau rentang 7 hari (panggilan tool lengkap status sukses/gagal, ranking tools 1 minggu, lagu youtube) di Base Store."""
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
        target_dt = datetime.strptime(target_date, "%Y-%m-%d")
        seven_days_ago_str = (target_dt - timedelta(days=6)).strftime("%Y-%m-%d")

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

        data = self._load()
        users_map = {int(u["id"]): dict(u) for u in data.get("users", [])}
        device_map: Dict[Any, str] = {}
        user_devices_map: Dict[int, List[str]] = {}
        for d in data.get("registered_devices", []):
            uid = int(d["owner_id"]) if d.get("owner_id") is not None else None
            mac = str(d.get("device_id") or "").strip().upper()
            name = d.get("device_name") or d.get("device_type") or mac
            if uid is not None:
                device_map[(uid, mac)] = name
                if uid not in user_devices_map:
                    user_devices_map[uid] = []
                display_dev = f"{name} ({mac})" if mac and mac not in name else name
                if display_dev not in user_devices_map[uid]:
                    user_devices_map[uid].append(display_dev)
            if mac:
                device_map[mac] = name

        music_items: List[Dict[str, Any]] = []
        for a in data.get("audio_queue", []):
            created_at = str(a.get("created_at") or "")
            created_date = created_at[:10]
            if is_7d_range:
                if not (seven_days_ago_str <= created_date <= target_date):
                    continue
            else:
                if not created_at.startswith(target_date):
                    continue
            uid = int(a.get("owner_id") or 0)
            if owner_id and uid != int(owner_id):
                continue
            title = str(a.get("title") or "")
            vid = str(a.get("video_id") or "")
            if search_query and search_query.lower() not in title.lower() and search_query.lower() not in vid.lower():
                continue
            u = users_map.get(uid, {})
            stream_url = str(a.get("stream_url") or "")
            mac_match = re.search(r"[?&]mac=([0-9a-fA-F:_-]+)", stream_url)
            mac_str = mac_match.group(1).upper() if mac_match else ""
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")

            m_status, m_label, m_reason = _normalize_music_status(a.get("status"))

            music_items.append({
                "id": f"music_{a.get('id', 0)}",
                "raw_id": a.get("id", 0),
                "category": "music",
                "type": "music_stream",
                "type_label": "Pemutaran Lagu",
                "badge_color": "emerald",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "title": title or "Lagu Tanpa Judul",
                "video_id": vid,
                "video_url": a.get("video_url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""),
                "thumbnail_url": f"https://img.youtube.com/vi/{vid}/mqdefault.jpg" if vid else "",
                "stream_url": stream_url,
                "status": m_status,
                "status_label": m_label,
                "status_reason": m_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": created_at,
                "time_short": created_at[11:19] if len(created_at) >= 19 else created_at,
                "epoch": 0.0,
            })

        tool_items: List[Dict[str, Any]] = []
        for c in data.get("chat_history", []):
            created_at = str(c.get("created_at") or "")
            created_date = created_at[:10]
            if is_7d_range:
                if not (seven_days_ago_str <= created_date <= target_date):
                    continue
            else:
                if not created_at.startswith(target_date):
                    continue
            tname = str(c.get("tool_name") or "").strip()
            source = str(c.get("source") or "").strip()
            if not tname and source != "mcp":
                continue
            uid = int(c.get("owner_id") or 0)
            if owner_id and uid != int(owner_id):
                continue
            umsg = str(c.get("user_message") or "")
            ans = str(c.get("xiaozhi_answer") or "")
            if search_query and search_query.lower() not in umsg.lower() and search_query.lower() not in tname.lower() and search_query.lower() not in ans.lower():
                continue
            u = users_map.get(uid, {})
            mac_str = str(c.get("device_mac") or "").strip().upper()
            dev_name = device_map.get((uid, mac_str)) or device_map.get(mac_str) or (mac_str if mac_str else "-")
            is_music_tool = any(m in tname.lower() for m in ["youtube", "playlist", "audio", "music", "playback"])

            t_status, t_label, t_reason = _parse_tool_action_status(c.get("response_payload"), ans)

            tool_items.append({
                "id": f"tool_{c.get('id', 0)}",
                "raw_id": c.get("id", 0),
                "category": "tool",
                "type": "music_tool" if is_music_tool else "tool_call",
                "type_label": f"Tool: {tname}" if tname else "MCP Tool",
                "badge_color": "sky" if is_music_tool else "amber",
                "owner_id": uid,
                "username": u.get("username", f"user-{uid}"),
                "email": u.get("google_email", ""),
                "tool_name": tname,
                "source": source or "mcp",
                "user_message": umsg,
                "xiaozhi_answer": ans,
                "status": t_status,
                "status_label": t_label,
                "status_reason": t_reason,
                "device_mac": mac_str,
                "device_name": dev_name,
                "time_wib": created_at,
                "time_short": created_at[11:19] if len(created_at) >= 19 else created_at,
                "epoch": 0.0,
            })

        # Agregasi urutan tools 7 hari (1 Minggu)
        weekly_tools_map: Dict[str, Dict[str, Any]] = {}
        total_weekly_calls = 0
        for c in data.get("chat_history", []):
            created_at = str(c.get("created_at") or "")
            created_date = created_at[:10]
            if not (seven_days_ago_str <= created_date <= target_date):
                continue
            tname = str(c.get("tool_name") or "").strip()
            source = str(c.get("source") or "").strip()
            if not tname and source != "mcp":
                continue
            uid = int(c.get("owner_id") or 0)
            if owner_id and uid != int(owner_id):
                continue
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
                    "last_called_time": created_at[11:19] if len(created_at) >= 19 else created_at,
                    "last_called_full": created_at,
                }
            entry = weekly_tools_map[tname]
            entry["total_calls"] += 1
            w_status, _, _ = _parse_tool_action_status(c.get("response_payload"), c.get("xiaozhi_answer"))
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

        if activity_type == "music":
            timeline = list(music_items)
        elif activity_type == "tools":
            timeline = list(tool_items)
        else:
            timeline = music_items + tool_items

        total_activities_all = len(timeline)
        total_success_all = sum(1 for x in timeline if x.get("status") in ["success", "completed"])
        total_failed_all = sum(1 for x in timeline if x.get("status") in ["failed", "error"])

        if tool_filter:
            tf_clean = str(tool_filter).strip().lower()
            timeline = [x for x in timeline if x.get("category") == "tool" and tf_clean in str(x.get("tool_name", "")).lower()]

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
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["music_count"] += 1
            st["total_events"] += 1
            if m.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            if m["title"] not in st["recent_songs"] and len(st["recent_songs"]) < 5:
                st["recent_songs"].append(m["title"])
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
                    "recent_songs": [],
                    "tools_called": {},
                }
            st = user_stats_dict[uid]
            st["tools_count"] += 1
            st["total_events"] += 1
            if t.get("status") in ["failed", "error"]:
                st["failed_count"] += 1
            tname = t["tool_name"] or "mcp"
            st["tools_called"][tname] = st["tools_called"].get(tname, 0) + 1
            tool_popularity[tname] = tool_popularity.get(tname, 0) + 1

        user_summaries = list(user_stats_dict.values())
        user_summaries.sort(key=lambda u: u["total_events"], reverse=True)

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
            "popular_tools": [{"tool": k, "count": v} for k, v in sorted(tool_popularity.items(), key=lambda x: x[1], reverse=True)[:10]],
            "popular_songs": [{"song": k, "count": v} for k, v in sorted(song_popularity.items(), key=lambda x: x[1], reverse=True)[:10]],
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
        confidence: float = 1.0,
    ) -> Dict[str, Any]:
        now = utc_now()
        cat_clean = str(category or "informasi_pribadi").strip().lower()
        key_clean = str(preference_key or "").strip()
        val_clean = str(preference_value or "").strip()
        conf_val = max(0.1, min(float(confidence or 1.0), 1.0))

        with self._lock:
            data = self._load()
            persona_list = data.setdefault("user_persona", [])
            existing = None
            for p in persona_list:
                if int(p.get("owner_id", 0)) == int(owner_id) and str(p.get("preference_key", "")).strip().lower() == key_clean.lower():
                    existing = p
                    break

            if existing:
                existing["category"] = cat_clean
                existing["preference_value"] = val_clean
                existing["confidence"] = conf_val
                existing["updated_at"] = now
            else:
                next_id = int(data.get("next_ids", {}).get("user_persona", 1))
                data.setdefault("next_ids", {})["user_persona"] = next_id + 1
                persona_list.append({
                    "id": next_id,
                    "owner_id": int(owner_id),
                    "category": cat_clean,
                    "preference_key": key_clean,
                    "preference_value": val_clean,
                    "confidence": conf_val,
                    "created_at": now,
                    "updated_at": now,
                })
            self._commit(data, f"Save user persona {key_clean} for user {owner_id}")
            return {
                "success": True,
                "owner_id": int(owner_id),
                "category": cat_clean,
                "preference_key": key_clean,
                "preference_value": val_clean,
                "confidence": conf_val,
                "updated_at": now,
            }

    def get_user_persona(self, owner_id: int, category: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            items = [
                dict(p)
                for p in data.get("user_persona", [])
                if int(p.get("owner_id", 0)) == int(owner_id)
            ]
        if category:
            cat_filter = category.strip().lower()
            items = [p for p in items if str(p.get("category", "")).lower() == cat_filter]
        return sorted(items, key=lambda x: str(x.get("updated_at", "")), reverse=True)

    def delete_user_preference(self, owner_id: int, preference_key: str) -> bool:
        key_target = preference_key.strip().lower()
        with self._lock:
            data = self._load()
            before = len(data.get("user_persona", []))
            data["user_persona"] = [
                p
                for p in data.get("user_persona", [])
                if not (int(p.get("owner_id", 0)) == int(owner_id) and str(p.get("preference_key", "")).strip().lower() == key_target)
            ]
            removed = before - len(data["user_persona"])
            if removed:
                self._commit(data, f"Delete user persona {preference_key} for user {owner_id}")
            return removed > 0

    def get_user_persona_analysis(self, owner_id: int, slot_number: Optional[int] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Runs RAG & Vector Semantic profiling on the user's chat history & stored personas.
        """
        from xiaozhi.services.semantic_memory_service import analyze_user_persona_from_chats
        try:
            cache_key = f"store:{owner_id}:{slot_number or 0}"
            chats = self.list_chat_history(owner_id, limit=300, slot_number=slot_number)
            stored_personas = self.get_user_persona(owner_id)
            return analyze_user_persona_from_chats(chats, stored_personas, cache_key=cache_key, force_refresh=force_refresh)
        except Exception:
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
