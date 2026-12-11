# Panduan Design System 426800

Panduan ini mengikuti implementasi di `main` pada commit `768be50`, termasuk aplikasi Windows 426800 v1.1.0. Gunakan panduan ini saat mengubah tampilan, interaksi, atau copywriting.

## 1. Web dan aplikasi Windows

| Permukaan | Implementasi |
|---|---|
| UI bersama | Web dan desktop memakai [HTML aplikasi](../site/api/_bundle/app.html), [CSS](../site/css/style.css), [logika UI](../site/api/_bundle/app.js), dan [gerbang masuk](../site/js/gate.js) yang sama. |
| Web | Vercel menyajikan `site/`. Setelah pemeriksaan sesi, gerbang masuk mengambil UI melalui `/api/bundle`. [Konfigurasi Vercel](../site/vercel.json) |
| Desktop | Build Windows x64 membundel aset web, Electron, Python, Bridge, dan model OCR. Electron memuat aset UI dari paket lokal melalui `app://desktop`. Akun, izin perangkat, dan sinkronisasi tetap memakai layanan online. [Build Windows](../desktop/build-windows.sh) · [Panduan desktop](../desktop/README.md) |
| Jendela desktop | Judul dan ikon **426800**, latar hitam, ukuran awal `1260 × 820`, minimum `460 × 350`, serta menu aplikasi tersembunyi otomatis. Tautan HTTPS yang dibuka di jendela baru diarahkan ke browser sistem. [Konfigurasi jendela](../desktop/main.cjs) |

Perubahan UI desktop ikut masuk saat paket Windows dibangun ulang. Versi web mengikuti aset yang di-deploy ke Vercel.

Halaman awal langsung menampilkan formulir masuk. Pendaftaran akun baru dimulai dari tautan undangan sekali pakai dan menunggu persetujuan admin setelah dikirim. Desktop terdaftar sebagai perangkat tersendiri, sehingga akun yang sudah bisa masuk di web masih bisa melihat status menunggu izin saat pertama kali masuk di desktop. [Panduan undangan](PENDAFTARAN_UNDANGAN.md)

## 2. Token utama

Sumber token adalah `:root` di [style.css](../site/css/style.css). Kontrol yang bersebelahan memakai garis `1px`. Warna per grup berasal dari `--gc`, sementara latar kartu hasil tetap memakai `--card`.

| Token | Nilai | Penggunaan |
|---|---|---|
| `--r-s` / `--r-m` | `4 / 5px` | Kontrol dan elemen kecil / modal dan kontainer |
| `--sp-1` sampai `--sp-4` | `4 / 8 / 12 / 16px` | Skala jarak |
| `--fs-xs` sampai `--fs-xl` | `11 / 12 / 13 / 15 / 18px` | Skala tipografi dasar |
| `--fw-n` / `--fw-m` | `400 / 500` | Bobot dasar UI. `600` dipakai untuk penekanan, termasuk baris Adaptif 0-solve. |
| `--bg` / `--card` | `#000000` / `#0d0e13` | Latar halaman / permukaan kartu, modal, dan kontrol |
| `--line` | `#22242e` | Border netral dan garis pemisah |
| `--text` / `--mute` | `#eceef5` / `#7b8094` | Teks utama / teks sekunder dan angka jumlah grup |
| `--ok` / `--warn` | `#3dffb0` / `#ffcc44` | Aktif atau berhasil / peringatan dan reset aktif |

UI bersama memakai Inter `400/500/600` dengan fallback sistem dan Material Symbols Outlined untuk ikon. Toggle aktif memakai latar hijau yang lebih gelap. Overlay Bridge memakai warna dasar yang sama dengan UI bersama. Font overlay mengikuti Inter yang tersedia di Windows, dengan Segoe UI sebagai fallback. [Font UI](../site/index.html) · [Tema overlay](../bridge/bridge.py)

## 3. Komponen UI bersama

### Header dan pencarian

