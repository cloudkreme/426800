# 426800 untuk Windows

Masuk ke [426800 versi web](https://426800.vercel.app), lalu pilih **Lainnya → Unduh → Aplikasi → Unduh Installer Windows**. Akun dan perangkat harus disetujui sebelum bisa mengunduh installer Windows x64.
Tutup Bridge lama sebelum membuka 426800 dari Start Menu. Masuk dengan akun 426800.
Aplikasi desktop didaftarkan sebagai perangkat tersendiri, yang bisa memerlukan persetujuan admin.

Python, Bridge, dan model OCR disertakan. Titik hijau berkedip saat Bridge memuat OCR
dan tetap menyala setelah handshake selesai. Log startup ada di `bridge/bridge.log`
di direktori profil aplikasi.

Di pengaturan Bridge, **Sembunyikan Dari Share Screen** juga mengaktifkan proteksi
tangkapan layar jendela 426800. Efeknya mengikuti dukungan Windows dan aplikasi
perekam. **Klik Tanpa Pindah Fokus** tersedia per sesi. Matikan saat perlu mengetik
di aplikasi. Status AFK dikendalikan oleh Roblox.

426800 menampilkan **Yang Baru di 426800** setelah sesi akun dan perangkat
disetujui, saat tombol Reset tidak kuning dan ada paket yang cocok. **Unduh Update** mengambil paket
melalui API terproteksi dan memeriksa SHA-256. **Mulai Ulang** mengaktifkannya. Menutup
aplikasi biasa tidak memasang pembaruan. Versi lama memerlukan peningkatan awal
ke versi yang mendukung patch. Installer belum memakai sertifikat Authenticode.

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

Mulai v1.1.7, aplikasi bisa memasang paket data tanpa menjalankan installer.
Tombol **Unduh Update** menyiapkan kode UI dan Bridge. **Mulai Ulang** mengaktifkan
paket yang telah diverifikasi. Electron, Python, SDK Supabase lokal, dan model
OCR dipakai kembali dari instalasi yang sama.

Untuk menerbitkan rilis dengan runtime yang kompatibel, naikkan versi paket,
perbarui release-notes.json, jalankan `node desktop/package-update.cjs`,
lalu commit hasilnya di site/api/_bundle/desktop-update.json. API Vercel
menyajikan paket itu kepada akun dan perangkat yang disetujui.
Untuk migrasi instalasi lama ke v1.1.7, build patch satu kali dengan
`bash desktop/build-patch.sh BASE_VERSION FULL_STAGE OUT`.
