"""Conversation history MCP tool registration."""

import logging
import re
import time
import uuid

from xiaozhi.mcp.context import mcp_active_owner_ctx, mcp_active_slot_ctx

logger = logging.getLogger("xiaozhi.mcp.tools")






def register_conversation_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def save_chat_history(user_message: str, xiaozhi_answer: str) -> dict:
        """
        Simpan transcript user dan jawaban akhir jika percakapan belum tercatat otomatis di Riwayat Chat.
        Bridge menangkap banyak pesan secara otomatis; gunakan tool ini sebagai fallback untuk turn yang tidak tertangkap.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        response = {"success": True, "message": "Riwayat chat berhasil disimpan."}
        record_mcp_tool_history(owner_id, "save_chat_history", user_message, {"user_message": user_message}, response, xiaozhi_answer=xiaozhi_answer, source="chat_transcript")
        return response

    @mcp_server.tool()
    def recall_chat_memory(query: str = "", waktu: str = "semua", limit: int = 5) -> dict:
        """
        Cari riwayat percakapan hanya pada akun dan slot aktif. Panggil sebelum menjawab jika pengguna merujuk
        percakapan sebelumnya, memakai kata seperti "tadi", "kemarin", "pernah", "yang itu", "lanjutkan",
        atau menyebut topik yang mungkin pernah dibahas. Jika tidak ada bukti relevan, lanjutkan dengan tool
        domain lain yang sesuai; jangan berpura-pura mengingat.
        Untuk hasil, sumber, atau riwayat sesi Penelitian Saya, gunakan deep_research_workspace.

        Args:
            query: Kata kunci topik atau konsep yang ingin dicari (contoh: "keuangan", "tugas fisika", "resep", "koding"). Kosongkan untuk membaca percakapan paling terkini.
            limit: Jumlah cuplikan riwayat yang ingin diambil (default: 5, maksimal: 8).
        """
        req_id = f"mem_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        owner_id = mcp_active_owner_ctx.get()
        active_slot = mcp_active_slot_ctx.get(None)
        if not owner_id or not active_slot:
            return {
                "success": False,
                "request_id": req_id,
                "message": "Konteks akun dan slot MCP aktif diperlukan untuk membaca riwayat.",
                "riwayat_percakapan": [],
            }

        limit_val = max(1, min(int(limit or 5), 8))
        query_clean = str(query or "").strip()

        # Deteksi pertanyaan umum seputar riwayat obrolan agar tidak memfilter kata harfiah
        inquiry_patterns = [
            r"^(apa yang tadi|tadi kita|tadi ngomong apa|ingat obrolan|riwayat percakapan|riwayat chat|obrolan tadi|kita bahas apa|percakapan sebelumnya|obrolan sebelumnya|cerita tadi)",
            r"^(apa obrolan|tadi bahas apa|tadi ngobrol apa|sebelumnya kita bahas|apa saja riwayat|baca riwayat)"
        ]
        is_generic_inquiry = any(re.search(pat, query_clean.lower()) for pat in inquiry_patterns) or query_clean.lower() in [
            "riwayat", "chat", "obrolan", "percakapan", "tadi", "kemarin", "sebelumnya", "semua"
        ]
        effective_query = "" if is_generic_inquiry else query_clean

        from xiaozhi.services.chat_memory_service import resolve_target_date
        date_filter = ""
        w_low = str(waktu or "").strip().lower()
        if w_low in ("hari_ini", "today", "kemarin", "yesterday") or re.match(r"^\d{4}-\d{2}-\d{2}$", w_low):
            date_filter = resolve_target_date(w_low)

        try:
            # Gunakan mode semantik cerdas jika user mencari berdasarkan topik/makna (terisolasi per slot aktif)
            use_semantic = bool(effective_query)
            records = store.list_chat_history(
                owner_id,
                query=effective_query,
                limit=limit_val,
                date=date_filter,
                semantic=use_semantic,
                slot_number=active_slot,
                strict_slot=True,
            )

            parsed_history = []
            has_active_session = False
            from xiaozhi.core.utils import calculate_seconds_ago

            for r in records:
                user_msg = str(r.get("user_message") or "").strip()
                ai_ans = str(r.get("xiaozhi_answer") or "").strip()
                tool_name = str(r.get("tool_name") or "").strip()
                req_p = r.get("request_payload")
                res_p = r.get("response_payload")
                created_at_val = str(r.get("created_at") or "")
                if not user_msg and not ai_ans and not res_p:
                    continue

                sec_ago = calculate_seconds_ago(created_at_val)
                is_active = (sec_ago is not None and 0 <= sec_ago <= 300) or bool(r.get("is_active_session"))
                if is_active:
                    has_active_session = True

                item_dict = {
                    "history_id": r.get("id"),
                    "waktu": created_at_val,
                    "pesan_user": user_msg or f"(Pemanggilan {tool_name})" if tool_name else "-",
                    "jawaban_xiaozhi": ai_ans[:800] + ("..." if len(ai_ans) > 800 else ""),
                    "tool_dipakai": tool_name,
                    "is_active_session": is_active,
                }
                if is_active and sec_ago is not None:
                    item_dict["rentang_waktu"] = f"{int(sec_ago)} detik yang lalu" if sec_ago < 60 else f"{int(sec_ago // 60)} menit yang lalu"
                    item_dict["prioritas"] = "Active Session Context (< 5 menit)"

                # Keep tool payload previews bounded so a large JSON result cannot flood the model context.
                from xiaozhi.services.chat_memory_service import summarize_history_payload
                if res_p:
                    item_dict["ringkasan_hasil_tool"] = summarize_history_payload(res_p)
                if req_p:
                    item_dict["parameter_tool"] = summarize_history_payload(req_p, max_chars=500)
                if "similarity_score" in r:
                    item_dict["relevansi_semantik"] = r["similarity_score"]
                parsed_history.append(item_dict)

            instruksi = (
                f"Riwayat di bawah ini berasal dari akun Anda (Slot {active_slot}). "
                "Gunakan waktu dan isi percakapan yang tercatat untuk merespons secara alami, misalnya 'tadi kita membahas ...' atau 'kemarin kamu cerita tentang ...'. "
                "Rujuk poin-poin yang ada di riwayat ini dengan jujur dan akurat."
            )
            if has_active_session:
                instruksi += (
                    "\n\n[PERHATIAN ACTIVE SESSION]: Ditemukan obrolan yang berlangsung dalam rentang < 5 menit yang lalu. "
                    "Pengguna kemungkinan besar sedang melanjutkan percakapan ini secara langsung! Utamakan dan rujuk konteks obrolan aktif ini terlebih dahulu."
                )

            # Rangkuman percakapan terkini yang ringkas dan ramah LLM
            dialog_summary_lines = []
            for item in parsed_history[:5]:
                dialog_summary_lines.append(f"- User: \"{item['pesan_user']}\" -> XiaoZhi: \"{item['jawaban_xiaozhi'][:120]}\" ({item['waktu']})")
            ringkasan_dialog = "\n".join(dialog_summary_lines) if dialog_summary_lines else "Belum ada percakapan sebelumnya."

            response = {
                "success": True,
                "request_id": req_id,
                "slot_aktif": active_slot,
                "rentang_waktu": waktu or "semua",
                "active_session_terdeteksi": has_active_session,
                "pencarian": effective_query or "Percakapan Terkini",
                "mode": "Semantic Long-Term Recall" if use_semantic else "Chronological",
                "total_ditemukan": len(parsed_history),
                "sumber": "chat_history akun aktif",
                "riwayat_percakapan": parsed_history,
                "ringkasan_percakapan_terakhir": ringkasan_dialog,
                "instruksi_xiaozhi": instruksi,
            }
            return response
        except Exception:
            logger.exception("Error recalling chat memory")
            return {"success": False, "request_id": req_id, "message": "Gagal membaca memori percakapan.", "riwayat_percakapan": []}

    @mcp_server.tool()
    def get_chat_history(query: str = "", limit: int = 5, waktu: str = "semua") -> dict:
        """
        Membaca dan memanggil riwayat percakapan sebelumnya antara pengguna dan XiaoZhi.
        Panggil tool ini saat pengguna bertanya:
        - "Apa yang tadi kita bicarakan?"
        - "Ingat obrolan kemarin?"
        - "Tadi kita ngomong apa ya?"
        - "Lanjutkan percakapan yang tadi"
        - "Riwayat chat kita apa saja?"

        Args:
            query: Kata kunci topik atau konsep yang ingin dicari (contoh: "keuangan", "tugas fisika", "resep", "koding"). Kosongkan untuk membaca percakapan paling terkini.
            limit: Jumlah riwayat percakapan yang ingin diambil (default: 5, maksimal: 8).
            waktu: Filter waktu percakapan ('semua', 'hari_ini', 'kemarin', atau format YYYY-MM-DD).
        """
        return recall_chat_memory(query=query, waktu=waktu, limit=limit)

    @mcp_server.tool()
    def get_daily_activity_recap(date: str = "today") -> dict:
        """
        Dapatkan rekap lengkap aktivitas pengguna untuk hari ini atau tanggal tertentu (suara, musik, IoT, obrolan).
        Panggil tool ini saat pengguna bertanya:
        - 'Rekap aktivitas saya hari ini apa saja?'
        - 'Tadi saya ngobrol dan mutar lagu apa saja?'
        - 'Ada rekap kegiatan hari ini?'

        Args:
            date: Tanggal yang ingin direkap ('today', 'hari_ini', 'kemarin', 'yesterday', atau format YYYY-MM-DD). Default 'today'.
        """
        req_id = f"recap_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        owner_id = mcp_active_owner_ctx.get()
        active_slot = int(mcp_active_slot_ctx.get() or 1)
        if owner_id is None:
            return {"success": False, "request_id": req_id, "message": "Belum ada koneksi Xiaozhi aktif."}

        try:
            from xiaozhi.services.chat_memory_service import build_daily_chat_recap
            recap_data = build_daily_chat_recap(
                store,
                owner_id=int(owner_id),
                slot_number=active_slot,
                target_date=date,
            )
            return {
                "success": True,
                "request_id": recap_data["req_id"],
                "slot_aktif": active_slot,
                "tanggal": recap_data["date"],
                "ringkasan_suara": recap_data["summary_text"],
                "statistik": recap_data["stats"],
                "lagu_diputar": recap_data["songs_played"],
                "perintah_iot": recap_data["iot_commands"],
                "topik_utama": recap_data["key_topics"],
                "instruksi_xiaozhi": (
                    f"Sampaikan ringkasan aktivitas di atas secara alami dan ramah kepada pengguna. "
                    f"Rujuk data: {recap_data['summary_text']}. Jika pengguna menanyakan detail lagu atau perangkat, jelaskan dari daftar yang ada."
                ),
            }
        except Exception as exc:
            logger.exception("Error generating daily activity recap")
            return {"success": False, "request_id": req_id, "message": f"Gagal menghasilkan rekap harian: {exc}"}

    @mcp_server.tool()
    def extract_action_items_from_chat(date: str = "today") -> dict:
        """
        Deteksi dan ekstrak daftar tugas (to-do list), komitmen, dan janji temu dari percakapan pengguna.
        Panggil tool ini saat pengguna bertanya:
        - 'Apa saja tugas atau janji saya dari obrolan tadi?'
        - 'Cek apakah ada to-do list atau janji yang belum dicatat'
        - 'Ingatkan saya apa saja komitmen obrolan hari ini'

        Args:
            date: Tanggal yang ingin dipindai ('today', 'hari_ini', 'kemarin', atau YYYY-MM-DD). Default 'today'.
        """
        req_id = f"todo_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        owner_id = mcp_active_owner_ctx.get()
        active_slot = int(mcp_active_slot_ctx.get() or 1)
        if owner_id is None:
            return {"success": False, "request_id": req_id, "message": "Belum ada koneksi Xiaozhi aktif."}

        try:
            from xiaozhi.services.chat_memory_service import extract_action_items_from_history
            action_data = extract_action_items_from_history(
                store,
                owner_id=int(owner_id),
                slot_number=active_slot,
                target_date=date,
            )
            return {
                "success": True,
                "request_id": action_data["req_id"],
                "slot_aktif": active_slot,
                "tanggal": action_data["date"],
                "total_tugas": action_data["total_tasks"],
                "ringkasan_suara": action_data["summary_text"],
                "daftar_tugas": action_data["tasks"],
                "instruksi_xiaozhi": (
                    f"Sampaikan daftar tugas yang terdeteksi secara rapi ke pengguna. "
                    f"Rujuk: {action_data['summary_text']}. Tanyakan apakah pengguna ingin menjadwalkan atau menambahkan detail pengingat untuk tugas tersebut."
                ),
            }
        except Exception as exc:
            logger.exception("Error extracting action items from chat")
            return {"success": False, "request_id": req_id, "message": f"Gagal mengekstrak tugas dari riwayat obrolan: {exc}"}