- Susun kontrol di `header .srch` dalam satu baris, tinggi `40px`, dengan border bersama dan tanpa celah. Mode alternatif dan Instant aktif memakai ikon atau teks hijau. Reset aktif memakai ikon dan angka kuning. Ketiganya memakai border netral dan latar `--card`.
- Di bawah lebar viewport `1100px`, Instant menjadi tombol ikon `40 × 40px` dan Match tampil sebagai ikon. Mulai `1100px`, tampilkan label keduanya. Di desktop, lebar area konten berubah saat jendela di-resize.
- Kata terpakai dapat dikembalikan lewat `Ctrl+Z` atau tombol undo di Filter Trap. Angka di tombol Reset menunjukkan jumlah kata terpakai.

### Sidebar grup Trap

- `#sideStk` menempel di `top: 0`. Label dan ikon **Lipat** atau **Buka** mengikuti kondisi grup. Header grup yang sticky mempertahankan radius sudut atas.
- Grup bergaya tabel rapat dengan pemisah `1px`. Kolom rank pada header dan baris lebarnya `42px` dan mengisi tinggi sel. Saat rank diedit, latar seluruh sel menjadi hitam. Baris yang di-pin mendapat garis penuh dengan warna grup.
- Jumlah Trap tampil setelah nama grup dalam `11px` redup. Nama panjang dipotong dengan elipsis. Tombol tambah dan pengaturan memakai ikon tanpa kotak. Tombol tambah membuka modal dengan grup terpilih, sedangkan pengaturan Adaptif membuka Strategi.
- Awalan dari scan yang tersisa 0 atau 1 solve tetap masuk Adaptif. Untuk 0-solve, tampilkan angka `0`, nama dan angka putih berbobot `600`, serta aksen putih lembut `#c8cdd9`. Coinflip Ranked memakai aksen putih yang sama dalam keadaan redup. Trap yang sudah terpakai tampil redup dengan tanda `–`. Jika ada angka dari bot, angka bot tampil putih di kanan dan angka kamus lokal tampil abu-abu di sebelahnya.

### Kartu hasil dan sumber kata

- Kartu kata memakai teks `14px`, padding `7px 12px` dan jarak `10px`. Mode Ringkasan, Trap Untukku, Peluang Spawn, Trap Baru, dan Solve/Rasio/Trap/Risiko menaruh pil `11px` di baris bawah dengan garis pemisah. Jumlah pil Trap Untukku menyesuaikan lebar kartu.
- Trap Untukku memakai ikon `repeat` merah di kiri dan `all_inclusive` untuk balasan ke diri sendiri. Status menentukan warna pil. Putih untuk 0-solve, ungu untuk Adaptif, merah untuk 1–4 solve biasa, dan kuning untuk sisanya. Pil biasa memakai border netral, 1-solve memakai border bernuansa warna teks, dan 0-solve mendapat penekanan tambahan. Pil berpeluang sangat kecil bisa disembunyikan, sementara ekor dua huruf yang berisiko tetap diperhitungkan.
- Kartu **Trap Habis** dan **Sisa 1** memakai border tipis dan bayangan halus. Kartu kesempatan terakhir memakai border solid dan tampilan redup. **Combo 2 langkah** tampil di bawah kata dengan tooltip singkat.
- Kolom kamus memakai padding `12px 14px 20px`. Bagian internet dan dataset memakai `16px 14px 14px`, dengan **Pernah Terscan** di urutan pertama. Grid sumber berawal dari tiga kolom dan turun menjadi dua atau satu pada kontainer sempit. Tombol tambah berada di kanan kartu.

### Kontrol, tabel, dan modal

