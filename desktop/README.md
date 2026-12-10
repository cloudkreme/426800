# 426800 untuk Windows

**426800-Setup-1.0.0-x64.exe** memasang 426800 untuk pengguna Windows saat ini.
Buka **426800** dari Start Menu dan masuk dengan akun 426800. Aplikasi akan
didaftarkan sebagai perangkat tersendiri, sehingga pengguna non-admin mungkin
harus menunggu persetujuan untuk perangkat desktopnya.

Paket sudah menyertakan Bridge, Python, dan model OCR. Tutup Bridge lama jika masih
berjalan agar aplikasi dapat menggunakan port lokal yang sama. Aplikasi menjalankan
Bridge saat dibuka dan menghentikannya saat ditutup. Log startup Bridge tersimpan di
folder **bridge** di direktori profil aplikasi, dalam **bridge.log**.
Pemasangan dan uninstall mempertahankan data profil dan konfigurasi OCR di AppData.

Aplikasi menyertakan tampilan sendiri. Login, kamus, dan sinkronisasi memakai
Supabase. Vercel memeriksa sesi ketika aplikasi memasuki tampilan utama.
Installer belum menggunakan sertifikat penandatanganan Windows. Pembaruan
seluruh aplikasi dan penutupan akses web produksi belum diaktifkan di versi ini.
Untuk memperbarui versi ini, tutup aplikasi lalu jalankan installer rilis terbaru.

## Build Windows x64 dari Linux

Gunakan Bash, Python 3.12 dengan pip, Node.js, curl, unzip, tar, GNU coreutils,
dan NSIS 3.11 atau yang lebih baru.

    desktop/build-windows.sh /path/to/build-directory

Build memakai versi dan SHA-256 yang dikunci untuk Electron, Python, model, dan
wheel Python. Hasilnya berupa installer .exe dan file .sha256 di direktori build.
Repo dan kredensial admin Supabase tidak diperlukan di komputer pengguna.
