import logging

from xiaozhi.mcp.context import mcp_active_owner_ctx, mcp_active_slot_ctx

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

    from xiaozhi.mcp.conversation_tools import register_conversation_tools
    register_conversation_tools(mcp_server, store, record_mcp_tool_history)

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

    from xiaozhi.mcp.persona_tools import register_persona_tools
    register_persona_tools(mcp_server, store, record_mcp_tool_history)

    from xiaozhi.mcp.relay_tools import register_relay_tools
    register_relay_tools(mcp_server, store, record_mcp_tool_history)
