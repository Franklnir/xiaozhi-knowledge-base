# Deploy dan pemulihan VPS

Push ke `main`, `verifikasi1`, atau `verifikasi-gochi1` menjalankan workflow deploy. Workflow menunggu tes Python dan Go, lalu membangun dua image dengan tag commit. Job deploy berjalan satu per satu.

Sebelum migrasi, `scripts/deploy_vps.sh` menyimpan dump PostgreSQL di `/opt/xiaozhi/.deploy-backups/` (direktori 700, file 600), memeriksa status `pg_dump`, ukuran file, dan katalog archive dengan `pg_restore --list`. File `.sha256` dan `.meta` disimpan di samping dump. Backup tidak masuk Git atau build Docker. Jika backup gagal, migrasi tidak dijalankan.

Jika deploy atau health check gagal, skrip mengembalikan commit dan image aplikasi sebelumnya lalu menjalankan ulang layanan. **Database tidak dipulihkan otomatis** karena pengguna bisa menulis data setelah dump dibuat. Migrasi yang sudah berhasil mungkin tetap ada; periksa kompatibilitas skema sebelum menyatakan rollback aplikasi selesai.

## Periksa backup

Jalankan di VPS sebagai operator yang memiliki akses Docker:

```bash
cd /opt/xiaozhi
ls -lt .deploy-backups/*.dump
cat .deploy-backups/NAMA_BACKUP.dump.meta
sha256sum -c .deploy-backups/NAMA_BACKUP.dump.sha256
docker compose exec -T postgres pg_restore --list < .deploy-backups/NAMA_BACKUP.dump > /dev/null
```

Pemeriksaan katalog tidak sama dengan uji restore penuh. Uji restore ke database terpisah diperlukan sebelum memakai backup untuk pemulihan bencana.

## Rollback aplikasi secara manual

Skrip deploy mencoba langkah ini otomatis saat deploy gagal. Jika perlu menjalankannya sendiri, gunakan `.meta` dari backup deploy yang ingin dibatalkan. Pastikan image lama masih ada di host; jangan menjalankan `docker compose pull` saat rollback.

```bash
cd /opt/xiaozhi
META="$PWD/.deploy-backups/NAMA_BACKUP.dump.meta"
OLD_COMMIT=$(sed -n 's/^previous_commit=//p' "$META")
OLD_PYTHON=$(sed -n 's/^previous_python_image=//p' "$META")
OLD_GATEWAY=$(sed -n 's/^previous_gateway_image=//p' "$META")
git cat-file -e "${OLD_COMMIT}^{commit}"
docker image inspect "$OLD_PYTHON" "$OLD_GATEWAY" > /dev/null
docker image tag "$OLD_PYTHON" ghcr.io/franklnir/xiaozhi:latest
docker image tag "$OLD_GATEWAY" ghcr.io/franklnir/xiaozhi-gateway:latest
git reset --hard "$OLD_COMMIT"
docker compose up -d --wait xiaozhi gateway
curl -fsS http://127.0.0.1:8080/login > /dev/null
curl -fsS http://127.0.0.1:8085/health > /dev/null
```

Rollback aplikasi tidak mengubah database. Jika migrasi baru tidak cocok dengan aplikasi lama, lakukan pemulihan database dengan prosedur berikut setelah menilai perubahan data yang akan hilang.

## Pulihkan database hanya bila diperlukan

Lakukan ini hanya setelah menilai dampak kehilangan perubahan sesudah waktu backup. Hentikan semua penulis database, termasuk worker atau integrasi di luar Compose. Catat commit dan image di file `.meta`, lalu simpan salinan kondisi database saat ini sebelum restore:

```bash
cd /opt/xiaozhi
BACKUP="$PWD/.deploy-backups/NAMA_BACKUP.dump"
sha256sum -c "$BACKUP.sha256"
docker compose exec -T postgres pg_restore --list < "$BACKUP" > /dev/null
docker compose stop gateway xiaozhi
umask 077
CURRENT="$PWD/.deploy-backups/before_manual_restore_$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose exec -T postgres sh -ec 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$CURRENT"
test -s "$CURRENT"
docker compose exec -T postgres pg_restore --list < "$CURRENT" > /dev/null
docker compose exec -T postgres sh -ec 'exec pg_restore --clean --if-exists --single-transaction --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$BACKUP"
```

Jika restore berhasil, jalankan commit dan image aplikasi yang cocok dengan backup, lalu periksa layanan:

```bash
docker compose up -d --wait xiaozhi gateway
curl -fsS http://127.0.0.1:8080/login > /dev/null
curl -fsS http://127.0.0.1:8085/health > /dev/null
```

Jangan hapus dump lama sebelum restore dan data setelah restore diperiksa. Simpan backup di media terpisah untuk ketahanan terhadap kerusakan disk VPS.
