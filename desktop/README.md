# 426800 untuk Windows

Masuk ke [426800 versi web](https://426800.vercel.app), lalu pilih **Lainnya → Pembaruan → Windows → Unduh Installer Windows**. Akun dan perangkat harus disetujui sebelum bisa mengunduh installer Windows x64.
Tutup Bridge lama sebelum membuka 426800 dari Start Menu. Masuk dengan akun 426800.
Aplikasi desktop didaftarkan sebagai perangkat tersendiri, yang bisa memerlukan persetujuan admin.

Python, Bridge, dan model OCR disertakan. Titik hijau berkedip saat Bridge memuat OCR
dan tetap menyala setelah handshake selesai. Log startup ada di `bridge/bridge.log`
di direktori profil aplikasi.

Di pengaturan Bridge, **Sembunyikan Dari Share Screen** juga mengaktifkan proteksi
tangkapan layar jendela 426800. Efeknya mengikuti dukungan Windows dan aplikasi
perekam. **Klik Tanpa Pindah Fokus** tersedia per sesi. Matikan saat perlu mengetik
di aplikasi. Status AFK dikendalikan oleh Roblox.

Mulai v1.1.0, 426800 mencari installer baru setelah sesi akun dan perangkat
disetujui. Metadata dikirim melalui API produksi Vercel, potongan installer diambil
dari bucket privat Supabase, dan SHA-256 diperiksa sebelum pemasangan. Versi baru
dipasang saat aplikasi ditutup atau saat kamu memilih **Mulai Ulang**. v1.0.0 perlu
ditingkatkan sekali melalui installer. Installer belum memakai sertifikat
Authenticode Windows.

## Build dan penerbitan

Gunakan Bash, Python 3.12 dengan pip, Node.js 24, curl, unzip, GNU coreutils,
dan NSIS 3.11+.

    desktop/build-windows.sh /path/to/build-directory
    node --test desktop/test/update.test.cjs

Build menghasilkan .exe dan .sha256. Naikkan versi di desktop/package.json dan
sinkronkan lockfile sebelum membuat rilis berikutnya.

Untuk menerbitkan ke updater, buat rencana potongan menggunakan
`node desktop/publish-release.cjs plan INSTALLER PLAN_JSON`. Deploy fungsi
desktop-release-upload bersama release.ts sementara yang dibangun dari rencana,
batas waktu, dan hash SHA-256 dari kredensial unggah satu rilis. Unggah dengan
`WH_RELEASE_SECRET_FILE` menunjuk file privat, lalu jalankan mode `upload`.
Pastikan jumlah dan ukuran potongan cocok, nonaktifkan fungsi memakai release.ts
bawaan, kemudian commit objek `manifest` ke site/api/_bundle/desktop-release.json.
Penerbitan installer tetap langkah rilis maintainer.