- Tombol ikon saja berbentuk persegi mengikuti tinggi baris. Kontrol sejajar memakai tinggi yang konsisten di tiap bagian, termasuk preset `32px`, Ban Awalan `34px`, Database Kata `36px`, serta Blacklist dan Filter `38px`. Tombol aksi tabel mengisi tinggi sel dan dipisahkan garis vertikal.
- **Tambah Trap** memakai kontrol `36px` dengan teks `13px`. Input akhiran dan tombol **Tambah** menyatu tanpa celah. Pratinjau tampil saat akhiran diketik.
- Saat Simpan Match atau Reset Terpakai memunculkan tinjauan akhir match, **Kata Baru** menampilkan kata di luar kamus dan **Trap Baru** menampilkan trap terscan yang belum masuk preset aktif. **Salin Untuk Bot** tersedia di kedua tab. Aksi Trap Baru mencakup **Grup**, **Valid**, dan **Blacklist**, dengan pilihan satuan atau massal.
- **Catatan** dibuka lewat `Alt+C`. Catatan bertanggal dan tersinkron dengan akun. Opsi **Tempel ke deskripsi match saat ini** aktif secara default. Catatan match juga punya tampilan pin di UI dan overlay Bridge.

## 4. Command Palette

- `Ctrl+K` membuka Command Palette. UI bersama memakai modal `#cmdModal` saat koneksi Bridge tidak tersedia. Saat socket Bridge tersambung, perintah membuka overlay Bridge. Keduanya memakai sorotan token langsung dan pratinjau tindakan.
- Overlay hampir opak dan tampil di atas jendela lain. Posisi awal ada di bagian atas jendela Roblox atau dekat tengah atas layar ketika tidak ada jendela acuan. Lebar awal sampai `680px`. Overlay bisa digeser dan diubah ukurannya. Saat tepi ditarik, garis pratinjau mengikuti penunjuk dan isi overlay tetap diam sampai dilepas. Posisi dan ukuran tersimpan. Klik ganda pegangan untuk kembali ke posisi dan ukuran awal.
- Kontrol **Pin** ada di kiri. `Alt+T` menyalakan atau mematikan pin dan bisa langsung membuka palette dalam keadaan di-pin. `Tab` mengaktifkan input saat overlay di-pin dan sedang tidak menerima ketikan. `Enter` menjalankan perintah. Overlay yang di-pin tetap terbuka setelah perintah dan mengembalikan input ke game. Saat pin mati, klik di luar menutup overlay.
- Bantuan `?` membuka daftar contoh perintah. Gunakan bentuk pendek yang ditampilkan, seperti `v` untuk Valid, `t` untuk Trap ke grup, `b` untuk Blacklist, `unb` untuk Whitelist, `k` untuk kata, dan `n` untuk catatan.

Periksa perilaku dan contoh perintah di [app.js](../site/api/_bundle/app.js) dan [bridge.py](../bridge/bridge.py) saat memperbarui label atau shortcut.

## 5. Bridge dan pembaruan

### Status dan pengaturan Bridge

| Keadaan | Tampilan atau tindakan |
|---|---|
| Desktop sedang menyiapkan OCR | Bridge dimulai bersama aplikasi. Titik hijau berkedip selama penyiapan, atau tampil redup tanpa animasi saat pengaturan reduced motion aktif. |
| Terhubung | Titik hijau menyala tetap setelah handshake. Klik indikator untuk membuka **Bridge Terhubung**, termasuk **Scan Awalan** dan **Pilih Area**. |
| Belum terhubung di desktop | Modal menjelaskan bahwa Bridge dimulai otomatis dan menyarankan buka ulang 426800 jika gagal. |
| Belum terhubung di web | Modal menampilkan petunjuk Bridge terpisah, tombol **Periksa**, dan unduhan jika tersedia. Pencarian tetap bisa dipakai. |

- **Sembunyikan dari Share Screen** berlaku untuk overlay Bridge. Di desktop, pengaturan yang sama juga melindungi jendela 426800 pada tangkapan layar yang mendukungnya.
- **Klik Tanpa Pindah Fokus** tersedia di desktop dan berlaku selama sesi berjalan. Saat aktif, klik pada 426800 tidak mengambil fokus keyboard dari game. Matikan saat perlu mengetik di jendela utama.

### Pembaruan

