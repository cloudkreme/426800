# Memasang 426800 versi web (untuk admin)

Semua langkah gratis. Total sekitar 30–40 menit.

## Isi repositori

| Isi | Fungsi |
|---|---|
| `site\` | Halaman web yang di-host (`index.html`, folder `css\` dan `js\`, `config.js`, `vercel.json`). **Folder inilah yang dipublikasikan Vercel (Root Directory = `site`).** |
| `bridge\` | Program scan layar untuk teman (tanpa kamus, tanpa halaman). Kodenya ada di GitHub; zip-nya dibagikan lewat Supabase. |
| `supabase\setup.sql` | Skema database + aturan keamanan (dijalankan sekali di Supabase). |
| `docs\` | Panduan ini. |
| `tools\` | Alat bantu: `buat_zip.bat` (membuat `426800-Bridge.zip`), `update_site.bat` (menyalin `wordhelper\index.html` beserta folder `css\` dan `js\` ke `site\`), `sign_update.py` (update otomatis Bridge), `powo_to_words.py` (daftar kata POWO, opsional). |

Folder `wordhelper\`, `WordHelper_Package\`, `models_cadangan\`, file `update.json` dan zip hanya ada di komputermu (diblokir `.gitignore`, tidak masuk GitHub).

## Urutan singkat

1. Supabase: buat proyek → jalankan SQL → atur login → catat URL dan Publishable key
2. GitHub Desktop: taruh folder ini di repositori **private**
3. Vercel: hubungkan repositori, deploy folder `site`
4. Isi `site\config.js`, Commit, Push
5. Daftar sendiri di situsmu, jadikan dirimu admin
6. Unggah kamus
7. Kirim ke teman: alamat situs + `426800-Bridge.zip`

---

## 1. Buat proyek Supabase

1. Daftar di <https://supabase.com> → **New project**. Pilih region terdekat (Singapore). Simpan password database di tempat aman.
2. Kolom **GitHub (optional)** di formulir itu **biarkan kosong**; aplikasi ini tidak memakainya (repositori GitHub dihubungkan ke Vercel, bukan ke Supabase).
3. Tunggu proyek selesai dibuat.

## 2. Pasang skema

1. Menu **SQL Editor → New query**.
2. Buka `supabase\setup.sql`, salin **semuanya**, tempel, klik **Run**.
3. Harus muncul "Success". Jika ada pesan error, kirim pesannya ke saya. File ini **aman dijalankan ulang**; kalau kamu pernah menjalankan versi lama, jalankan lagi seluruh isinya (ada bucket penyimpanan baru `bridge` untuk file unduhan Bridge). (Sintaks file ini sudah diperiksa dengan parser PostgreSQL, tetapi belum pernah dijalankan di database Supabase sungguhan.)

## 3. Atur login

1. Terapkan migrasi di [supabase/migrations](../supabase/migrations) setelah menjalankan skema dasar. Pendaftaran memakai [undangan sekali pakai](PENDAFTARAN_UNDANGAN.md) dan akun baru menunggu persetujuan admin.
2. (Disarankan) **Authentication → Attack Protection**: nyalakan CAPTCHA supaya tidak ada yang membanjiri antrean pendaftaran.

## 4. Catat URL dan Publishable key

Di Supabase: **Project Settings → API Keys**. Catat:

- **Project URL** (mis. `https://abcdxyz.supabase.co`; ada di bagian atas halaman API Keys atau di **Project Settings → Data API**)
- **Publishable key** (berawalan `sb_publishable_…`)

> Supabase akan **menghentikan Legacy API keys (anon dan service_role) pada awal 2027**, jadi panduan ini memakai kunci baru. Kalau kamu melihat tab *Legacy API keys*, abaikan saja.
>
> Pakai **Publishable key** saja. **Jangan pernah** menaruh **Secret key** (`sb_secret_…`) atau `service_role` di file mana pun, dan jangan kirim ke siapa pun. Publishable key memang dirancang untuk publik; keamanan data dijaga oleh aturan akses (RLS) di database.

## 5. Publikasikan situs (GitHub Desktop + Vercel)

**a. Taruh folder ini di GitHub**

