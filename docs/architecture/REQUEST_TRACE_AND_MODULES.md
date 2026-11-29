# Batas modul dan pelacakan request

## ID request

- HTTP Python: `xiaozhi/main.py` membuat `req-<uuid>` untuk setiap request, menyimpannya di `request.state.request_id`, mencatat ID, metode, path, status, dan durasi tanpa query string, lalu mengirim `X-Request-ID` pada respons, termasuk error 500. Request aset statis tetap mendapat header ID, tetapi lognya pada level debug.
- WebSocket Python: `xiaozhi/core/request_id.py` memberi ID per koneksi, mencatat pembukaan/penutupan/error, dan menyertakannya pada header handshake serta `websocket.state.request_id`.
- HTTP gateway Go: middleware di `gateway-go/internal/requestid` mencatat metode dan path bersama ID, mengirim `X-Request-ID`, dan mengganti ID masukan yang terlalu panjang atau tidak aman. Header ini juga diekspos ke browser melalui CORS. Untuk riset, ID dari header dipakai pada log dan hasil agar tidak berbeda dari ID di body.
- MCP: `xiaozhi/mcp/server.py` membuat ID baru untuk setiap pemanggilan tool dan mencatat nama tool serta durasinya di log tanpa argumen pengguna. `xiaozhi/services/mcp_service.py` menyimpan ID tersebut di riwayat tool yang dicatat. ID koneksi WebSocket tetap terpisah dari ID tiap pemanggilan.

Saat menelusuri masalah, cari nilai `X-Request-ID` dari respons HTTP atau `request_id` pada riwayat tool MCP. Untuk WebSocket, cari ID dari header handshake atau log koneksi. ID pemanggilan MCP dibuat di wrapper registrasi, sehingga tool baru otomatis mendapatkannya.

## Lokasi kode

- `xiaozhi/mcp/tools.py`: registrasi tool musik dan pemanggil registrar lain; alur musik tetap di modul ini.
- `xiaozhi/mcp/web_tools.py` dan `learning_tools.py`: tool web, riset, pembelajaran, dan bahasa.
- `xiaozhi/mcp/core_tools.py`: tool materi, profil, dan perangkat; mendaftarkan modul percakapan, persona, dan relay.
- `xiaozhi/mcp/{conversation,persona,relay}_tools.py`: tool MCP sesuai domainnya.
- `xiaozhi/mcp/utility_tools.py`: tool pengingat, pembelajaran, dan utilitas.
- `xiaozhi/mcp/tool_helpers.py`: fungsi bantu pencarian web dan penyajian data.
- `xiaozhi/database/{sqlite,postgres,hf}_{accounts,materials,devices,relay,conversation,tokens,entitlements}.py`: persistensi sesuai domain per backend; kelas store mempertahankan antarmuka lama melalui mixin. SQLite dan PostgreSQL juga memiliki modul `reminders`, `mcp_settings`, serta `community`.
- `xiaozhi/database/device_constants.py` dan `xiaozhi/database/feature_views.py`: aturan dan bentuk respons yang dipakai bersama antar-backend.
- `xiaozhi/services/relay_matching.py`: pencocokan perintah suara relay.
- `xiaozhi/services/relay_control.py`: kontrol dan status relay; router HTTP hanya menangani permintaan dan respons.
- `xiaozhi/services/sse_chat.py`: respons chat SSE; `sse_service.py` memuat hub event dan alur materi.
- `xiaozhi/services/scraper_academic.py` dan `scraper_gateway.py`: sumber paper dan klien gateway riset. `scraper_service.py` tetap menyediakan nama fungsi yang dipakai pemanggil lama.
- `xiaozhi/services/scraper_html.py`: pembersihan halaman, metadata artikel, tabel, dan materi kuis.
- `xiaozhi/services/scraper_papers.py`: penggabungan hasil paper dari gateway dan sumber lokal dengan urutan fallback yang tetap.
- `xiaozhi/routers/admin_chat_memory.py`, `admin_mcp.py`, dan `relay_project_zip.py`: endpoint arsip percakapan admin, status/pengaturan MCP admin, dan unduhan proyek Arduino. Endpoint pemutaran YouTube tetap di `admin.py`.
- `xiaozhi/services/preset_storage.py`: katalog, migrasi, dan penyimpanan atomik data preset. Pemeriksaan akses dan integritas firmware tetap di `preset_approval_service.py`.
- `xiaozhi/core/chat_text.py`: ukuran payload, normalisasi teks, dan emote riwayat chat. `core/utils.py` tetap mengekspor nama fungsi lama.
- `xiaozhi/services/flasher_tutorial.py` memvalidasi tautan YouTube dan hanya meneruskan ID video ke halaman Web Flasher. Admin mengganti atau menonaktifkan tutorial dari `/admin/firmware/approvals`; PostgreSQL menyimpan nilainya di `site_settings` dengan baca publik dan tulis admin, sementara SQLite dan JSON memiliki penyimpanan setara. Migrasi `0021` memasang video awal; perubahan berikutnya tidak memerlukan deploy.

Jalankan tes proyek dengan `python -m pytest -q tests`. Tes transaksi marketplace bisa dikecualikan sementara dengan `--ignore=tests/test_marketplace.py`.

Hook `.githooks/pre-push` di workspace ini menjalankan lint, tes Python di luar transaksi, dan tes Go sebelum push. Untuk checkout baru, aktifkan dengan `git config --local core.hooksPath .githooks` dan pastikan hook bisa dieksekusi. Workflow `.github/workflows/deploy.yml` menjalankan tes PostgreSQL pada database sementara yang dimigrasikan, lalu mewajibkan job Python dan Go lulus sebelum build dan deploy.

Tes PostgreSQL lokal memerlukan database terpisah yang sudah dimigrasikan, `DATABASE_URL`, dan `XIAOZHI_TEST_POSTGRES_DSN` yang menunjuk ke database tes itu. Migrasi `0019` dan `0020` memperbaiki fungsi worker pengingat dan pelepasan board saat `FORCE ROW LEVEL SECURITY` aktif; keduanya mengembalikan konteks admin setelah operasi selesai.