- **Lainnya → Unduh** menyediakan dua tab, **Aplikasi** dan **Userscript**. Tampilkan catatan versi terkini dan tombol unduh di masing-masing tab. Selama installer diunduh, pil di kanan bawah menampilkan progres saat popup ditutup atau pengguna pindah tab di dalam popup.
- Desktop memeriksa pembaruan saat tombol Reset netral dengan akun dan perangkat yang sudah disetujui. Saat tombol Reset kuning, popup ditunda sampai kembali netral. **Yang Baru di 426800** menampilkan catatan versi. **Unduh Update** menyiapkan paket di latar belakang, lalu **Muat Ulang** membuka versi baru. [Implementasi dialog](../desktop/main.cjs) · [Panduan desktop](../desktop/README.md)

## 6. Copywriting dan aksesibilitas

1. Pakai sapaan **kamu**. Pertahankan istilah game yang sudah dipakai, seperti **Trap**, **Solve**, **Ban**, **Match**, **Bridge**, dan **Adaptif**.
2. Gunakan Title Case untuk judul fitur, modal, dan label tindakan singkat, misalnya **Salin Untuk Bot** dan **Sumber Online**. Gunakan sentence case untuk opsi berbentuk frasa atau kalimat, misalnya **Hanya di game Roblox** dan **Tolak akhiran dua konsonan**.
3. Dalam label sumber seperti **PubChem: nama senyawa**, tulis penjelasan setelah titik dua dalam sentence case dan pertahankan kapitalisasi nama diri.
4. Tulis awalan, akhiran, dan nama pemain dalam huruf kecil pada input, pil, data match, impor, serta tampilan Match dan Profil.
5. Beri tombol ikon nama aksesibel dengan `aria-label`. Gunakan tooltip singkat untuk informasi tambahan seperti shortcut atau detail statistik.

### Pengaturan, Unduh, dan Riwayat Match

- Di layar sempit, Pengaturan memakai satu judul bagian dengan tombol dropdown selebar tombol Tutup. Tinggi popup mengikuti konten hingga batas viewport. Pencarian dan Log Out berada di footer. Scrollbar tampil di atas konten.
- Pengaturan info kartu menggunakan baris pilihan dengan kotak centang di kiri dan contoh singkat. Sel Solve, Kena, dan Dibalik memakai padding horizontal yang sama. Bridge memakai tab Awalan dan Ban serta pilihan bersama di bawah kedua tab.
- Di Unduh, tab Aplikasi dan Userscript menampilkan versi terbaru beserta riwayatnya. Nomor versi memakai putih redup.
- Search dan pemicu Filter Arsip tetap terlihat ketika daftar digulir. Isi filter menimpa daftar. Sisakan padding kanan pada kolom Status.
- Di profil lawan, Ban, Rekomendasi, Andalan, dan Pembunuh memakai satu panel. Isi tab menempel pada tab bar tanpa padding dari panel luar. Rekomendasi Ban masuk ke Rekomendasi. Search dan tabel Riwayat Match memenuhi lebar panel.
- Simpan dan Ubah Match memakai header serta footer selebar popup. Formulir dan akordeon tinjauan berada dalam satu area gulir. Footer memakai divider netral, dengan aksi Tutup di header, Inbox untuk match baru, dan Reset Saja ketika ada match aktif untuk direset.
- Detail Match, Kata Baru, Trap Baru, dan Inventory Solve berbagi satu akordeon. Kata Baru dan Inventory Solve memakai sel centang setinggi baris. Kata terakhir yang sendirian mengisi lebar daftar.
- Menutup match dengan perubahan yang belum disimpan membuka konfirmasi HTML. Lanjut Edit mempertahankan isi formulir, dan Tutup Match membuang perubahan.
- Di Trap Baru, jumlah pilihan dan urutan berada dalam satu baris kontrol. Salin ke Bot, Valid, dan Blacklist berbagi baris aksi. Di bawahnya, Preset dan Grup satu baris dengan Tambah ke Grup.
- Filter Trap memakai area filter overlay, opsi grup ringkas di layar kecil, dan footer aksi rata tepi. Pada Eksperimen Ban, panah sortir berada di kiri label, tombol tambah persegi, dan kolom Mix memiliki ruang sebelum kolom aksi.
- Pilihan Valid dan Invalid dari hasil Cek Trap dapat digabung. Teks status diberi warna tanpa kotak dan tombol kategori hanya mengubah centangan di kategorinya sendiri.
