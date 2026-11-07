# 426800

Kamus kata dan alat bantu untuk game sambung kata. Situs di-host di Vercel dengan Supabase (akun, persetujuan, sinkronisasi).

| Folder | Isi |
|---|---|
| [`site/`](site) | Situs web (folder inilah yang dipublikasikan Vercel; Root Directory = `site`). |
| [`bridge/`](bridge) | Program scan layar (Bridge) untuk pemakai. Zip-nya dibagikan lewat Supabase Storage. |
| [`supabase/`](supabase) | `setup.sql`: skema database dan aturan keamanan. |
| [`docs/`](docs) | [Panduan pemasangan](docs/PANDUAN_PEMASANGAN.md). |
| [`tools/`](tools) | Alat bantu admin: membuat zip Bridge, menyalin versi terbaru ke `site/`, menandatangani update Bridge, mengolah data POWO. |

Mulai dari [docs/PANDUAN_PEMASANGAN.md](docs/PANDUAN_PEMASANGAN.md).
