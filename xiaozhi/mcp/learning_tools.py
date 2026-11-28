"""Research, learning, and language MCP tool registration."""

import logging
import re
import uuid
from typing import Literal

from xiaozhi.mcp.context import mcp_active_owner_ctx, mcp_active_slot_ctx
from xiaozhi.database.research_store import ResearchStore
from xiaozhi.services.research_workspace import research_history_reply, run_research
from xiaozhi.services.scraper_service import (
    conduct_autonomous_research,
    generate_quiz_from_content,
    search_academic_papers_unified,
)
from xiaozhi.services.language_tutor_service import (
    explain_grammar_and_nuance as service_explain_grammar,
    quiz_language_vocabulary as service_quiz_vocabulary,
    save_vocabulary_flashcard as service_save_vocabulary,
    start_conversation_roleplay as service_start_roleplay,
)

logger = logging.getLogger("xiaozhi.mcp.tools")

from xiaozhi.mcp.tool_helpers import (
    _clean_search_query,
    _research_voice_clarification,
)



def register_learning_tools(mcp_server, store, record_mcp_tool_history):
    from xiaozhi.mcp.utility_tools import register_utility_tools
    register_utility_tools(mcp_server, store, record_mcp_tool_history)

    @mcp_server.tool()
    def search_academic_papers(query: str, max_results: int = 3) -> dict:
        """
        Pencarian jurnal ilmiah & paper akademis berbobot tinggi secara instan tanpa batasan paywall.
        Mengintegrasikan database arXiv, Semantic Scholar, dan CrossRef secara real-time.
        Menyajikan: Judul & Tahun terbit, Nama peneliti, Jumlah sitasi (citation count),
        Intisari abstrak penelitian, dan opsi mengunduh/membaca teks lengkap PDF open-access.

        Args:
            query: Kata kunci penelitian (contoh: "edge AI speech recognition on microcontroller", "thermocouple MAX6675 ESP32").
            max_results: Batas jumlah paper yang ditampilkan (default: 3).
        """
        owner_id = mcp_active_owner_ctx.get()
        res = search_academic_papers_unified(query, max_results=max_results)
        if owner_id:
            record_mcp_tool_history(owner_id, "search_academic_papers", query, {"query": query, "max_results": max_results}, res)
        return res

    @mcp_server.tool()
    def autonomous_deep_research(topic_or_question: str, mode: str = "auto", new_topic: bool = False) -> dict:
        """
        Perbarui penelitian aktif. Gunakan new_topic=true hanya saat pengguna meminta judul baru.
        Pada slot kosong, topik pertama memakai judul yang disebut. Untuk nomor tertentu, gunakan
        deep_research_workspace dengan continue. Sebutkan nomor penelitian, sitasi, dan batas sumber.
        Jika ucapan Wi-Fi ambigu, bacakan message dan tunggu klarifikasi. Ganti jaringan perlu konfirmasi.
        Mode auto mencari web, paper, dan YouTube. Minta izin sebelum menyimpan ke Knowledge Base.
        """
        owner_id = mcp_active_owner_ctx.get()
        slot = mcp_active_slot_ctx.get(None)
        request_id = f"req-{uuid.uuid4().hex}"
        try:
            clarification = _research_voice_clarification(topic_or_question)
            if clarification:
                res = {"success": False, "needs_clarification": True, "message": clarification,
                       "request_id": request_id}
            elif owner_id and slot and ResearchStore.supported(store):
                workspace = ResearchStore(store, owner_id, slot)
                command = _clean_search_query(topic_or_question)
                if not new_topic and re.fullmatch(
                    r"(?:lanjutkan|lengkapi|perbarui|teliti lagi)(?: (?:penelitian|topik)(?: ini| tadi)?)?",
                    command.casefold(),
                ):
                    topic = workspace.detail()
                    if not topic:
                        raise ValueError("Sebutkan judul penelitian yang ingin dimulai.")
                    focus = ""
                else:
                    topic = workspace.create_or_find(topic_or_question, reuse_active=not new_topic)
                    focus = command if "last_session" in topic and (
                        " ".join(command.casefold().split()) != topic["title"].casefold()
                    ) else ""
                    topic = workspace.detail(topic["number"])
                res = run_research(workspace, topic, focus, request_id=request_id, mode=mode)
            else:
                res = {**conduct_autonomous_research(topic_or_question, mode=mode), "request_id": request_id}
        except ValueError as exc:
            res = {"success": False, "message": str(exc), "request_id": request_id}
        if owner_id:
            record_mcp_tool_history(owner_id, "autonomous_deep_research", topic_or_question,
                                    {"topic": topic_or_question, "mode": mode, "new_topic": new_topic},
                                    res, request_id=request_id)
        return res

    @mcp_server.tool()
    def deep_research_workspace(
        action: Literal["list", "read", "history", "sources", "evidence", "audit", "compare", "continue", "source", "video"] = "read",
        research_number: int | None = None,
        question: str = "",
        source_number: int | None = None,
        session_number: int | None = None,
        topic_query: str = "",
        record_request_id: str = "",
        compare_session: int | None = None,
        access_status: Literal["all", "errors", "success", "failed", "timeout", "empty"] = "all",
        page: int = 1,
        day: str = "",
        source_numbers: list[int] | None = None,
    ) -> dict:
        """
        Kelola Penelitian Saya tersimpan di akun dan slot aktif. Klarifikasi perintah Wi-Fi yang ambigu.
        read: "apa hasil penelitian tadi", "buka penelitian nomor dua sesi pertama", serta penilaian yang sudah tersimpan.
        history: "bacakan riwayat penelitian nomor dua". day opsional: YYYY-MM-DD, hari ini, atau kemarin (WIB).
        Jika diminta hasil dari hari tertentu, cari sesi dengan history lalu buka sesi yang cocok dengan read.
        sources: "daftar sumber" atau "jelaskan sumber nomor tiga". Isi source_number untuk melihat cuplikan,
        halaman PDF atau timestamp. Isi session_number untuk melihat versi sumber yang tercatat di sesi itu.
        evidence: "apa dasar kesimpulannya", "bandingkan sumber [2] dan [4]", atau "apa yang belum terjawab".
        Isi source_numbers dengan nomor sitasi yang disebut, misalnya [2, 4], dan question bila ada fokus.
        Bandingkan isi cuplikan, sebutkan sitasi per klaim, dan jelaskan perbedaan yang masih perlu diperiksa.
        audit: "akses apa yang gagal", "lamanya berapa", atau "lihat log". Gunakan access_status='errors'
        untuk kegagalan dan habis waktu. Gunakan page untuk membaca lanjutan riwayat, daftar sumber, atau log.
        compare: "apa yang berubah sejak sesi pertama" atau "bandingkan percobaan ulang dengan sesi asal".
        session_number memilih sesi yang dinilai dan compare_session memilih pembanding. Retry memakai sesi asal
        secara otomatis jika pengguna tidak menyebut pembanding.
        list: jumlah dan daftar topik. Isi topic_query dengan judul untuk mencari topik lama.
        Untuk pertanyaan tentang ID permintaan tertentu, isi record_request_id untuk menemukan sesi yang tepat.
        Jawab dari data yang tercatat, utamakan yang ditanya, dan jangan ulangi pencarian saat pengguna bertanya tentang riwayat.
        Gunakan continue untuk mencari informasi baru sebagai sesi lanjutan, dengan fokus opsional pada question.
        Jika question kosong, pakai masukan atau pertanyaan terbuka yang tercatat sebagai fokus lanjutan.
        Gunakan source bersama source_number untuk membaca PDF atau teks dari nomor sitasi tersimpan.
        Gunakan video hanya jika pengguna meminta memutar video penelitian. Pilih source_number dari sitasi
        video yang dimaksud dan teruskan playback_request_id serta playback_choice ke play_confirmed_youtube_video.
        Jika pengguna tidak menyebut nomor, judul, atau ID permintaan, gunakan topik terakhir di slot aktif.
        """
        owner_id, slot = mcp_active_owner_ctx.get(), mcp_active_slot_ctx.get(None)
        request_id = f"req-{uuid.uuid4().hex}"
        if not (owner_id and slot and ResearchStore.supported(store)):
            return {"success": False, "request_id": request_id, "message": "Penyimpanan Penelitian Saya belum tersedia."}
        workspace = ResearchStore(store, owner_id, slot)
        if action == "list":
            count, topics = workspace.list_topics(page=max(1, min(page, 100_000)), title=topic_query[:160])
            return {"success": True, "request_id": request_id, "active_count": count, "topics": [
                {field: topic[field] for field in ("number", "title", "archived", "last_session")}
                for topic in topics
            ]}
        if record_request_id.strip():
            match = workspace.find_run(record_request_id.strip()[:100])
            if (not match or research_number not in {None, match["topic_number"]}
                    or session_number not in {None, match["session_number"]}):
                return {"success": False, "request_id": request_id, "message": "ID permintaan tidak ditemukan untuk penelitian, sesi, atau slot ini."}
            research_number, session_number = match["topic_number"], match["session_number"]
        elif research_number is None and topic_query.strip():
            key = " ".join(topic_query.casefold().split())[:160]
            _, matches = workspace.list_topics(title=key)
            exact = next((item for item in matches if item["title_key"] == key), None)
            if exact or len(matches) == 1:
                research_number = (exact or matches[0])["number"]
            else:
                message = "Ada beberapa topik yang cocok. Pilih nomor penelitian." if matches else "Topik tidak ditemukan pada slot ini."
                return {"success": False, "request_id": request_id, "message": message,
                        "matches": [{"number": item["number"], "title": item["title"]} for item in matches[:8]]}
        topic = workspace.detail(research_number)
        if action in {"read", "history", "sources", "evidence", "audit", "compare"}:
            return {**research_history_reply(workspace, topic, action, session_number=session_number,
                                             source_number=source_number, compare_session=compare_session,
                                             access_status=access_status, page=page, day=day,
                                             source_numbers=source_numbers, question=question),
                    "request_id": request_id}
        if action == "video" and topic and source_number:
            from xiaozhi.services.scraper_service import extract_youtube_video_id
            from xiaozhi.services.youtube_playback_service import remember_playback_choices

            source = next((item for item in topic["sources"]
                           if item["number"] == source_number and item["kind"] == "youtube"), None)
            video_id = extract_youtube_video_id(source["url"]) if source else None
            if not video_id:
                return {"success": False, "request_id": request_id, "message": "Sitasi ini bukan video YouTube."}
            playback_request, choices = remember_playback_choices(owner_id, slot, [{
                "video_id": video_id, "title": source["title"], "channel": source["publisher"], "url": source["url"],
            }])
            return {"success": bool(choices), "request_id": request_id, "source_number": source_number,
                    "playback_request_id": playback_request, "playback_choice": 1,
                    "instruksi_ai": "Lanjutkan ke play_confirmed_youtube_video dengan pilihan pemutaran yang dikembalikan."}
        if action == "video":
            return {"success": False, "request_id": request_id, "message": "Pilih nomor sitasi video yang ingin diputar."}
        if not topic or (action == "source" and not source_number):
            return {"success": False, "request_id": request_id, "message": "Pilih penelitian atau nomor sumber yang tersedia."}
        try:
            return run_research(workspace, topic, question, request_id=request_id,
                                source_number=source_number if action == "source" else None)
        except ValueError as exc:
            return {"success": False, "request_id": request_id, "message": str(exc)}

    @mcp_server.tool()
    def confirm_and_save_research_material(title: str, content: str, url: str = "", category: str = "Penelitian Mandiri", save_confirmed: bool = True) -> dict:
        """
        Simpan materi hasil penelitian otonom atau pencarian ke Knowledge Base pengguna SETELAH pengguna
        memberikan konfirmasi persetujuan (contoh: "ya tolong simpan", "masukkan ke materiku", "simpan materi tadi").

        Args:
            title: Judul materi yang ingin disimpan.
            content: Isi ringkasan penelitian atau dokumen lengkap.
            url: Sumber URL atau link paper/artikel.
            category: Kategori materi (default: "Penelitian Mandiri" atau "Jurnal Ilmiah").
            save_confirmed: Harus bernilai True sebagai bukti persetujuan eksplisit pengguna.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif."}

        if not save_confirmed:
            return {
                "success": False,
                "message": "Penyimpanan dibatalkan karena pengguna belum memberikan konfirmasi persetujuan."
            }

        try:
            clean_title = (title or "Materi Penelitian Mandiri").strip()[:160]
            clean_cat = (category or "Penelitian Mandiri").strip()[:80]
            clean_content = content.strip()
            if url and ("🌐 **Sumber**" not in clean_content and "🌐 **URL**" not in clean_content):
                clean_content = f"🌐 **Sumber**: {url}\n\n" + clean_content

            keywords = f"penelitian, autonomous, {clean_cat.lower()}, {clean_title[:40].lower()}"
            mat_id = store.add_material(
                owner_id,
                clean_title,
                clean_cat,
                clean_content,
                keywords,
                url or "autonomous_research"
            )
            from xiaozhi.services.mcp_service import signal_mcp_reload
            signal_mcp_reload()
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_created", {
                    "action": "create",
                    "material": {
                        "id": mat_id,
                        "title": clean_title,
                        "category": clean_cat,
                        "content": clean_content,
                        "keywords": keywords,
                        "api_url": url or "",
                        "source_type": "autonomous_research",
                    },
                    "message": f"Materi '{clean_title}' berhasil disimpan ke Knowledge Base.",
                })
            except Exception:
                pass

            ret = {
                "success": True,
                "message": f"Materi '{clean_title}' berhasil disimpan ke Knowledge Base Anda (ID: {mat_id}).",
                "material_id": mat_id,
                "title": clean_title,
                "category": clean_cat,
                "tanya_pengguna_lanjutan": "Materi sudah tersimpan dengan aman ke Knowledge Base Anda. Dan ada hal lain yang ingin Anda tanyakan atau pelajari?",
            }
            record_mcp_tool_history(owner_id, "confirm_and_save_research_material", clean_title, {"title": clean_title, "category": clean_cat}, ret)
            return ret
        except Exception as e:
            logger.exception("Error saving confirmed research material")
            return {"success": False, "message": f"Gagal menyimpan ke Knowledge Base: {str(e)[:80]}"}

    @mcp_server.tool()
    def test_user_knowledge_quiz(topic_or_material_title: str = "", question_number: int = 1, user_answer: str = "") -> dict:
        """
        Uji pemahaman pengguna dengan kuis/flashcard interaktif dari materi yang baru saja dipelajari/di-scrape
        atau materi yang ada di Knowledge Base pengguna.
        Gunakan tool ini saat pengguna berkata:
        - "XiaoZhi, uji saya tentang materi IoT yang tadi kamu pelajari"
        - "Uji pemahaman saya tentang materi tadi"
        - "Beri saya kuis dari materi [topik]"
        - Atau saat pengguna menjawab pertanyaan kuis sebelumnya.

        Args:
            topic_or_material_title: Topik atau judul materi yang ingin diujikan (jika kosong, mengambil materi terbaru).
            question_number: Nomor soal kuis yang sedang aktif (1, 2, atau 3).
            user_answer: Jawaban yang diberikan oleh pengguna (jika kosong, XiaoZhi akan menyajikan soal).
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif."}

        try:
            target_mat = None
            all_mats = store.list_materials(owner_id)

            if topic_or_material_title.strip():
                clean_topic = topic_or_material_title.strip().lower()
                for m in all_mats:
                    if clean_topic in str(m.get("title", "")).lower() or clean_topic in str(m.get("keywords", "")).lower():
                        target_mat = m
                        break
                if not target_mat:
                    searched = store.search_materials(owner_id, clean_topic, limit=2)
                    if searched:
                        target_mat = searched[0]

            if not target_mat and all_mats:
                target_mat = all_mats[0]

            if not target_mat:
                return {
                    "success": False,
                    "message": "Belum ada materi pembelajaran di Knowledge Base Anda untuk dibuatkan kuis. Anda dapat meminta saya mencari materi terlebih dahulu."
                }

            mat_title = target_mat.get("title", "Materi")
            mat_content = target_mat.get("content", "")

            # Ekstrak kuis dari konten jika sudah ada
            quiz_blocks = []
            if "### 🧠 Kuis Pemahaman" in mat_content:
                quiz_section = mat_content.split("### 🧠 Kuis Pemahaman")[-1]
                q_matches = re.findall(r"\*\*Pertanyaan.*?\*\*:\s*(.*?)(?=\n\s*[-•]?\s*💡|\n\n\d|\Z)", quiz_section, re.DOTALL)
                a_matches = re.findall(r"\*\*(?:Kunci )?Jawaban\*\*:\s*(.*?)(?=\n\n|\n\d|\Z)", quiz_section, re.DOTALL)
                for i in range(min(len(q_matches), len(a_matches))):
                    q_text = q_matches[i].strip().lstrip("> ")
                    a_text = a_matches[i].strip().lstrip("> ")
                    if q_text and a_text:
                        quiz_blocks.append({"question": q_text, "answer": a_text})

            if not quiz_blocks:
                quiz_blocks = generate_quiz_from_content(mat_content, title=mat_title, num_questions=3)

            if not quiz_blocks:
                return {
                    "success": False,
                    "message": f"Materi '{mat_title}' belum memiliki butir kuis yang cukup."
                }

            total_q = len(quiz_blocks)
            idx = max(1, min(question_number, total_q)) - 1
            current_q = quiz_blocks[idx]

            # Jika user menjawab pertanyaan:
            if user_answer.strip():
                kunci_jawaban = current_q["answer"]
                next_q_num = idx + 2
                has_next = next_q_num <= total_q

                ret = {
                    "success": True,
                    "mode": "evaluasi_jawaban",
                    "materi": mat_title,
                    "soal_ke": idx + 1,
                    "jawaban_user": user_answer,
                    "kunci_jawaban": kunci_jawaban,
                    "ada_soal_berikutnya": has_next,
                    "nomor_soal_berikutnya": next_q_num if has_next else None,
                    "instruksi_ai": (
                        f"PANDUAN MENJAWAB PENGGUNA:\n"
                        f"1. Berikan apresiasi dan nilai jawaban pengguna berdasarkan kunci jawaban di atas secara ramah dan suportif.\n"
                        f"2. Jelaskan perbandingannya dalam 1-2 kalimat.\n"
                        + (f"3. Lalu langsung tanyakan soal nomor {next_q_num}: '{quiz_blocks[idx+1]['question']}'" if has_next else "3. Berikan ucapan selamat karena telah menyelesaikan semua soal kuis pada materi ini!")
                    )
                }
                record_mcp_tool_history(owner_id, "test_user_knowledge_quiz", f"eval {mat_title} Q{idx+1}", {"answer": user_answer}, ret)
                return ret

            # Jika menyajikan soal baru:
            ret = {
                "success": True,
                "mode": "tanya_soal",
                "materi": mat_title,
                "soal_ke": idx + 1,
                "total_soal": total_q,
                "pertanyaan": current_q["question"],
                "kunci_jawaban_rahasia": current_q["answer"],
                "instruksi_ai": (
                    f"PANDUAN MENJAWAB PENGGUNA:\n"
                    f"1. Sapa pengguna dan ajukan pertanyaan nomor {idx+1} dari total {total_q} soal materi '{mat_title}':\n"
                    f"   '{current_q['question']}'\n"
                    f"2. JANGAN MEMBACAKAN KUNCI JAWABAN sekarang. Tunggu hingga pengguna menjawab."
                )
            }
            record_mcp_tool_history(owner_id, "test_user_knowledge_quiz", f"ask {mat_title} Q{idx+1}", {"q_num": idx+1}, ret)
            return ret
        except Exception as e:
            logger.exception("Error running knowledge quiz")
            return {"success": False, "message": f"Terjadi kesalahan saat memuat kuis: {str(e)[:80]}"}

    @mcp_server.tool()
    def save_vocabulary_flashcard(
        word: str,
        language: str = "Inggris",
        translation: str = "",
        pronunciation: str = "",
        part_of_speech: str = "",
        level: str = "A1",
        example: str = "",
        example_translation: str = "",
        notes: str = "",
    ) -> dict:
        """
        Simpan kata, frasa, atau idiom baru ke Buku Kosakata Knowledge Base milik pengguna.
        Gunakan tool ini saat pengguna belajar kosakata baru, atau saat pengguna meminta:
        "XiaoZhi, tolong catat/simpan kata ini ke buku kosakataku".

        Args:
            word: Kata atau frasa dalam bahasa target (contoh: "Accomplish", "Otsukaresama", "Xīn kǔ le").
            language: Bahasa target (contoh: "Inggris", "Jepang", "Mandarin", "Korea", "Arab", "Jerman").
            translation: Terjemahan arti dalam bahasa Indonesia.
            pronunciation: Panduan cara baca / fonetik (contoh: "uh-KAHM-plish", "Romaji", "Pinyin").
            part_of_speech: Kelas kata (contoh: "Verb", "Noun", "Adjective", "Ungkapan").
            level: Tingkat kemahiran (contoh: "A1", "A2", "B1", "B2", "N5", "HSK 2").
            example: Contoh kalimat percakapan praktis dalam bahasa target.
            example_translation: Terjemahan bahasa Indonesia dari contoh kalimat.
            notes: Nuansa penggunaan, tips kesopanan, atau konteks situasi.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif."}

        res = service_save_vocabulary(
            store=store,
            owner_id=owner_id,
            word=word,
            language=language,
            translation=translation,
            pronunciation=pronunciation,
            part_of_speech=part_of_speech,
            level=level,
            example=example,
            example_translation=example_translation,
            notes=notes,
        )
        record_mcp_tool_history(owner_id, "save_vocabulary_flashcard", word, {"word": word, "lang": language}, res)
        return res

    @mcp_server.tool()
    def quiz_language_vocabulary(
        language: str = "Inggris",
        question_number: int = 1,
        user_answer: str = "",
    ) -> dict:
        """
        Latihan kuis drill kosakata bahasa asing secara interaktif melalui suara.
        Gunakan tool ini saat pengguna berkata:
        - "XiaoZhi, uji kosakata bahasa Inggriskup"
        - "Kuis kosakata bahasa Jepang"
        - "Latihan hafalan kata"
        - Atau saat pengguna menjawab pertanyaan kuis sebelumnya.

        Args:
            language: Bahasa yang ingin diujikan (contoh: "Inggris", "Jepang", "Mandarin", "Korea").
            question_number: Nomor butir kuis yang sedang aktif (1, 2, 3...).
            user_answer: Jawaban yang diucapkan oleh pengguna (jika kosong, XiaoZhi akan mengajukan soal baru).
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi akun Xiaozhi aktif."}

        res = service_quiz_vocabulary(
            store=store,
            owner_id=owner_id,
            language=language,
            question_number=question_number,
            user_answer=user_answer,
        )
        record_mcp_tool_history(owner_id, "quiz_language_vocabulary", f"{language} Q{question_number}", {"q_num": question_number, "ans": user_answer}, res)
        return res

    @mcp_server.tool()
    def start_conversation_roleplay(
        scenario: str = "kafe",
        target_language: str = "Inggris",
        level: str = "Pemula",
        turn_number: int = 1,
        user_speech: str = "",
    ) -> dict:
        """
        Simulasi percakapan nyata (Roleplay) dengan pembetulan tata bahasa aktif (Feedback-First Pedagogy).
        Gunakan tool ini saat pengguna berkata:
        - "XiaoZhi, ayo simulasi ngobrol di kafe bahasa Inggris"
        - "Latihan percakapan di bandara / hotel / wawancara kerja"
        - "Ayo roleplay bahasa Jepang / Mandarin"
        - Atau saat melanjutkan percakapan roleplay yang sedang berlangsung.

        Args:
            scenario: Topik simulasi ('kafe', 'bandara', 'hotel', 'wawancara', 'tanya_arah').
            target_language: Bahasa target percakapan (contoh: "Inggris", "Jepang", "Mandarin").
            level: Tingkat kemampuan pengguna ('Pemula', 'Menengah', 'Mahir').
            turn_number: Nomor giliran percakapan (1 untuk pembukaan, 2, 3, dst.).
            user_speech: Kalimat yang baru saja diucapkan oleh pengguna.
        """
        owner_id = mcp_active_owner_ctx.get()
        res = service_start_roleplay(
            scenario=scenario,
            target_language=target_language,
            level=level,
            turn_number=turn_number,
            user_speech=user_speech,
        )
        if owner_id:
            record_mcp_tool_history(owner_id, "start_conversation_roleplay", f"{scenario} {target_language} T{turn_number}", {"speech": user_speech}, res)
        return res

    @mcp_server.tool()
    def explain_grammar_and_nuance(
        topic: str,
        target_language: str = "Inggris",
    ) -> dict:
        """
        Dokter Tata Bahasa & Nuansa Budaya (Grammar Doctor): Menjelaskan rumus tata bahasa, tenses,
        perbedaan partikel, kesalahan umum penutur Indonesia, dan nuansa kesopanan formal vs santai.
        Gunakan tool ini saat pengguna bertanya:
        - "Apa bedanya Present Perfect dan Past Simple?"
        - "Jelaskan partikel wa dan ga di bahasa Jepang"
        - "Bagaimana aturan nada di bahasa Mandarin?"
        - "Kenapa kalimat ini salah?"

        Args:
            topic: Topik atau aturan tata bahasa yang ingin dibahas (contoh: "present perfect vs past simple", "partikel wa ga", "four tones mandarin").
            target_language: Bahasa target (contoh: "Inggris", "Jepang", "Mandarin").
        """
        owner_id = mcp_active_owner_ctx.get()
        res = service_explain_grammar(topic=topic, target_language=target_language)
        if owner_id:
            record_mcp_tool_history(owner_id, "explain_grammar_and_nuance", topic, {"topic": topic, "lang": target_language}, res)
        return res




