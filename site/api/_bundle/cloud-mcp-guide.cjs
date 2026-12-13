'use strict';

const topics = {
  bot: [
    'Salin untuk Bot, Salin ke Bot, dan ikon salin kandidat menyiapkan teks perintah untuk ditempel ke Discord. Jalankan word_explore_for_bot untuk kandidat kata, preset_traps_for_bot untuk trap dari preset, atau bot_commands_prepare untuk pilihan yang sudah diketahui. Berikan hasil dalam blok kode yang bisa disalin.',
    'Eksplor Kata dan tinjauan kandidat kata: sk cek kata1 kata2 … (maksimal 15 kata per perintah). Di Eksplor Kata, kandidat lolos filter didahulukan, lalu kandidat ditolak. Tentukan apakah pengguna ingin semua kandidat atau hanya yang lolos.',
    'Validitas Trap, Eksplor Trap, dan Inbox Solve: sk trap potongan1 potongan2 … (maksimal 5 potongan per perintah). Inbox Solve mendahulukan potongan yang belum punya hitungan solve dari bot. Pecah daftar panjang menjadi beberapa perintah sesuai batas.',
    'Hasil dari sumber eksplorasi adalah kandidat. Pengguna bisa menempel balasan CEK KATA, CEK TRAP, CARI SOLVE, atau CARI TRIGGER ke Tinjau Hasil Discord untuk meninjau hasil sebelum mencatat atau menerapkannya. Total solve/trigger bot bisa mencakup halaman di luar daftar kata yang terlihat. Konektor hanya menyiapkan teks untuk Discord dan membaca data yang tersedia lewat tool.'
  ],
  strategi: [
    'Trap adalah potongan yang bisa dipaksakan sebagai awalan lawan. Solve dimulai dengan potongan itu. Trigger berakhir dengan potongan itu. Gunakan trap_strategy dengan awalan persis, mode, ban, dan kata terpakai yang diketahui. Gunakan trap_inspect dan returnRoutes untuk memeriksa balasan dan kombo, termasuk akhiran yang lebih pendek.',
    'Normal memakai awalan hingga 3 huruf, Brutal hingga 5. Bedakan hitungan kamus, hitungan bot, dan solve tersisa. Gunakan trap_status untuk membedakan Validitas Trap dari kekuatan trap. Untuk hasil CEK TRAP Sierra, Tidak Bisa Spawn adalah kandidat valid untuk daftar trap pengguna jika lolos aturan lain. Jangan menyamakannya dengan status blacklist.',
    'Adaptif adalah daftar trap yang mengikuti keadaan permainan dan dapat memuat trap manual. Jangan menganggap hasil OCR, isi layar, atau kata terpakai tersedia kalau belum diberikan atau belum tersinkron. Di Brutal, trap dengan 0 solve yang masih putih punya satu trigger terakhir sebelum tampil sebagai strip redup.'
  ],
  fitur: [
    'Pencarian Awalan/Akhiran dan Eksplor Kata: gunakan words_search untuk kata kamus dan word_explore untuk kandidat baru. Gunakan word_sources_list untuk mengetahui sumber tersedia. Kandidat eksplorasi perlu diverifikasi sebelum dinyatakan bisa dimainkan.',
    'Preset, grup, dan trap: gunakan presets_list untuk membaca susunan aktual serta revisinya. Untuk mengubah urutan trap dalam grup, gunakan preset_trap_reorder dengan nomor posisi dimulai dari 1. Gunakan preset_group_create atau preset_group_update dengan position untuk menempatkan grup dan color untuk menetapkan warna #RRGGBB. Gunakan resetColor pada preset_group_update untuk mengembalikan warna bawaan. Pastikan preset, mode, dan grup yang dimaksud. Validitas Trap dan blacklist punya tool status tersendiri. Ban Awalan dan mode permainan memakai game_state serta tool edit terkait.',
    'Catatan dan Match: gunakan notes_list dan matches_list untuk data akun. Antrean di Pengaturan → Chatbot menunjukkan perintah perangkat. Bedakan permintaan yang masuk antrean dari tindakan yang sudah dijalankan perangkat.',
    'Fitur seperti Instant Delete, OCR, dialog review, filter UI, dan clipboard dijalankan di aplikasi. Gunakan tool yang tersedia untuk data atau tindakan yang memang didukung. Jelaskan langkah di aplikasi untuk bagian yang membutuhkan tampilan atau pilihan lokal pengguna.'
  ]
};

const guideTool = {
  name: 'app_guide',
  description: 'Panduan fitur dan istilah 426800. Gunakan untuk pertanyaan tentang tampilan web, Command Palette, cara kerja fitur, Salin untuk Bot/sk cek/sk trap, Inbox Solve, Adaptif, atau strategi. Tanpa topic, kembalikan seluruh panduan.',
  inputSchema: {
    type: 'object',
    properties: {topic: {type: 'string', enum: Object.keys(topics)}},
    required: [],
    additionalProperties: false
  },
  annotations: {readOnlyHint: true, destructiveHint: false}
};

module.exports = {guideTool, topics};