1. Pasang <https://desktop.github.com>, lalu masuk dengan akun GitHub-mu.
2. **File → Add local repository…** → pilih folder utama repo (yang berisi `site`, `bridge`, `supabase`, `docs`, `tools`). Kalau muncul peringatan "does not appear to be a Git repository" → klik **create a repository**, nama `426800`.
3. Di panel kiri periksa daftar file. Harus ada `site/index.html`, `site/css/style.css`, `site/js/app.js`, `site/js/gate.js`, `site/config.js`, `site/vercel.json`, `supabase/setup.sql`, dan dokumen. **Tidak boleh** ada `.zip`, `.pth`, `words.txt`, folder `wordhelper` atau `update_private.key` (sudah diblokir `.gitignore`).
4. Kolom Summary isi `Versi pertama` → **Commit to main**.
5. Klik **Publish repository** di bar atas. **Centang "Keep this code private"** (file SQL memuat emailmu) → **Publish repository**.

**b. Hubungkan ke Vercel**

1. <https://vercel.com> → **Sign Up → Continue with GitHub**.
2. **Add New… → Project** → pada `426800-web` klik **Import**. Bila repositori tidak muncul: **Adjust GitHub App Permissions** dan izinkan repositori itu.
3. Di halaman konfigurasi, pilih **Framework Preset = Other** dan **Root Directory = site**, lalu pilih **Deploy**. Biarkan konfigurasi build mengikuti [vercel.json](../site/vercel.json).
4. Catat alamatnya (mis. `https://426800-web.vercel.app`). Nama bisa diubah di **Settings → General → Project Name**.
5. Jika temanmu melihat halaman login Vercel, buka **Settings → Deployment Protection** dan pastikan produksi tidak dilindungi login Vercel.
6. Kembali ke Supabase: **Authentication → URL Configuration → Site URL** = alamat itu.

Bagian 5 boleh dikerjakan **lebih dulu** sebelum bagian 1–4. Selama `config.js` masih kosong, situs hanya menampilkan "belum dikonfigurasi".

## 6. Isi `site\config.js` lalu perbarui situs

1. Buka `site\config.js` dengan Notepad. Isi dua nilai dari bagian 4:

   ```js
   window.WH_CONFIG = {
     supabaseUrl: 'https://abcdxyz.supabase.co',
     supabasePublishableKey: 'sb_publishable_...'
   };
   ```
2. Simpan. Di GitHub Desktop: Summary `Isi config` → **Commit to main** → **Push origin**.
3. Tunggu ±30 detik, lalu buka situsmu (muat ulang dengan **Ctrl+F5**). Harus muncul layar **Masuk / Daftar**.

> URL dan Publishable key aman ada di GitHub karena memang dibuat publik; yang tidak boleh adalah Secret key atau `service_role`. Tetap pakai repositori **private**.
>
> "Private" hanya menyembunyikan **kode** di GitHub. **Situsnya tetap publik**: siapa pun yang tahu alamatnya bisa membuka layar Masuk/Daftar, tetapi tanpa persetujuanmu mereka tidak bisa memakai apa-apa.

## 7. Jadikan dirimu admin (lakukan SEBELUM membagikan link)

1. Buka situsmu → tab **Daftar**: email `hayuchan@outlook.com`, username Roblox `cloudkreme`, dan **password pilihanmu sendiri** (password tidak pernah ditulis di file mana pun; hanya kamu yang mengetiknya).
2. Setelah layar "Pendaftaran terkirim" muncul, buka Supabase **SQL Editor** dan jalankan dua perintah `update` di bagian paling bawah `supabase\setup.sql` (hapus tanda `--` di depannya).
3. Muat ulang situs → kamu masuk sebagai admin. Cek: menu **Lainnya (⋯) → Akun & Perangkat** menampilkan peran **Admin**.

Lakukan ini sebelum link dibagikan supaya tidak ada orang lain yang sempat mendaftar dengan email itu lebih dulu.

## 8. Unggah kamus

Lainnya (⋯) → **Database Kata** → **Impor Kamus** → pilih `wordhelper\words.txt` → **Ganti kamus**.
Tunggu sampai muncul "kata tersimpan" (sekitar 20 permintaan). Kamus ini kini terbaca oleh semua anggota yang disetujui. Hanya admin yang bisa menggantinya; "Kembalikan kamus sebelumnya" membatalkan satu langkah.

## 9. Bagikan ke teman

1. Tulis alamat situs (satu baris, tanpa spasi) di `bridge\site_url.txt`, mis. `https://426800-web.vercel.app`.
2. Klik dua kali `tools\buat_zip.bat` → hasilnya `426800-Bridge.zip` (tidak berisi kamus atau halaman).
3. Beri tahu teman alamat situs. Mereka **Daftar**, kamu menyetujui di **Lainnya → Akun & Perangkat** (titik merah di ⋯ menandakan ada antrean). Panduan lengkap untuk mereka ada di **Lainnya → Panduan**.

