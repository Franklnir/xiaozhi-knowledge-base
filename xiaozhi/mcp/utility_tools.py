import logging

from xiaozhi.core.utils import normalize_mac_address
from xiaozhi.mcp.context import (
    mcp_active_mac_ctx,
    mcp_active_owner_ctx,
    mcp_active_slot_ctx,
)

logger = logging.getLogger("xiaozhi.mcp.tools")

_CONNECT_MCP_HINT = (
    "Buka xiaozhiscig.biz.id, masuk ke menu MCP, lalu salin endpoint MCP dari "
    "xiaozhi.me ke slot yang tersedia. Setelah MCP terhubung, ulangi perintahnya."
)


def register_utility_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def get_mcp_connection_status(slot: int = 0) -> dict:
        """Cek koneksi MCP milik akun aktif. Slot 0 menampilkan semua slot, atau pilih 1-3.

        Gunakan untuk menjawab pertanyaan status koneksi, kapan slot terakhir terhubung,
        atau alasan koneksi gagal. Panggilan memerlukan sesi MCP yang masih aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if not owner_id:
            return {
                "success": False,
                "connected": False,
                "message": "Belum ada koneksi Xiaozhi aktif.",
                "instructions": _CONNECT_MCP_HINT,
            }
        if slot not in (0, 1, 2, 3):
            return {"success": False, "message": "Pilih slot 1-3, atau 0 untuk semua slot."}
        from xiaozhi.services.mcp_service import get_mcp_slot_diagnostics
        result = get_mcp_slot_diagnostics(owner_id, store, slot)
        slots = result.get("slots", []) if isinstance(result, dict) else []
        active_slot = int(slot or mcp_active_slot_ctx.get() or 1)
        token_info = store.get_xiaozhi_token_info(owner_id, slot=active_slot) or {}
        board_mac = (
            mcp_active_mac_ctx.get()
            or token_info.get("board_mac", "")
            or ""
        )
        connected = any(s.get("status") == "connected" for s in slots)
        result["connected"] = connected
        result["board_mac"] = board_mac
        result["active_slot"] = active_slot
        if not connected:
            result["message"] = "MCP belum terhubung ke server XiaoZhi."
            result["instructions"] = _CONNECT_MCP_HINT
        elif not board_mac:
            result["message"] = "MCP terhubung, tetapi MAC board belum terkunci."
            result["instructions"] = (
                "Panggil tool bind_device_mac. Jika MAC belum diketahui, panggil "
                "tool perangkat self.system.get_mac_address terlebih dahulu."
            )
        else:
            result["message"] = f"MCP terhubung dan MAC {board_mac} sudah terkunci."
            result["instructions"] = "Tidak ada tindakan tambahan."
        return result

    @mcp_server.tool()
    def bind_device_mac(mac: str = "") -> dict:
        """Kunci MAC address board ESP32 ke akun dan slot MCP yang sedang aktif.

        Gunakan saat pengguna meminta agar board dikenali server, misalnya:
        "kunci MAC saya", "daftarkan perangkat ini", atau saat playlist Cloud
        menampilkan pesan bahwa perangkat belum terhubung ke akun.

        Jika MAC belum diketahui, panggil tool perangkat
        self.system.get_mac_address terlebih dahulu, lalu kirim hasilnya ke tool ini.

        Args:
            mac: MAC board format AA:BB:CC:DD:EE:FF. Boleh kosong jika konteks MCP
                 sudah membawa MAC board.
        """
        owner_id = mcp_active_owner_ctx.get()
        if not owner_id:
            return {
                "success": False,
                "connected": False,
                "message": "MCP belum terhubung ke server XiaoZhi.",
                "instructions": _CONNECT_MCP_HINT,
            }

        slot = int(mcp_active_slot_ctx.get() or 1)
        target_mac = normalize_mac_address(mac or mcp_active_mac_ctx.get() or "")
        if not target_mac:
            response = {
                "success": False,
                "connected": True,
                "active_slot": slot,
                "message": "MAC board belum diketahui.",
                "instructions": (
                    "Panggil tool perangkat self.system.get_mac_address, lalu panggil "
                    "bind_device_mac dengan MAC tersebut."
                ),
            }
            record_mcp_tool_history(owner_id, "bind_device_mac", "", {"mac": ""}, response)
            return response

        token_info = store.get_xiaozhi_token_info(owner_id, slot=slot)
        if not token_info:
            response = {
                "success": False,
                "connected": True,
                "active_slot": slot,
                "message": f"Slot MCP {slot} belum tersimpan.",
                "instructions": _CONNECT_MCP_HINT,
            }
            record_mcp_tool_history(owner_id, "bind_device_mac", target_mac, {"mac": target_mac}, response)
            return response

        result = store.bind_board_to_slot(
            owner_id,
            slot=slot,
            device_mac=target_mac,
            request_id="voice_bind_mac",
        )
        if result.get("success"):
            mcp_active_mac_ctx.set(target_mac)
            response = {
                "success": True,
                "connected": True,
                "active_slot": slot,
                "board_mac": target_mac,
                "is_locked": True,
                "message": f"MAC {target_mac} berhasil dikunci ke slot MCP {slot}.",
                "instructions": "Buka kembali Cloud Music di perangkat; playlist akan memuat.",
            }
        else:
            response = {
                "success": False,
                "connected": True,
                "active_slot": slot,
                "board_mac": target_mac,
                "message": result.get("detail") or "Gagal mengunci MAC board.",
                "current_mac": result.get("current_mac", ""),
                "is_locked": result.get("is_locked", False),
                "instructions": (
                    "Jika slot sudah terkunci ke board lain, lepaskan board lama dari "
                    "halaman MCP terlebih dahulu, lalu ulangi."
                ),
            }
        record_mcp_tool_history(owner_id, "bind_device_mac", target_mac, {"mac": target_mac}, response)
        return response

    @mcp_server.tool()
    def set_reminder(text: str) -> dict:
        """
        Set pengingat/alarm via perintah suara.
        Gunakan tool ini saat user ingin diingatkan sesuatu pada waktu tertentu.
        Format: "ingatkan saya jam 3 sore untuk minum obat" atau "dalam 30 menit ingatkan saya meeting"

        Args:
            text: Kalimat lengkap berisi waktu dan pesan pengingat.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.reminder_service import add_reminder
        result = add_reminder(store, owner_id, text)
        if owner_id:
            record_mcp_tool_history(owner_id, "set_reminder", text, {"text": text}, result)
        return result

    @mcp_server.tool()
    def list_reminders(period: str = "semua") -> dict:
        """Lihat pengingat yang masih terjadwal untuk akun aktif.

        Args:
            period: 'hari_ini', 'besok', atau 'semua'. Waktu ditampilkan dalam WIB.
        """
        owner_id = mcp_active_owner_ctx.get()
        if not owner_id:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        period = period.strip().lower().replace(" ", "_")
        if period not in ("hari_ini", "besok", "semua"):
            return {"success": False, "message": "Pilih hari_ini, besok, atau semua."}
        if not hasattr(store, "list_reminders"):
            return {"success": False, "message": "Penyimpanan ini belum mendukung pengingat."}
        from xiaozhi.services.reminder_service import list_reminders as read_reminders
        return {"success": True, "period": period, "reminders": read_reminders(store, owner_id, period)}

    @mcp_server.tool()
    def cancel_reminder(reminder_id: str) -> dict:
        """Batalkan satu pengingat yang masih terjadwal atas permintaan pengguna.

        Jika pengguna menyebut pesan atau jam, panggil list_reminders untuk mencari ID.
        Jika ada beberapa pilihan yang cocok, tanyakan pengingat mana yang dimaksud.
        """
        owner_id = mcp_active_owner_ctx.get()
        if not owner_id:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not hasattr(store, "delete_reminder"):
            return {"success": False, "message": "Penyimpanan ini belum mendukung pengingat."}
        reminder_id = reminder_id.strip()
        if not reminder_id or len(reminder_id) > 64:
            return {"success": False, "message": "Pilih ID pengingat yang valid dari daftar."}
        from xiaozhi.services.reminder_service import cancel_reminder as cancel_pending_reminder
        if not cancel_pending_reminder(store, owner_id, reminder_id):
            return {"success": False, "message": "Pengingat aktif tidak ditemukan atau sudah diproses."}
        return {"success": True, "message": "Pengingat berhasil dibatalkan.", "reminder_id": reminder_id}

    @mcp_server.tool()
    def calculate(expression: str) -> dict:
        """
        Hitung ekspresi matematika.
        Gunakan tool ini saat user bertanya hitung-hitungan, konversi, atau operasi matematika.
        Contoh: "berapa 15% dari 250000", "akar dari 144", "konversi 100 fahrenheit ke celsius"

        Args:
            expression: Ekspresi matematika atau pertanyaan hitungan.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.calculator_service import safe_eval
        result = safe_eval(expression)
        if owner_id:
            record_mcp_tool_history(owner_id, "calculate", expression, {"expression": expression}, result)
        return result

    @mcp_server.tool()
    def translate_text(text: str, target_lang: str = "en") -> dict:
        """
        Terjemahkan teks ke bahasa lain.
        Gunakan tool ini saat user minta terjemahan.
        Contoh: "terjemahkan good morning ke Indonesia", "translate selamat pagi to English"

        Args:
            text: Teks yang akan diterjemahkan.
            target_lang: Bahasa target (id/en/ja/ko/zh/ar/fr/de/es/ru). Default: en.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.translator_service import translate_text as do_translate
        result = do_translate(text, target_lang)
        if owner_id:
            record_mcp_tool_history(owner_id, "translate_text", text, {"text": text, "target": target_lang}, result)
        return result

    # ── Educational & Study Tools ──────────────────────────────────────────

    @mcp_server.tool()
    def solve_study_problem(problem_statement: str, subject: str = "") -> dict:
        """
        Selesaikan soal pelajaran sekolah atau tugas kuliah secara sistematis dan mendidik (step-by-step).
        Gunakan tool ini saat user memberikan soal matematika, fisika, kimia, ekonomi, logika, atau algoritma.
        Tool ini memberikan kerangka kerja bertahap:
        1. Identifikasi Diketahui & Ditanyakan
        2. Rumus/Teori Dasar
        3. Langkah Pengerjaan dan Perhitungan Bertahap
        4. Jawaban Akhir (dengan satuan SI)
        5. Tips agar tidak keliru di soal serupa

        Args:
            problem_statement: Pernyataan soal atau teks pertanyaan lengkap.
            subject: Bidang ilmu/mata kuliah opsional (misal: "Fisika", "Matematika", "Kimia", "Ekonomi").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import solve_study_problem_handler
        result = solve_study_problem_handler(problem_statement, subject)
        if owner_id:
            record_mcp_tool_history(owner_id, "solve_study_problem", problem_statement, {"problem_statement": problem_statement, "subject": subject}, result)
        return result

    @mcp_server.tool()
    def explain_concept(concept: str, subject: str = "") -> dict:
        """
        Jelaskan konsep rumit atau istilah abstrak dengan 2 tingkat pemahaman:
        1. Definisi Akademik Resmi (cocok untuk ujian/tugas/skripsi)
        2. Analogi Sederhana Dunia Nyata (ELI5 - Explain Like I'm 5)
        3. Contoh Penerapan Nyata

        Args:
            concept: Nama konsep atau topik yang ingin dipahami (misal: "Polymorphism", "Hukum Termodinamika 2", "Inflasi").
            subject: Bidang keilmuan opsional (misal: "Informatika", "Fisika", "Ekonomi").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import explain_concept_handler
        result = explain_concept_handler(concept, subject)
        if owner_id:
            record_mcp_tool_history(owner_id, "explain_concept", concept, {"concept": concept, "subject": subject}, result)
        return result

    @mcp_server.tool()
    def quiz_me(topic: str, action: str = "get_question", user_answer: str = "", question_id: str = "") -> dict:
        """
        Partner belajar interaktif untuk menguji pemahaman materi kuliah atau sekolah.
        Gunakan tool ini saat user minta dites/kuis, atau saat user menjawab pertanyaan kuis sebelumnya.

        Args:
            topic: Topik atau bab materi (misal: "Hukum Newton", "Struktur Sel", "Basis Data").
            action: "get_question" untuk meminta soal baru, atau "check_answer" untuk mengevaluasi jawaban user.
            user_answer: Jawaban yang diucapkan user jika action="check_answer".
            question_id: ID atau ringkasan soal terkait opsional.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import quiz_me_handler
        result = quiz_me_handler(topic, action, user_answer, question_id)
        if owner_id:
            query = f"{topic} ({action})"
            record_mcp_tool_history(owner_id, "quiz_me", query, {"topic": topic, "action": action, "user_answer": user_answer}, result)
        return result

    @mcp_server.tool()
    def lookup_formula(topic_or_keyword: str) -> dict:
        """
        Kamus cepat rumus sains (Fisika, Matematika, Kimia, Ekonomi) beserta lambang variabel dan satuan internasional (SI).
        Gunakan tool ini saat user menanyakan rumus tertentu. Contoh: "rumus gaya lorentz", "rumus elastisitas permintaan", "rumus abc".

        Args:
            topic_or_keyword: Nama rumus, fenomena, atau kata kunci terkait.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import lookup_formula_handler
        result = lookup_formula_handler(topic_or_keyword)
        if owner_id:
            record_mcp_tool_history(owner_id, "lookup_formula", topic_or_keyword, {"topic_or_keyword": topic_or_keyword}, result)
        return result

    @mcp_server.tool()
    def academic_english_helper(text: str, mode: str = "all") -> dict:
        """
        Pengecek tata bahasa (grammar) dan peningkatan kosa kata akademik (academic vocabulary) untuk tugas/paper bahasa Inggris.
        Gunakan tool ini saat user ingin mengecek apakah kalimatnya benar secara grammar atau meminta sinonim yang lebih formal/akademis.

        Args:
            text: Kalimat bahasa Inggris yang ingin diperiksa.
            mode: "all", "grammar_check", atau "vocab_upgrade".
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import academic_english_helper_handler
        result = academic_english_helper_handler(text, mode)
        if owner_id:
            record_mcp_tool_history(owner_id, "academic_english_helper", text, {"text": text, "mode": mode}, result)
        return result

    # ── Realtime Utility & Public Info Tools ───────────────────────────────

    @mcp_server.tool()
    def convert_currency(amount: float, from_currency: str = "USD", to_currency: str = "IDR") -> dict:
        """
        Konversi nilai mata uang asing ke Rupiah (IDR) atau mata uang lainnya secara realtime.
        Contoh: "150 dollar berapa rupiah", "1000 yen ke idr", "50 euro ke usd".

        Args:
            amount: Jumlah uang numerik (misal: 100, 25000).
            from_currency: Kode mata uang asal (misal: USD, EUR, JPY, SGD, MYR, SAR). Default: USD.
            to_currency: Kode mata uang tujuan (misal: IDR, USD). Default: IDR.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.external_info_service import convert_currency_data
        result = convert_currency_data(amount, from_currency, to_currency)
        if owner_id:
            query = f"{amount} {from_currency} ke {to_currency}"
            record_mcp_tool_history(owner_id, "convert_currency", query, {"amount": amount, "from_currency": from_currency, "to_currency": to_currency}, result)
        return result

    @mcp_server.tool()
    def lookup_kbbi(word: str) -> dict:
        """
        Cari arti kata baku, definisi resmi, atau ejaan kata dalam Kamus Besar Bahasa Indonesia (KBBI).
        Contoh: "apa arti kata resiliensi", "definisi pragmatis menurut kbbi".

        Args:
            word: Kata bahasa Indonesia yang ingin dicari artinya.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.external_info_service import lookup_kbbi_data
        result = lookup_kbbi_data(word)
        if owner_id:
            record_mcp_tool_history(owner_id, "lookup_kbbi", word, {"word": word}, result)
        return result

    @mcp_server.tool()
    def search_wikipedia(query: str, lang: str = "id") -> dict:
        """
        Cari ringkasan ensiklopedis resmi dari Wikipedia (tokoh, peristiwa sejarah, konsep sains, geografi, dll).
        Gunakan tool ini saat user bertanya "siapa itu ...", "sejarah ...", atau meminta penjelasan ensiklopedia terverifikasi.

        Args:
            query: Topik atau entitas yang dicari (misal: "B. J. Habibie", "Lubang hitam", "Revolusi Industri").
            lang: Bahasa artikel Wikipedia ("id" untuk Indonesia, "en" untuk Inggris). Default: "id".
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.external_info_service import search_wikipedia_data
        result = search_wikipedia_data(query, lang)
        if owner_id:
            record_mcp_tool_history(owner_id, "search_wikipedia", query, {"query": query, "lang": lang}, result)
        return result

    @mcp_server.tool()
    def get_earthquake_info() -> dict:
        """
        Dapatkan informasi gempa bumi terkini (magnitudo 5.0 ke atas) resmi dari BMKG Indonesia.
        Menyajikan data: tanggal, jam, magnitudo, kedalaman, pusat gempa, wilayah dirasakan, dan potensi tsunami.
        Gunakan tool ini saat user bertanya tentang info gempa bumi terbaru di Indonesia.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.external_info_service import get_earthquake_data
        result = get_earthquake_data()
        if owner_id:
            record_mcp_tool_history(owner_id, "get_earthquake_info", "gempa bumi terkini", {}, result)
        return result

    @mcp_server.tool()
    def get_weather_bmkg(city: str) -> dict:
        """
        Cek cuaca realtime dan prakiraan suhu hari ini untuk kota atau wilayah tertentu.
        Menyajikan: suhu saat ini (°C), kondisi cuaca (cerah, berawan, hujan), kecepatan angin, dan estimasi suhu min/max.
        Contoh: "cuaca di Jakarta hari ini", "bagaimana cuaca di Bandung", "apakah Surabaya hujan".

        Args:
            city: Nama kota atau kabupaten (misal: "Jakarta", "Bandung", "Surabaya", "Yogyakarta", "Medan").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.external_info_service import get_weather_data
        result = get_weather_data(city)
        if owner_id:
            record_mcp_tool_history(owner_id, "get_weather_bmkg", city, {"city": city}, result)
        return result

    # ── Advanced Philosophical, Psychological, & IT Specialist Tools ───────

    @mcp_server.tool()
    def detect_logical_fallacy(argument: str, context: str = "") -> dict:
        """
        Deteksi cacat logika (logical fallacy) dan analisis kesesatan berpikir dalam argumen, opini, debat, atau tulisan.
        Mengidentifikasi Ad Hominem, Straw Man, False Dilemma, Slippery Slope, Circular Reasoning, Post Hoc, Bandwagon, Whataboutism, dll.
        Gunakan tool ini saat user meminta analisis logika, debat, menguji argumen seseorang, atau bertanya apakah suatu pernyataan itu sesat pikir.

        Args:
            argument: Kalimat, kutipan argumen, atau premis yang ingin diuji logikanya.
            context: Topik debat atau latar belakang pembicaraan opsional.
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import detect_logical_fallacy_handler
        result = detect_logical_fallacy_handler(argument, context)
        if owner_id:
            record_mcp_tool_history(owner_id, "detect_logical_fallacy", argument, {"argument": argument, "context": context}, result)
        return result

    @mcp_server.tool()
    def identify_cognitive_bias(statement_or_scenario: str, context: str = "") -> dict:
        """
        Identifikasi bias kognitif dan distorsi pola pikir psikologis dalam situasi, keputusan, atau perasaan seseorang.
        Menganalisis Confirmation Bias, Dunning-Kruger, Sunk Cost Fallacy, Catastrophizing, Overgeneralization, Fundamental Attribution Error, dll.
        Menyediakan teknik pembingkaian ulang (CBT Cognitive Reframing) dan pertanyaan refleksi diri sokratik.

        Args:
            statement_or_scenario: Cerita, keluhan, pola pikir, atau skenario pengambilan keputusan yang ingin dibedah.
            context: Konteks situasi (misal: "Karir", "Hubungan", "Investasi", "Kecemasan Belajar").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import identify_cognitive_bias_handler
        result = identify_cognitive_bias_handler(statement_or_scenario, context)
        if owner_id:
            record_mcp_tool_history(owner_id, "identify_cognitive_bias", statement_or_scenario, {"statement": statement_or_scenario, "context": context}, result)
        return result

    @mcp_server.tool()
    def it_code_and_architecture_helper(query_or_code: str, topic_type: str = "auto") -> dict:
        """
        Panduan ahli untuk dunia IT, Pemrograman, Rekayasa Perangkat Lunak, dan Arsitektur Sistem.
        Mencakup:
        1. Analisis error & debugging kode (root cause analysis, Big-O, fix yang aman).
        2. Design Patterns (GoF: Singleton, Factory, Observer, Strategy, Repository Pattern, Clean Architecture).
        3. Database & Skalabilitas (SQL vs NoSQL, Indexing, Caching Redis, Sharding).
        4. DevOps, Terminal & Command Line (Docker, Git, Linux shell, Regex).

        Args:
            query_or_code: Potongan kode yang error, rancangan arsitektur yang ingin didiskusikan, perintah shell/regex, atau pertanyaan teknis IT.
            topic_type: "auto", "code_debug", "architecture_patterns", "database_design", atau "cli_devops". Default: "auto".
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.study_service import it_code_and_architecture_helper_handler
        result = it_code_and_architecture_helper_handler(query_or_code, topic_type)
        if owner_id:
            record_mcp_tool_history(owner_id, "it_code_and_architecture_helper", query_or_code, {"query_or_code": query_or_code, "topic_type": topic_type}, result)
        return result

    # ── Spiritual, Prayers, & Multireligion Scripture Tools ────────────────

    @mcp_server.tool()
    def lookup_scripture_and_verse(religion: str = "", book_or_surah: str = "", verse_or_chapter: str = "", query: str = "") -> dict:
        """
        Cari nama surat, kitab suci, pasal, dan ayat dari agama manapun (Islam, Kristen, Katolik, Hindu, Buddha, Konghucu, Yahudi).
        Menyajikan: nama surat/kitab, nomor ayat, teks lafal/transliterasi asli, terjemahan resmi bahasa Indonesia, dan hikmah spiritualnya.
        Contoh: "baca ayat kursi", "ayat mazmur 23", "bhagavad gita 2.47", "bait pertama dhammapada", "sabda suci lun yu", "shema yisrael".

        Args:
            religion: Nama agama opsional ("Islam", "Kristen", "Katolik", "Hindu", "Buddha", "Konghucu", "Yahudi").
            book_or_surah: Nama surat atau kitab (misal: "Al-Baqarah", "Mazmur", "Bhagavad Gita", "Dhammapada", "Lun Yu", "Torah").
            verse_or_chapter: Nomor ayat atau pasal (misal: "255", "23", "2.47", "1").
            query: Kata kunci pencarian bebas (misal: "Ayat Kursi", "Kidung Kasih", "Karma Yoga").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.religious_service import lookup_scripture_and_verse_handler
        result = lookup_scripture_and_verse_handler(religion, book_or_surah, verse_or_chapter, query)
        if owner_id:
            q_str = f"{religion} {book_or_surah} {verse_or_chapter} {query}".strip()
            record_mcp_tool_history(owner_id, "lookup_scripture_and_verse", q_str, {"religion": religion, "book_or_surah": book_or_surah, "verse_or_chapter": verse_or_chapter, "query": query}, result)
        return result

    @mcp_server.tool()
    def get_prayer_and_worship_guide(religion: str = "", ritual_or_prayer_name: str = "", occasion: str = "") -> dict:
        """
        Bimbingan doa sehari-hari dan panduan langkah demi langkah tata cara ibadah/ritual untuk semua agama (Islam, Kristen, Katolik, Hindu, Buddha, Konghucu, Yahudi).
        Mencakup:
        1. Islam: Tata cara Sholat 5 waktu, wudhu, doa kedua orang tua, doa sapu jagat, dzikir.
        2. Kristen & Katolik: Doa Bapa Kami, Doa Salam Maria, Tata Ibadah Kebaktian Minggu, Liturgi Misa Kudus.
        3. Hindu: Puja Tri Sandhya (Bait 1-6), Panca Sembah (Kramaning Sembah).
        4. Buddha: Kebaktian Puja Bakti, penghormatan Triratna (Namo Tassa), Paritta, Meditasi Anapanasati.
        5. Konghucu: Tata cara sembahyang Tian (memegang dupa/hio, sujud Gui/Kou), doa kebajikan.
        6. Yahudi: Doa Shabbat (Kiddush), Modeh Ani (doa bangun pagi).

        Args:
            religion: Nama agama ("Islam", "Kristen", "Katolik", "Hindu", "Buddha", "Konghucu", "Yahudi").
            ritual_or_prayer_name: Nama doa atau ibadah (misal: "tata cara sholat", "doa bapa kami", "tri sandhya", "puja bakti", "sembahyang dupa", "shabbat").
            occasion: Waktu/momen khusus opsional (misal: "pagi hari", "menjelang tidur", "makan", "ibadah mingguan").
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.religious_service import get_prayer_and_worship_guide_handler
        result = get_prayer_and_worship_guide_handler(religion, ritual_or_prayer_name, occasion)
        if owner_id:
            q_str = f"{religion} {ritual_or_prayer_name} {occasion}".strip()
            record_mcp_tool_history(owner_id, "get_prayer_and_worship_guide", q_str, {"religion": religion, "ritual_or_prayer_name": ritual_or_prayer_name, "occasion": occasion}, result)
        return result

    @mcp_server.tool()
    def scrape_webpage(url: str, max_chars: int = 4000) -> dict:
        """
        Baca dan ambil konten teks bersih secara realtime dari:
        1. Link website / artikel / berita internet (otomatis dibersihkan dari iklan dan noise).
        2. Dokumen PDF online (ekstraksi teks dokumen modul per halaman).
        3. Video YouTube edukasi (otomatis mengambil transkrip percakapan / subtitle video).
        Gunakan tool ini saat user memberikan link/URL (https://...) atau meminta membaca, merangkum,
        atau mengekstrak isi dari suatu halaman web, PDF, atau video YouTube.

        Args:
            url: URL publik halaman web, PDF, atau YouTube yang ingin dibaca (misal: "https://id.wikipedia.org/wiki/Kecerdasan_buatan" atau "https://www.youtube.com/watch?v=...").
            max_chars: Batas maksimal karakter teks yang diekstrak (default: 4000).
        """
        owner_id = mcp_active_owner_ctx.get()
        from xiaozhi.services.scraper_service import scrape_url
        res = scrape_url(url, max_length=max_chars)
        if owner_id:
            record_mcp_tool_history(owner_id, "scrape_webpage", url, {"url": url, "max_chars": max_chars}, res)
        if not res.get("success"):
            return {
                "success": False,
                "message": f"Gagal membaca link: {res.get('error')}",
                "url": url
            }
        return {
            "success": True,
            "message": "Konten halaman web berhasil diambil.",
            "instruksi_xiaozhi": (
                "Pahami dan jelaskan isi artikel/dokumen/transkrip ini secara lengkap, terstruktur (poin-poin penting), "
                "dan mudah dipahami sesuai pertanyaan pengguna berdasarkan data 'isi_konten' di atas."
            ),
            "url": res["url"],
            "judul": res.get("title", ""),
            "deskripsi": res.get("description", ""),
            "jumlah_kata": res.get("word_count", 0),
            "isi_konten": res.get("content", ""),
            "tipe_sumber": res.get("source_type", "web_article"),
            "terpotong": res.get("is_truncated", False)
        }

    @mcp_server.tool()
    def scrape_and_save_to_knowledge(url: str, title: str = "", category: str = "Web Scraping") -> dict:
        """
        Simpan artikel web, dokumen PDF, atau transkrip video YouTube ke Knowledge Base (Database Materi Belajar) milik user.
        PENTING: Gunakan tool ini HANYA jika pengguna secara gamblang/eksplisit meminta untuk MENYIMPAN artikel/link tersebut ke database materi belajar (contoh: 'simpan artikel ini ke materiku', 'masukkan ke database materi').
        Jika pengguna hanya ingin membaca, mengecek, mencari tahu, atau merangkum isi link web/PDF, gunakan tool scrape_webpage (JANGAN gunakan tool ini agar Database Materi Belajar tidak terisi otomatis).

        Args:
            url: Link URL halaman web, dokumen PDF, atau video YouTube yang ingin disimpan.
            title: Judul materi kustom opsional (jika kosong, akan otomatis mengambil judul dari halaman/video/dokumen).
            category: Kategori materi (default: "Web Scraping", otomatis disesuaikan jadi "Dokumen Modul" atau "Video Edukasi").
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif.", "url": url}

        from xiaozhi.services.scraper_service import create_material_from_url
        res = create_material_from_url(url, title=title, category=category)
        if not res.get("success"):
            err_msg = f"Gagal scrape web: {res.get('error', 'Terjadi kesalahan')}"
            if owner_id:
                record_mcp_tool_history(owner_id, "scrape_and_save_to_knowledge", url, {"url": url, "title": title, "category": category}, {"success": False, "message": err_msg})
            return {"success": False, "message": err_msg, "url": url}

        try:
            mat_id = store.add_material(
                owner_id,
                res["title"],
                res.get("category", "Web Scraping"),
                res["content"],
                res.get("keywords", f"web, scraping, {url}"),
                url
            )
            from xiaozhi.services.mcp_service import signal_mcp_reload
            signal_mcp_reload()
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_created", {
                    "action": "create",
                    "material": {
                        "id": mat_id,
                        "title": res["title"],
                        "category": res.get("category", "Web Scraping"),
                        "content": res["content"],
                        "keywords": res.get("keywords", f"web, scraping, {url}"),
                        "api_url": url,
                        "source_type": "web_scraping",
                    },
                    "message": f"Artikel '{res['title']}' berhasil di-scrape dan disimpan ke Knowledge Base.",
                })
            except Exception:
                pass

            ret = {
                "success": True,
                "message": f"Artikel '{res['title']}' berhasil di-scrape dan disimpan ke Knowledge Base (RAG) Anda.",
                "material_id": mat_id,
                "judul": res["title"],
                "kategori": res.get("category", "Web Scraping"),
                "url": url,
                "jumlah_kata": res.get("word_count", 0)
            }
            record_mcp_tool_history(owner_id, "scrape_and_save_to_knowledge", url, {"url": url, "title": title, "category": category}, ret)
            return ret
        except Exception as e:
            logger.exception("Error saving scraped material to knowledge base")
            return {"success": False, "message": f"Gagal menyimpan ke database: {str(e)[:80]}", "url": url}

    @mcp_server.tool()
    def delete_course_material(search_keyword_or_title: str = "", delete_last_scraped: bool = False, material_id: int = 0) -> dict:
        """
        Hapus materi dari database Knowledge Base milik pengguna.
        Gunakan tool ini saat pengguna berkata:
        - "Salah website itu tadi, tolong hapus"
        - "Batalkan materi yang barusan di-scrape"
        - "Hapus materi terakhir"
        - "Hapus materi tentang [judul/topik]"

        Args:
            search_keyword_or_title: Judul atau kata kunci materi yang ingin dihapus.
            delete_last_scraped: Set True jika user meminta membatalkan/menghapus materi web yang baru saja di-scrape.
            material_id: ID spesifik materi jika diketahui (default: 0).
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif."}

        try:
            target_mat = None
            all_mats = store.list_materials(owner_id)

            if material_id and material_id > 0:
                for m in all_mats:
                    if int(m.get("id", 0)) == int(material_id):
                        target_mat = m
                        break
            elif delete_last_scraped or any(kw in search_keyword_or_title.lower() for kw in ["terakhir", "barusan", "tadi", "salah website", "salah web", "batalkan"]):
                # Prioritize last scraped material
                for m in all_mats:
                    if m.get("category") == "Web Scraping" or "Sumber: http" in str(m.get("content", "")):
                        target_mat = m
                        break
                # Fallback to the very last material if no explicit web material
                if not target_mat and all_mats:
                    target_mat = all_mats[0]
            elif search_keyword_or_title.strip():
                clean_kw = search_keyword_or_title.strip().lower()
                for m in all_mats:
                    if clean_kw in str(m.get("title", "")).lower():
                        target_mat = m
                        break
                if not target_mat:
                    searched = store.search_materials(owner_id, clean_kw, limit=3)
                    if searched:
                        target_mat = searched[0]

            if not target_mat:
                return {
                    "success": False,
                    "message": "Tidak ditemukan materi yang cocok untuk dihapus dari Knowledge Base Anda."
                }

            del_id = target_mat["id"]
            del_title = target_mat.get("title", "Materi")
            deleted = store.delete_material(owner_id, del_id)
            if deleted:
                from xiaozhi.services.mcp_service import signal_mcp_reload
                signal_mcp_reload()
                res = {
                    "success": True,
                    "message": f"Materi '{del_title}' (ID: {del_id}) berhasil dihapus secara permanen dari Knowledge Base Anda.",
                    "deleted_id": del_id,
                    "deleted_title": del_title
                }
                record_mcp_tool_history(owner_id, "delete_course_material", f"delete {del_id} {del_title}", {"material_id": del_id, "title": del_title}, res)
                return res
            else:
                return {"success": False, "message": f"Gagal menghapus materi '{del_title}' dari database."}
        except Exception as e:
            logger.exception("Error deleting material via MCP")
            return {"success": False, "message": f"Terjadi kesalahan saat menghapus materi: {str(e)[:80]}"}
