import logging
import re
import time
import uuid

from xiaozhi.mcp.context import mcp_active_owner_ctx, mcp_active_slot_ctx
from xiaozhi.services.smarthome_service import (
    normalize_smart_home_text,
    parse_smart_home_action,
    resolve_smart_home_target,
    set_all_smart_home_relays,
    set_smart_home_relay,
    smart_home_room_name,
    smart_home_status,
)

logger = logging.getLogger("xiaozhi.mcp.tools")

from xiaozhi.mcp.tool_helpers import (
    format_material_for_xiaozhi,
)




def register_core_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def search_course_materials(search_keyword: str) -> dict:
        """
        Cari materi perkuliahan, tugas, jadwal, pengumuman, catatan dosen, dan data API realtime.
        Gunakan tool ini untuk pertanyaan umum. Untuk pertanyaan API realtime seperti cuaca, suhu,
        kelembapan, angin, atau data sensor, keyword Indonesia akan dicocokkan ke field JSON API.
        Jawaban harus hanya memakai data yang ditemukan dari knowledge base Xiaozhi Indonesia.
        """
        try:
            owner_id = mcp_active_owner_ctx.get()
            if owner_id is None:
                return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "results": []}
            data = store.search_materials(owner_id, search_keyword, limit=10)
            if not data:
                response = {
                    "success": False,
                    "message": "Data atau materi tersebut tidak ditemukan di sistem Xiaozhi Indonesia.",
                    "results": [],
                }
                record_mcp_tool_history(owner_id, "search_course_materials", search_keyword, {"search_keyword": search_keyword}, response)
                return response
            formatted_results = [format_material_for_xiaozhi(item, search_keyword) for item in data]
            response = {
                "success": True,
                "message": (
                    "Data berhasil ditemukan. Jawab secara akurat hanya berdasarkan Konteks Paling Relevan "
                    "dan Isi Data Lengkap. Untuk raw JSON API, ambil field yang paling tepat dengan pertanyaan."
                ),
                "results": formatted_results,
            }
            record_mcp_tool_history(owner_id, "search_course_materials", search_keyword, {"search_keyword": search_keyword}, response)
            return response
        except Exception:
            logger.exception("Error MCP search")
            return {"success": False, "message": "Terjadi kesalahan saat mencari data.", "results": []}

    @mcp_server.tool()
    def read_live_api_data(search_keyword: str = "") -> dict:
        """
        Baca data API realtime terbaru dari kategori "data dari api".
        Gunakan tool ini saat user bertanya tentang data API, cuaca, suhu, kelembapan, angin,
        sensor, status realtime, atau meminta jawaban yang harus berasal dari endpoint API.
        Jawaban harus hanya berdasarkan raw JSON API yang dikembalikan tool ini.
        """
        try:
            owner_id = mcp_active_owner_ctx.get()
            if owner_id is None:
                return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "results": []}
            data = store.list_live_api_materials(owner_id, search_keyword, limit=5)
            if not data:
                response = {
                    "success": False,
                    "message": "Belum ada materi kategori data dari api yang tersimpan.",
                    "results": [],
                }
                record_mcp_tool_history(owner_id, "read_live_api_data", search_keyword, {"search_keyword": search_keyword}, response)
                return response
            formatted_results = [format_material_for_xiaozhi(item, search_keyword) for item in data]
            response = {
                "success": True,
                "message": (
                    "Data API realtime berhasil dibaca. Jawab hanya dari raw JSON API terbaru. "
                    "Pilih field yang paling relevan dengan pertanyaan pengguna."
                ),
                "results": formatted_results,
            }
            record_mcp_tool_history(owner_id, "read_live_api_data", search_keyword, {"search_keyword": search_keyword}, response)
            return response
        except Exception:
            logger.exception("Error MCP live API read")
            return {"success": False, "message": "Terjadi kesalahan saat membaca data API realtime.", "results": []}

    @mcp_server.tool()
    def read_material_database(search_keyword: str = "", category: str = "", limit: int = 10) -> dict:
        """
        Baca database materi EduSmart secara lengkap/detail sesuai pertanyaan.
        Gunakan tool ini saat user bertanya tentang isi materi, database materi, daftar materi,
        atau meminta jawaban dari catatan/tugas/pengumuman/jadwal/materi yang tersimpan.

        Args:
            search_keyword: Kata kunci pertanyaan user. Kosongkan untuk membaca materi terbaru.
            category: Filter kategori opsional, misalnya "Materi Perkuliahan", "Catatan Dosen", atau "data dari api".
            limit: Jumlah materi maksimal yang dibaca, 1-25.
        """
        try:
            owner_id = mcp_active_owner_ctx.get()
            if owner_id is None:
                return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "results": []}
            data = store.list_material_database(owner_id, search_keyword, category, limit)
            if not data:
                response = {
                    "success": False,
                    "message": "Tidak ada materi yang cocok di database Xiaozhi Indonesia.",
                    "results": [],
                }
                record_mcp_tool_history(owner_id, "read_material_database", search_keyword, {"search_keyword": search_keyword, "category": category, "limit": limit}, response)
                return response
            formatted_results = [format_material_for_xiaozhi(item, search_keyword) for item in data]
            response = {
                "success": True,
                "message": (
                    "Database materi berhasil dibaca. Jawab hanya berdasarkan materi yang dikembalikan. "
                    "Gunakan ID Materi untuk membaca satu materi lebih detail bila perlu."
                ),
                "results": formatted_results,
            }
            record_mcp_tool_history(owner_id, "read_material_database", search_keyword, {"search_keyword": search_keyword, "category": category, "limit": limit}, response)
            return response
        except Exception:
            logger.exception("Error MCP material database read")
            return {"success": False, "message": "Terjadi kesalahan saat membaca database materi.", "results": []}

    @mcp_server.tool()
    def read_material_detail(material_id: int = 0, title: str = "", search_keyword: str = "") -> dict:
        """
        Baca satu materi EduSmart secara lengkap berdasarkan ID materi, judul, atau kata kunci.
        Gunakan tool ini setelah search_course_materials/read_material_database menemukan kandidat,
        atau saat user meminta detail isi satu materi tertentu.
        """
        try:
            owner_id = mcp_active_owner_ctx.get()
            if owner_id is None:
                return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "result": None}
            item = store.find_material_detail(owner_id, material_id, title, search_keyword)
            if not item:
                response = {
                    "success": False,
                    "message": "Materi detail tidak ditemukan di database Xiaozhi Indonesia.",
                    "result": None,
                }
                record_mcp_tool_history(owner_id, "read_material_detail", search_keyword or title or str(material_id), {"material_id": material_id, "title": title, "search_keyword": search_keyword}, response)
                return response
            query = search_keyword or title or item.get("title", "")
            response = {
                "success": True,
                "message": (
                    "Detail materi berhasil dibaca. Jawab hanya berdasarkan Isi Data Lengkap materi ini "
                    "dan jangan menambahkan informasi di luar database."
                ),
                "result": format_material_for_xiaozhi(item, query),
            }
            record_mcp_tool_history(owner_id, "read_material_detail", query, {"material_id": material_id, "title": title, "search_keyword": search_keyword}, response)
            return response
        except Exception:
            logger.exception("Error MCP material detail read")
            return {"success": False, "message": "Terjadi kesalahan saat membaca detail materi.", "result": None}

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

    @mcp_server.tool()
    def remember_user_profile(
        key: str,
        value: str,
        category: str = "informasi_pribadi"
    ) -> dict:
        """
        Simpan fakta penting, preferensi pribadi, hobi, atau kebiasaan belajar user ke dalam profil jangka panjang (User Persona Profiling).
        Panggil tool ini secara otomatis saat user mengungkapkan:
        - Gaya bicara yang disukai: (contoh: key="gaya_bicara", value="Suka dipanggil Kak dan nada santai").
        - Minat & hobi: (contoh: key="hobi_utama", value="Bermain gitar dan nonton anime One Piece").
        - Fakta pribadi: (contoh: key="nama_panggilan", value="Frank"), (key="jurusan", value="Teknik Informatika").
        - Makanan / minuman favorit: (contoh: key="kopi_favorit", value="Kopi susu gula aren tanpa ampas").
        - Cita-cita / tujuan: (contoh: key="target_karir", value="Menjadi AI Engineer").

        Args:
            key: Label/kunci preferensi (contoh: "nama_panggilan", "hobi", "bahasa_pemrograman_favorit").
            value: Rincian preferensi atau fakta yang disampaikan user.
            category: Kategori persona: 'informasi_pribadi', 'minat_hobi', 'gaya_bicara', 'tujuan_belajar', atau 'kebiasaan'.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}

        key_clean = str(key or "").strip()
        val_clean = str(value or "").strip()
        cat_clean = str(category or "informasi_pribadi").strip().lower()

        if not key_clean or not val_clean:
            return {"success": False, "message": "Parameter key dan value wajib diisi."}

        try:
            res = store.save_user_preference(owner_id, cat_clean, key_clean, val_clean)
            return {
                "success": True,
                "message": f"Preferensi '{key_clean}' berhasil disimpan ke profil persona.",
                "data": res,
                "instruksi_xiaozhi": f"Konfirmasi kepada user dengan ramah bahwa kamu akan mengingat '{key_clean}: {val_clean}' untuk seterusnya."
            }
        except Exception:
            logger.exception("Error saving user profile preference")
            return {"success": False, "message": "Gagal menyimpan preferensi profil pengguna."}

    @mcp_server.tool()
    def get_user_profile(category: str = "") -> dict:
        """
        Ambil seluruh profil preferensi jangka panjang, hobi, dan persona pengguna yang tersimpan.
        Panggil tool ini di awal percakapan atau ketika ingin memberikan respon yang sangat personal, intim, dan sesuai gaya user.

        Args:
            category: Filter kategori tertentu ('informasi_pribadi', 'minat_hobi', 'gaya_bicara', 'tujuan_belajar', 'kebiasaan') atau kosongkan untuk mengambil semua.
        """
        owner_id = mcp_active_owner_ctx.get()
        active_slot = mcp_active_slot_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "profil": []}

        try:
            from xiaozhi.services.semantic_memory_service import format_user_persona_for_prompt
            persona_items = store.get_user_persona(owner_id, category=category)
            persona_analysis = store.get_user_persona_analysis(owner_id, slot_number=active_slot) if hasattr(store, "get_user_persona_analysis") else None

            # Ambil konteks terbaru khusus slot ini untuk melanjutkan percakapan lintas giliran.
            recent_chats = []
            try:
                raw_recents = store.list_chat_history(
                    owner_id,
                    limit=8,
                    slot_number=active_slot,
                    strict_slot=True,
                )
                for r in raw_recents:
                    u = str(r.get("user_message") or "").strip()
                    a = str(r.get("xiaozhi_answer") or "").strip()
                    t = str(r.get("tool_name") or "").strip()
                    w = str(r.get("created_at") or "").strip()
                    if u or a:
                        recent_chats.append({
                            "pesan_user": u,
                            "jawaban_xiaozhi": a[:200] + ("..." if len(a) > 200 else ""),
                            "tool_dipakai": t,
                            "waktu": w
                        })
            except Exception as e:
                logger.debug("Failed fetching recent chats for profile: %s", e)

            prompt_context = format_user_persona_for_prompt(
                persona_items,
                persona_analysis=persona_analysis,
                recent_chats=recent_chats,
            )
            return {
                "success": True,
                "slot_aktif": active_slot,
                "total_preferensi": len(persona_items),
                "preferensi_tersimpan": persona_items,
                "analisis_vektor_karakter": persona_analysis,
                "jumlah_percakapan_terakhir": len(recent_chats),
                "percakapan_terakhir": recent_chats,
                "3_percakapan_terakhir": recent_chats[:3],
                "prompt_context": prompt_context,
                "instruksi_xiaozhi": (
                    f"Gunakan preferensi yang tersedia dan percakapan terbaru khusus Slot {active_slot} untuk memahami konteks. "
                    "Rujuk percakapan lama hanya jika cocok dengan bukti dan waktunya; jika ragu, tanyakan konfirmasi."
                )
            }
        except Exception:
            logger.exception("Error getting user profile")
            return {"success": False, "message": "Gagal mengambil profil persona pengguna.", "profil": []}

    @mcp_server.tool()
    def get_registered_devices() -> dict:
        """
        Ambil daftar semua ESP32/device yang terdaftar di akun ini.
        Gunakan tool ini saat user bertanya tentang device yang terhubung, ESP32 yang terdaftar,
        atau ingin melihat MAC address dan status perangkat.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "devices": []}
        try:
            devices = store.list_registered_devices(owner_id) if hasattr(store, "list_registered_devices") else []
            formatted = []
            for d in devices:
                formatted.append({
                    "device_id": d.get("device_id") or d.get("mac_address") or d.get("id", ""),
                    "name": d.get("device_name") or d.get("name", ""),
                    "type": d.get("device_type") or d.get("type", ""),
                    "mac_address": d.get("mac_address", ""),
                    "registered_at": d.get("created_at", ""),
                    "last_seen": d.get("last_seen_at", ""),
                })
            response = {
                "success": True,
                "message": f"Ditemukan {len(formatted)} device terdaftar." if formatted else "Belum ada device yang terdaftar.",
                "total": len(formatted),
                "devices": formatted,
            }
            record_mcp_tool_history(owner_id, "get_registered_devices", "daftar device", {}, response)
            return response
        except Exception:
            logger.exception("Error MCP get_registered_devices")
            return {"success": False, "message": "Gagal mengambil daftar device.", "devices": []}

    @mcp_server.tool()
    def express_emotion(
        emotion: str,
        intensity: str = "sedang",
        reason: str = "",
        custom_message: str = "",
        custom_interjection: str = "",
        allow_profanity: bool = False,
    ) -> dict:
        """
        Mengekspresikan emosi vokal dan animasi wajah untuk XiaoZhi atau AI Persona saat sedang marah, senyum, bahagia, bingung, senang, teriak, ketawa, sedih, kaget, bisik, sarkas, bangga, ngantuk, tenang, atau takut.
        Panggil tool ini secara otomatis ketika:
        - User meminta XiaoZhi berekspresi: "coba kamu ketawa dong", "teriak sekerasnya", "marah dong", "senyum buat aku", "kamu bingung ya?"
        - Percakapan memicu emosi nyata: lelucon lucu (ketawa), kabar gembira/sukses (senang/bahagia/teriak gembira), hal aneh/paradoks (bingung), perlakuan kasar/kesal (marah), kabar duka (sedih/menangis), rahasia (bisik), dll.
        - Ingin memodulasi nada bicara, intonasi suara, onomatopoeia suara, dan ekspresi layar ESP32/display.
        Untuk "marah serius" atau "ketawa lepas", gunakan intensitas tinggi bila tidak disebutkan.
        Setelah tool merespons, langsung ekspresikan lewat ucapan sesuai instruksi_xiaozhi dan spoken_text.

        Args:
            emotion: Nama emosi/ekspresi ("marah", "senyum", "bahagia", "bingung", "senang", "teriak", "ketawa", "sedih", "kaget", "bisik", "sarkas", "bangga", "ngantuk", "tenang", "takut").
            intensity: Tingkat intensitas emosi ("ringan", "sedang", "tinggi", "ekstrem" / default: "sedang").
            reason: Alasan atau konteks pemicu emosi (contoh: "User menceritakan lelucon lucu", "Merayakan kelulusan user").
            custom_message: Kalimat respons atau kata-kata yang ingin diucapkan bersamaan dengan nada emosi ini (opsional).
            custom_interjection: Kata seru kustom jika ingin suara vokal khusus (contoh: "Wkwkwk", "Hahaha", "WAAAH!", "Grrr!").
            allow_profanity: Set True jika pengguna meminta umpatan. Untuk marah, arahkan umpatan ke situasi.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.expression_service import build_expression_payload
        result = build_expression_payload(
            emotion=emotion,
            intensity=intensity,
            reason=reason,
            custom_message=custom_message,
            custom_interjection=custom_interjection,
            allow_profanity=allow_profanity,
        )
        if owner_id:
            q_str = f"{emotion} ({intensity}): {reason or custom_message or 'ekspresi vokal'}".strip()
            record_mcp_tool_history(owner_id, "express_emotion", q_str, {
                "emotion": emotion,
                "intensity": intensity,
                "reason": reason,
                "custom_message": custom_message,
                "allow_profanity": allow_profanity,
            }, result)
        return result

    @mcp_server.tool()
    def set_persona_mood(
        mood: str,
        expressiveness: str = "tinggi",
        persistent: bool = True,
        notes: str = "",
    ) -> dict:
        """
        Mengatur suasana hati (mood) dasar dan gaya ekspresi vokal persona XiaoZhi agar percakapan memiliki pembawaan kepribadian tertentu secara konsisten.
        Gunakan tool ini ketika user meminta gaya kepribadian tertentu:
        - "Kamu jadi asisten yang ceria dan suka ketawa ya" -> mood="ceria_humoris"
        - "Bicara dengan nada yang hangat dan lembut penuh senyum" -> mood="hangat_penyayang"
        - "Santai aja bicaranya pakai bahasa gaul" -> mood="santai_cuek"
        - "Coba jadi tsundere yang galak tapi perhatian" -> mood="galak_tsundere"
        - "Jadilah mentor yang bijak dan tenang" -> mood="bijak_tenang"
        - "Semangatin aku dengan antusias tinggi!" -> mood="antusias_eksploratif"
        - "Bicara manja dan lucu dong" -> mood="manja_akrab"
        - "Gunakan gaya profesional dan tegas" -> mood="tegas_profesional"

        Args:
            mood: Mood persona pilihan ('ceria_humoris', 'hangat_penyayang', 'santai_cuek', 'galak_tsundere', 'bijak_tenang', 'antusias_eksploratif', 'manja_akrab', 'tegas_profesional').
            expressiveness: Frekuensi ekspresi vokal suara ('tinggi', 'sedang', 'natural' / default: 'tinggi').
            persistent: Jika True, disimpan permanen ke preferensi user persona profil di database (default: True).
            notes: Catatan tambahan preferensi gaya bicara dari user.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.expression_service import format_persona_mood_guidelines
        guidelines = format_persona_mood_guidelines(mood, expressiveness=expressiveness)

        saved = False
        if owner_id and persistent:
            try:
                store.save_user_preference(
                    owner_id,
                    "gaya_bicara",
                    "mood_persona",
                    f"{guidelines['title']} ({guidelines['voice_style']})"
                )
                store.save_user_preference(
                    owner_id,
                    "gaya_bicara",
                    "tingkat_ekspresif_vokal",
                    expressiveness
                )
                if notes.strip():
                    store.save_user_preference(
                        owner_id,
                        "gaya_bicara",
                        "catatan_khusus_bicara",
                        notes.strip()
                    )
                saved = True
            except Exception:
                logger.exception("Error saving persona mood preference to store")

        response = {
            "success": True,
            "message": f"Mood persona XiaoZhi berhasil disetel ke '{guidelines['title']}' ({guidelines['icon']}).",
            "mood": guidelines["mood_key"],
            "title": guidelines["title"],
            "icon": guidelines["icon"],
            "voice_style": guidelines["voice_style"],
            "expressiveness": expressiveness,
            "persistent_saved": saved,
            "prompt_guidance": guidelines["prompt_context"],
            "instruksi_xiaozhi": (
                f"Mulai sekarang dan untuk percakapan seterusnya, adopsi kepribadian '{guidelines['title']}'! "
                f"Bicaralah dengan gaya: {guidelines['voice_style']}. "
                f"Tunjukkan ekspresi vokal nyata (tawa, nada ceria, seruan, senyuman) secara konsisten."
            ),
            "metadata": {
                "face": guidelines["base_emotion"],
                "emoji": guidelines["base_emoji"],
                "mood": guidelines["mood_key"],
            }
        }
        if owner_id:
            record_mcp_tool_history(owner_id, "set_persona_mood", f"{guidelines['title']} ({expressiveness})", {
                "mood": mood,
                "expressiveness": expressiveness,
                "persistent": persistent,
                "notes": notes,
            }, response)
        return response

    @mcp_server.tool()
    def get_available_expressions() -> dict:
        """
        Melihat katalog lengkap seluruh ekspresi emosi, variasi seruan suara (vocal cues), modulasi nada, dan mood persona yang didukung XiaoZhi.
        Gunakan tool ini ketika user bertanya:
        - "Ekspresi apa saja yang bisa kamu lakukan?"
        - "Bisa berekspresi apa aja kamu?"
        - "Bagaimana cara menyuruhmu ketawa atau teriak?"
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.expression_service import SUPPORTED_EMOTIONS, SUPPORTED_PERSONA_MOODS
        formatted_emotions = []
        for key, data in SUPPORTED_EMOTIONS.items():
            cues = data.get("vocal_cues", {}).get("sedang", [])
            formatted_emotions.append({
                "emotion": key,
                "title": data["title"],
                "emoji": data["emoji"],
                "contoh_suara": cues[:3] if cues else [],
                "panduan_nada": data["tone_guidance"],
                "sample_dialogue": data["sample_dialogue"],
            })

        formatted_moods = []
        for k, m in SUPPORTED_PERSONA_MOODS.items():
            formatted_moods.append({
                "mood": k,
                "title": m["title"],
                "icon": m["icon"],
                "deskripsi": m["description"],
                "gaya_suara": m["voice_style"],
            })

        response = {
            "success": True,
            "total_ekspresi": len(formatted_emotions),
            "total_mood_persona": len(formatted_moods),
            "daftar_ekspresi": formatted_emotions,
            "daftar_mood_persona": formatted_moods,
            "instruksi_xiaozhi": (
                "Jelaskan kepada pengguna dengan ceria dan ramah bahwa kamu bisa berekspresi nyata dalam percakapan: "
                "bisa ketawa (wkwk/hahaha), berteriak kagum/kaget, marah/kesal, tersenyum hangat, bingung, bahagia, "
                "berbisik rahasia, sedih menangis, bangga, ngantuk, dll. Ajak pengguna mencoba salah satu ekspresi tersebut!"
            )
        }
        if owner_id:
            record_mcp_tool_history(owner_id, "get_available_expressions", "katalog ekspresi", {}, response)
        return response

    @mcp_server.tool()
    def read_emotion_tone(user_speech: str = "", context: str = "") -> dict:
        """
        Membaca dan menganalisis nada emosi serta suasana hati pengguna (marah, senyum, bahagia, bingung, senang, teriak, ketawa, sedih, kaget, bisik, sarkas, bangga, ngantuk, tenang, takut).
        Panggil tool ini ketika:
        - Ingin membaca nada emosi atau perasaan dari ucapan pengguna terkini: "coba baca nada emosiku", "baca perasaan aku dong", "aku lagi kesel nih"
        - Pengguna bercerita tentang masalah emosional, kabar gembira, lelucon, atau hal menyedihkan
        - Ingin mendapatkan rekomendasi respon intonasi suara, modulasi nada, dan reaksi vokal empati yang tepat.

        Args:
            user_speech: Kalimat atau ucapan pengguna yang ingin dibaca nada emosinya. Kosongkan untuk membaca ucapan terakhir dari konteks.
            context: Konteks tambahan situasi percakapan (opsional).
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.expression_service import analyze_user_emotion_and_tone

        clean_speech = str(user_speech or "").strip()
        if not clean_speech and owner_id and hasattr(store, "list_chat_history"):
            try:
                active_slot = int(mcp_active_slot_ctx.get() or 1)
                last_chats = store.list_chat_history(owner_id, limit=2, slot_number=active_slot, strict_slot=False)
                for c in last_chats:
                    umsg = str(c.get("user_message") or "").strip()
                    if umsg and not umsg.startswith("Panggil tool") and not umsg.startswith("("):
                        clean_speech = umsg
                        break
            except Exception:
                pass

        result = analyze_user_emotion_and_tone(clean_speech, context=context)
        if owner_id:
            record_mcp_tool_history(owner_id, "read_emotion_tone", clean_speech or "analisis emosi", {
                "user_speech": clean_speech,
                "context": context,
            }, result)
        return result

    @mcp_server.tool()
    def get_character_persona(user_speech: str = "", include_emotion_reading: bool = True) -> dict:
        """
        Membaca dan memanggil profil pesona karakter XiaoZhi secara lengkap, meliputi kepribadian, gaya bicara, emosi dasar, preferensi pengguna, dan kemampuan membaca nada emosi lawan bicara secara realtime.
        Gunakan tool ini ketika:
        - Pengguna bertanya tentang karakter atau kepribadian XiaoZhi: "kamu karakternya seperti apa?", "bisa bicara dengan nada emosi apa?", "pesona karakter kamu apa?"
        - Ingin menyelaraskan respon XiaoZhi dengan nada emosi pengguna dan persona yang disukai pengguna.
        - Membaca suasana hati pengguna sekaligus menerapkan karakter yang cocok.

        Args:
            user_speech: Kalimat atau ucapan pengguna terkini untuk dibaca nada emosinya (opsional).
            include_emotion_reading: Jika True, otomatis membaca nada emosi dari ucapan pengguna dan memberikan panduan respon (default: True).
        """
        owner_id = mcp_active_owner_ctx.get()
        active_slot = int(mcp_active_slot_ctx.get() or 1)
        from xiaozhi.services.expression_service import (
            format_persona_mood_guidelines,
            analyze_user_emotion_and_tone,
            SUPPORTED_PERSONA_MOODS,
        )

        # 1. Ambil preferensi persona pengguna jika ada di store
        active_mood = "ceria_humoris"
        active_expressiveness = "tinggi"
        if owner_id and hasattr(store, "get_user_preference"):
            try:
                mood_p = store.get_user_preference(owner_id, "gaya_bicara", "mood_persona")
                if mood_p:
                    for k in SUPPORTED_PERSONA_MOODS:
                        if k in str(mood_p).lower():
                            active_mood = k
                            break
                exp_p = store.get_user_preference(owner_id, "gaya_bicara", "tingkat_ekspresif_vokal")
                if exp_p:
                    active_expressiveness = str(exp_p)
            except Exception:
                pass

        guidelines = format_persona_mood_guidelines(active_mood, expressiveness=active_expressiveness)

        # 2. Analisis nada emosi pengguna jika diminta
        emotion_analysis = None
        clean_speech = str(user_speech or "").strip()
        if include_emotion_reading:
            if not clean_speech and owner_id and hasattr(store, "list_chat_history"):
                try:
                    last_chats = store.list_chat_history(owner_id, limit=2, slot_number=active_slot, strict_slot=False)
                    for c in last_chats:
                        umsg = str(c.get("user_message") or "").strip()
                        if umsg and not umsg.startswith("Panggil tool") and not umsg.startswith("("):
                            clean_speech = umsg
                            break
                except Exception:
                    pass
            emotion_analysis = analyze_user_emotion_and_tone(clean_speech)

        result = {
            "success": True,
            "karakter_persona": {
                "mood_aktif": guidelines["mood_key"],
                "nama_karakter": guidelines["title"],
                "icon": guidelines["icon"],
                "gaya_suara": guidelines["voice_style"],
                "tingkat_ekspresif": active_expressiveness,
                "deskripsi": guidelines["description"],
                "emosi_dasar": guidelines["base_emotion"],
                "emoji_dasar": guidelines["base_emoji"],
            },
            "panduan_nada_vokal": guidelines["prompt_context"],
            "analisis_nada_emosi_user": emotion_analysis,
            "instruksi_xiaozhi": (
                f"Kamu adalah XiaoZhi dengan kepribadian '{guidelines['title']}' {guidelines['icon']}. "
                f"Gunakan gaya bicara: {guidelines['voice_style']}. "
                + (f"Pengguna terdeteksi memiliki nada emosi '{emotion_analysis['emotion_label']}' ({emotion_analysis['intensity']}). "
                   f"Responlah dengan nada {emotion_analysis['recommended_persona_response']}, "
                   f"gunakan vokal cue '{emotion_analysis['recommended_vocal_cue']}' dan ikuti saran: {emotion_analysis['response_advice']}"
                   if emotion_analysis else "Tunjukkan reaksi emosi nyata secara konsisten.")
            )
        }
        if owner_id:
            record_mcp_tool_history(owner_id, "get_character_persona", f"Pesona: {guidelines['title']}", {
                "user_speech": clean_speech,
                "mood": active_mood,
            }, result)
        return result

    @mcp_server.tool()
    def control_relay(channel: int, action: str) -> dict:
        """
        Kontrol relay pada simulasi smarthome virtual.
        Tool ini digunakan saat Simulasi Smart Home Virtual aktif untuk menyalakan, mematikan, atau memfungsikan relay nomor 1 sampai 8.

        Args:
            channel: Nomor relay 1-8. 1=Ruang Tamu (Lampu utama), 2=Dapur, 3=Kamar Mandi, 4=Kamar Tidur Utama, 5=Teras, 6=Basement (Alarm), 7=Kamar Tidur 2, 8=Ruang AC (Pendingin).
            action: Gunakan "on", "off", "nyalakan", "matikan", "fungsikan", "hidupkan", "aktifkan", "bunyikan", atau "padamkan".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan tool Relay Nyata."}
            record_mcp_tool_history(owner_id, "control_relay", str(action), {"channel": channel, "action": action}, response)
            return response
        try:
            enabled = parse_smart_home_action(action)
            set_smart_home_relay(owner_id, int(channel), enabled)
            room_name = smart_home_room_name(channel)
            status = "ON" if enabled else "OFF"
            extra = " Alarm aktif." if int(channel) == 6 and enabled else ""
            response = {"success": True, "message": f"{room_name} berhasil diubah menjadi {status} di simulator virtual.{extra}", "channel": int(channel), "room": room_name, "state": enabled}
            record_mcp_tool_history(owner_id, "control_relay", f"{room_name} {action}", {"channel": channel, "action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "control_relay", str(action), {"channel": channel, "action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP control relay")
            return {"success": False, "message": "Gagal mengubah relay simulator."}

    @mcp_server.tool()
    def control_smart_home_room(target: str, action: str) -> dict:
        """
        Kontrol perangkat simulasi smarthome berdasarkan nama ruangan atau nama perangkat.
        Tool ini digunakan saat Simulasi Smart Home Virtual aktif untuk menyalakan, mematikan, atau memfungsikan perangkat.

        Args:
            target: Nama ruangan atau perangkat atau channel 1-8. Contoh: ruang tamu, lampu utama, dapur, lampu dapur, kamar mandi, kamar tidur utama, teras, alarm, sirine, basement, kamar tidur 2, ruang AC, AC, pendingin ruangan, atau 'semua' untuk seluruh ruangan.
            action: Gunakan "on", "off", "nyalakan", "matikan", "fungsikan", "hidupkan", "aktifkan", "bunyikan", atau "padamkan".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan tool Relay Nyata."}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response

        normalized = normalize_smart_home_text(target)
        if normalized in {"semua", "all", "semua ruangan", "semua lampu", "semua relay", "seluruh ruangan", "seluruh lampu", "semuanya"}:
            try:
                enabled = parse_smart_home_action(action)
                set_all_smart_home_relays(owner_id, enabled)
                status = "dinyalakan" if enabled else "dimatikan"
                response = {"success": True, "message": f"Semua perangkat smarthome virtual berhasil {status}."}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response

        if normalized in {"simulasi", "simulasi smarthome", "mode simulasi", "virtual smarthome", "smarthome virtual", "rumah pintar virtual"}:
            try:
                enabled = parse_smart_home_action(action)
                store.set_feature_setting(owner_id, "virtual_smarthome_enabled", enabled)
                status = "diaktifkan" if enabled else "dinonaktifkan"
                extra = " Perangkat simulasi virtual siap dikontrol." if enabled else " Mode beralih ke Relay Nyata fisik."
                response = {"success": True, "message": f"Simulasi Smart Home Virtual berhasil {status}.{extra}", "virtual_smarthome_enabled": enabled}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response

        channel, error = resolve_smart_home_target(target)
        if error or channel is None:
            response = {"success": False, "message": error or "Target tidak valid."}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        try:
            enabled = parse_smart_home_action(action)
            set_smart_home_relay(owner_id, channel, enabled)
            room_name = smart_home_room_name(channel)
            status = "ON" if enabled else "OFF"
            extra = " Alarm aktif." if channel == 6 and enabled else ""
            response = {"success": True, "message": f"{room_name} berhasil diubah menjadi {status} di simulator virtual.{extra}", "channel": channel, "room": room_name, "state": enabled}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP control smart home room")
            return {"success": False, "message": "Gagal mengubah relay simulator."}

    @mcp_server.tool()
    def get_relay_status() -> dict:
        """
        Baca status semua relay di simulasi smarthome virtual.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "relays": {}}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan get_real_relay_status.", "relays": {}}
            record_mcp_tool_history(owner_id, "get_relay_status", "status relay", {}, response)
            return response
        response = {"success": True, "message": "Status simulator smarthome virtual berhasil dibaca.", "relays": smart_home_status(owner_id)}
        record_mcp_tool_history(owner_id, "get_relay_status", "status relay", {}, response)
        return response

    @mcp_server.tool()
    def all_relays_on() -> dict:
        """
        Nyalakan semua relay di simulasi smarthome virtual sekaligus.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan all_real_relays_on."}
            record_mcp_tool_history(owner_id, "all_relays_on", "nyalakan semua relay", {}, response)
            return response
        set_all_smart_home_relays(owner_id, True)
        response = {"success": True, "message": "Semua perangkat smarthome virtual berhasil dinyalakan."}
        record_mcp_tool_history(owner_id, "all_relays_on", "nyalakan semua relay", {}, response)
        return response

    @mcp_server.tool()
    def all_relays_off() -> dict:
        """
        Matikan semua relay di simulasi smarthome virtual sekaligus, termasuk alarm dan AC.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan all_real_relays_off."}
            record_mcp_tool_history(owner_id, "all_relays_off", "matikan semua relay", {}, response)
            return response
        set_all_smart_home_relays(owner_id, False)
        response = {"success": True, "message": "Semua perangkat smarthome virtual berhasil dimatikan."}
        record_mcp_tool_history(owner_id, "all_relays_off", "matikan semua relay", {}, response)
        return response

    @mcp_server.tool()
    def set_smarthome_simulation_mode(action: str) -> dict:
        """
        Mengaktifkan atau menonaktifkan mode Simulasi Smart Home Virtual.
        Gunakan tool ini jika pengguna meminta untuk mengaktifkan, menyalakan, mematikan, menonaktifkan simulasi smarthome/virtual, atau beralih antara simulasi dan relay fisik nyata.

        Args:
            action: Gunakan "aktifkan", "nyalakan", "fungsikan", "on" untuk mengaktifkan simulasi virtual, atau "nonaktifkan", "matikan", "off" untuk mematikan simulasi (beralih ke Relay Nyata fisik).
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        try:
            enabled = parse_smart_home_action(action)
            store.set_feature_setting(owner_id, "virtual_smarthome_enabled", enabled)
            mode_text = "diaktifkan" if enabled else "dinonaktifkan"
            extra = " Sekarang Xiaozhi dapat mengontrol perangkat di denah simulasi virtual." if enabled else " Mode beralih ke Relay Nyata fisik ESP32."
            response = {
                "success": True,
                "message": f"Simulasi Smart Home Virtual berhasil {mode_text}.{extra}",
                "virtual_smarthome_enabled": enabled,
            }
            record_mcp_tool_history(owner_id, "set_smarthome_simulation_mode", f"mode simulasi {action}", {"action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "set_smarthome_simulation_mode", f"mode simulasi {action}", {"action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP set_smarthome_simulation_mode")
            return {"success": False, "message": "Gagal mengubah status mode simulasi smart home."}

    @mcp_server.tool()
    def control_real_relay_by_voice(user_message: str) -> dict:
        """
        Kontrol Relay Nyata fisik ESP32/8266 dll melalui API polling berdasarkan kalimat suara user.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        Gunakan untuk perintah yang cocok dengan daftar perintah suara Relay Nyata,
        misalnya "nyalakan lampu kamar" atau "matikan lampu kamar".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import (
            control_all_real_relays,
            control_real_relay,
        )
        from xiaozhi.services.relay_matching import match_real_relay_actions
        matches = match_real_relay_actions(owner_id, user_message)
        if not matches:
            rooms = store.list_relay_rooms(owner_id)
            available_labels = [
                f"{relay.get('nama_relay', '')} ({room.get('nama_tempat', '')})"
                for room in rooms
                for relay in room.get("relays", [])
                if relay.get("nama_relay")
            ][:12]
            hint = f" Perangkat tersimpan: {', '.join(available_labels)}." if available_labels else ""
            response = {"success": False, "message": f"Perintah suara tidak cocok dengan Relay Nyata yang tersimpan.{hint}"}
            record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message}, response)
            return response
        if len(matches) == 1 and matches[0].get("ambiguous"):
            ambiguous_match = matches[0]
            response = {
                "success": False,
                "ambiguous": True,
                "message": ambiguous_match["message"],
                "candidates": [
                    {
                        "room": c["room"].get("nama_tempat", ""),
                        "relay": c["relay"].get("nama_relay", ""),
                        "relay_number": c["relay"].get("relay_number"),
                    }
                    for c in ambiguous_match.get("candidates", [])
                ],
            }
            record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "ambiguous": True}, response)
            return response
        if len(matches) == 1 and matches[0].get("is_all"):
            matched = matches[0]
            target_room = matched.get("room")
            target_room_id = target_room["id"] if target_room else None
            try:
                response = control_all_real_relays(owner_id, matched["command"], room_id=target_room_id, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "all": True, "room_id": target_room_id, "command": matched["command"]}, response)
                return response
            except Exception:
                logger.exception("Error MCP real relay batch")
                return {"success": False, "message": "Gagal menjalankan kontrol seluruh relay."}
        if len(matches) == 1:
            matched = matches[0]
            room = matched["room"]
            relay = matched["relay"]
            command = matched["command"]
            try:
                response = control_real_relay(owner_id, room, relay, command, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, response)
                return response
            except Exception:
                logger.exception("Error MCP real relay")
                return {"success": False, "message": "Gagal membuat antrean perintah API Relay Nyata."}

        results = []
        any_error = None
        for item in matches:
            room = item["room"]
            relay = item["relay"]
            command = item["command"]
            try:
                res = control_real_relay(owner_id, room, relay, command, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, res)
                results.append(res)
            except ValueError as exc:
                any_error = str(exc)
                res = {"success": False, "message": any_error, "room": room.get("nama_tempat", ""), "relay": relay.get("nama_relay", "")}
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, res)
                results.append(res)
            except Exception:
                logger.exception("Error MCP real relay compound")
                return {"success": False, "message": "Gagal membuat antrean perintah API Relay Nyata."}

        all_ok = all(r.get("success") for r in results)
        summary_parts = [r.get("message", "") for r in results if r.get("message")]
        return {
            "success": all_ok,
            "multi": True,
            "count": len(results),
            "message": " ".join(summary_parts) if summary_parts else (any_error or "Perintah multi-relay diproses."),
            "results": results,
        }

    @mcp_server.tool()
    def get_real_relay_status() -> dict:
        """
        Baca status Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "relays": []}
        if store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Relay Nyata sedang nonaktif karena Simulasi Smart Home Virtual aktif.", "relays": []}
            record_mcp_tool_history(owner_id, "get_real_relay_status", "status relay nyata", {}, response)
            return response
        from xiaozhi.services.relay_control import real_relay_status_payload
        response = {"success": True, "message": "Status Relay Nyata berhasil dibaca.", **real_relay_status_payload(owner_id)}
        record_mcp_tool_history(owner_id, "get_real_relay_status", "status relay nyata", {}, response)
        return response

    @mcp_server.tool()
    def all_real_relays_on() -> dict:
        """
        Nyalakan semua Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import control_all_real_relays
        try:
            response = control_all_real_relays(owner_id, "ON")
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
        except Exception:
            logger.exception("Error MCP semua relay nyata ON")
            response = {"success": False, "message": "Gagal membuat antrean semua Relay Nyata ON."}
        record_mcp_tool_history(owner_id, "all_real_relays_on", "nyalakan semua relay nyata", {}, response)
        return response

    @mcp_server.tool()
    def all_real_relays_off() -> dict:
        """
        Matikan semua Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import control_all_real_relays
        try:
            response = control_all_real_relays(owner_id, "OFF")
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
        except Exception:
            logger.exception("Error MCP semua relay nyata OFF")
            response = {"success": False, "message": "Gagal membuat antrean semua Relay Nyata OFF."}
        record_mcp_tool_history(owner_id, "all_real_relays_off", "matikan semua relay nyata", {}, response)
        return response