**Cara membagikan zip Bridge (lewat Supabase Storage)**
Bucket privat `bridge` dibuat otomatis oleh `supabase\setup.sql`. Tidak perlu repositori publik; hanya akun yang sudah masuk dan disetujui yang bisa mengunduh (tautan sementara 2 menit).
1. Pastikan `supabase\setup.sql` sudah dijalankan (bagian 5b membuat bucket dan aturannya).
2. Klik dua kali `tools\buat_zip.bat` untuk membuat `426800-Bridge.zip`. Ukurannya kecil karena model OCR **tidak** disertakan; Bridge mengunduhnya sendiri saat pertama dijalankan (butuh internet, sekali saja). Folder `models_cadangan` boleh disimpan sebagai cadangan.
3. Di situs (login admin): **Lainnya → Akun & Perangkat → File unduhan Bridge**, pilih zip, klik **Unggah**. Tombol **Unduh Bridge** lalu muncul di menu Lainnya dan di Panduan untuk akun yang sudah masuk.
4. Untuk memperbarui, unggah zip baru di tempat yang sama (menimpa). Batas ukuran file paket gratis Supabase: 50 MB.

**Memperbarui Bridge teman secara otomatis**
Bridge teman memeriksa pembaruan setiap kali tersambung ke situs. Yang dikirim hanya `bridge.py` yang **bertanda tangan digital** milikmu; Bridge menolak apa pun yang tanda tangannya tidak cocok, jadi situs tidak bisa dipakai untuk mengirim kode palsu.
1. Ubah `bridge\bridge.py` (salin juga ke `wordhelper\bridge.py`), lalu **naikkan angka `BRIDGE_VERSION`** di bagian atas file (1 → 2, dan seterusnya).
2. Jalankan `python tools\sign_update.py` dari folder utama repo. Hasilnya `update.json` (di folder utama).
3. Di situs (login admin): **Lainnya → Akun & Perangkat → Update otomatis Bridge**, pilih `update.json`, **Unggah**.
4. Teman cukup membuka situs saat Bridge-nya jalan. Bridge menimpa dirinya lalu restart sendiri lewat `start.bat`. Salinan Bridge yang dibagikan sebelum fitur ini ada perlu diunduh ulang sekali.
- `tools\update_private.key` adalah **kunci privatmu**: jangan dibagikan, jangan di-commit (sudah di `.gitignore`), dan **simpan cadangannya**. Kalau hilang, Bridge yang sudah terpasang tidak bisa diperbarui lagi dan teman harus mengunduh ulang zip.
- Hanya `bridge.py` yang diperbarui otomatis. Untuk mengganti file lain (mis. `start.bat`), bagikan ulang zip lengkapnya.
- Bridge lama disimpan sebagai `bridge.py.bak` di folder teman.


## 10. Opsional

**Pindahkan data lokalmu**
- **Trap, preset, pengaturan**: isi `wordhelper\config.js` dengan URL dan Publishable key yang sama, lalu buka `http://127.0.0.1:8000/?cloud=1` dan masuk. Data lokal di browser itu otomatis diunggah ke akunmu.
- **Kata tambahan**: salin isi `wordhelper\custom_words.txt`, lalu tempel di popup **+ Kata** pada situs.

**Daftar kata POWO untuk Eksplor Kata Baru**
1. Siapkan `wcvp_names.csv` dan `wcvp_distribution.csv` (dari Kew/POWO).
2. Jalankan (Command Prompt, di folder `tools`):

   ```
   python powo_to_words.py --names C:\Users\frant\Downloads\wcvp\wcvp_names.csv --dist C:\Users\frant\Downloads\wcvp\wcvp_distribution.csv --synonyms --variants --out C:\Users\frant\Downloads\wcvp\wcvp_indonesia_words_lengkap.txt
   ```
3. Di situs: **Lainnya → Eksplor Kata Baru → Unggah file**, pilih berkas hasilnya, jenis **Nama ilmiah**. Berkas ini kecil (±0,5 MB) dan tersimpan di perangkat masing-masing; teman cukup diberi berkas yang sama.

## 11. Memperbarui

