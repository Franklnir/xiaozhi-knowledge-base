# Batas modul dan pelacakan request

## ID request

- HTTP Python: `xiaozhi/main.py` membuat `req-<uuid>` untuk setiap request, menyimpannya di `request.state.request_id`, mencatat ID, metode, path, status, dan durasi tanpa query string, lalu mengirim `X-Request-ID` pada respons, termasuk error 500. Request aset statis tetap mendapat header ID, tetapi lognya pada level debug.
- WebSocket Python: `xiaozhi/core/request_id.py` memberi ID per koneksi, mencatat pembukaan/penutupan/error, dan menyertakannya pada header handshake serta `websocket.state.request_id`.
- HTTP gateway Go: middleware di `gateway-go/internal/requestid` mengirim `X-Request-ID` dan mengganti ID masukan yang terlalu panjang atau tidak aman. Header ini juga diekspos ke browser melalui CORS.
- MCP: `xiaozhi/mcp/server.py` membuat ID baru untuk setiap pemanggilan tool dan mencatat nama tool serta durasinya di log tanpa argumen pengguna. `xiaozhi/services/mcp_service.py` menyimpan ID tersebut di riwayat tool yang dicatat. ID koneksi WebSocket tetap terpisah dari ID tiap pemanggilan.

Saat menelusuri masalah, cari nilai `X-Request-ID` dari respons HTTP atau `request_id` pada riwayat tool MCP. Untuk WebSocket, cari ID dari header handshake atau log koneksi. ID pemanggilan MCP dibuat di wrapper registrasi, sehingga tool baru otomatis mendapatkannya.

## Lokasi kode

- `xiaozhi/mcp/tools.py`: registrasi tool musik dan penelitian; memanggil registrar tool umum.
- `xiaozhi/mcp/core_tools.py`: tool materi, memori, persona, dan relay.
- `xiaozhi/mcp/utility_tools.py`: tool pengingat, pembelajaran, dan utilitas.
- `xiaozhi/mcp/tool_helpers.py`: fungsi bantu pencarian web dan penyajian data.
- `xiaozhi/database/{sqlite,postgres,hf}_{accounts,materials,devices,relay}.py`: persistensi akun, materi, perangkat, dan relay per backend; kelas store mempertahankan antarmuka lama melalui mixin.
- `xiaozhi/database/device_constants.py` dan `xiaozhi/database/feature_views.py`: aturan dan bentuk respons yang dipakai bersama antar-backend.
- `xiaozhi/services/relay_matching.py`: pencocokan perintah suara relay.
- `xiaozhi/services/relay_control.py`: kontrol dan status relay; router HTTP hanya menangani permintaan dan respons.

Jalankan tes proyek dengan `python -m pytest -q tests`. Tes transaksi marketplace bisa dikecualikan sementara dengan `--ignore=tests/test_marketplace.py`.

Hook `.githooks/pre-push` di workspace ini menjalankan lint, tes Python di luar transaksi, dan tes Go sebelum push. Untuk checkout baru, aktifkan dengan `git config --local core.hooksPath .githooks` dan pastikan hook bisa dieksekusi. Workflow `.github/workflows/deploy.yml` menjalankan tes PostgreSQL pada database sementara yang dimigrasikan, lalu mewajibkan job Python dan Go lulus sebelum build dan deploy.

Tes PostgreSQL lokal memerlukan database terpisah yang sudah dimigrasikan, `DATABASE_URL`, dan `XIAOZHI_TEST_POSTGRES_DSN` yang menunjuk ke database tes itu. Migrasi `0019` dan `0020` memperbaiki fungsi worker pengingat dan pelepasan board saat `FORCE ROW LEVEL SECURITY` aktif; keduanya mengembalikan konteks admin setelah operasi selesai.