Ubah `wordhelper\index.html`, `wordhelper\css\` atau `wordhelper\js\` → klik `update_site.bat` (menyalinnya ke `site\`) → di GitHub Desktop tulis ringkasan, **Commit to main**, lalu **Push origin**. Vercel memperbarui situs sendiri dalam ±30 detik. Teman mendapat versi baru saat memuat ulang halaman; data mereka tidak terpengaruh. Mengubah `site\config.js` juga lewat cara yang sama.

Jika `bridge.py` berubah, jalankan `buat_zip.bat` lagi dan kirim zip baru ke teman.

---

## Pemecahan masalah

| Gejala | Penyebab / solusi |
|---|---|
| Situs menampilkan "belum dikonfigurasi" | `site\config.js` belum diisi atau belum di-Push. Ulangi bagian 6. |
| Vercel menampilkan 404 | Root Directory belum diisi `site`. Settings → General → Root Directory. |
| "Gagal mendaftarkan perangkat" / "Profil akun tidak ditemukan" | SQL belum dijalankan penuh. Jalankan ulang `supabase\setup.sql` (aman diulang). |
| Daftar berhasil tetapi tidak muncul di antrean admin | Pastikan kamu sudah menjadi admin (bagian 7) dan buka Lainnya → Akun & Perangkat. |
| Login gagal "Invalid API key" | Kunci salah salin, atau yang terpasang Secret key. Salin ulang **Publishable key** (`sb_publishable_…`) di bagian 4 lalu Push lagi. |
| Tombol Unduh Bridge tidak muncul | File belum diunggah admin, atau SQL terbaru (bagian 5b, bucket `bridge`) belum dijalankan. Jalankan ulang `supabase\setup.sql`. |
| Kamus kosong | Kamus belum diunggah (bagian 8) atau akun belum disetujui. |
| Ikon tampil sebagai teks (`more_horiz`) | Browser tidak bisa memuat Google Fonts. Cek internet. |
| Titik Bridge tidak hijau | Jendela `start.bat` harus terbuka, `site_url.txt` harus berisi alamat situs yang benar, dan izinkan akses jaringan lokal di Chrome/Edge. |

## Cara kerja izin (ringkas)

- Daftar → akun & perangkat masuk antrean **Menunggu**. Admin melihat **email, jenis perangkat, perkiraan provinsi**.
- Disetujui → teman login seperti biasa **hanya dari perangkat tempat mendaftar**.
- Browser lain/PC lain/data browser yang dihapus = perangkat baru → meminta izin lagi (halaman menunggu terbuka sendiri setelah disetujui).
- Akun yang sama terpakai dari dua sesi sekaligus → izin perangkat diminta ulang.
- Kamu bisa **Cabut** perangkat atau **Hapus akun** kapan saja; efeknya dalam ±45 detik.

## Batasan yang perlu diketahui

- **Kode halaman bersifat publik** (semua halaman web begitu). Yang dilindungi: kamus dan data anggota, yang hanya terbaca oleh akun disetujui di perangkat yang diizinkan. Tanpa itu halaman tidak berguna.
- Teman yang mahir bisa menyalin ID perangkat ke browser lain; deteksi dua sesi bersamaan akan memicu izin ulang, tetapi ini bukan jaminan mutlak. Tidak ada cara web yang mengikat akun ke perangkat secara mutlak.
- Setelah kamus tampil di browser anggota yang disetujui, ia bisa disalin. Pencabutan menghentikan akses ke depan, bukan menarik salinan lama.
- Aplikasi tidak menampilkan password maupun username Roblox kepada admin (password disimpan sebagai hash oleh Supabase). Namun sebagai pemilik proyek Supabase, kamu secara teknis bisa membaca tabel di dashboard, jadi beri tahu anggota hal itu.
- Provinsi diperkirakan dari alamat internet lewat layanan pihak ketiga (ipwho.is / ipapi.co) dan bisa meleset, terutama di jaringan seluler. Alamat IP **tidak** disimpan.
- Proyek Supabase gratis otomatis dijeda bila tidak aktif ±1 minggu; bangunkan lewat dashboard.
- Jika dua perangkat yang diizinkan mengubah data bersamaan, perubahan terakhir yang menang.
- Scan layar tetap perlu **Chrome/Edge di Windows** dan izin "jaringan lokal" dari browser.
- Skema SQL dan alur login sudah diuji dengan database tiruan, tetapi belum dengan Supabase sungguhan. Pesan error pertama dari sana akan langsung memberi tahu apa yang perlu diperbaiki.
