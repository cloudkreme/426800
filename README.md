# 426800

Kamus kata dan alat bantu untuk game sambung kata, tersedia sebagai situs web dan aplikasi Windows. Vercel meng-host situs, sementara Supabase menangani akun, persetujuan, dan sinkronisasi.

| Folder | Isi |
|---|---|
| [`site/`](site) | Situs web (folder inilah yang dipublikasikan Vercel; Root Directory = `site`). |
| [`desktop/`](desktop) | Aplikasi Windows yang membundel UI, Bridge, Python, dan model OCR. |
| [`bridge/`](bridge) | Program scan layar (Bridge) untuk pemakai. Zip-nya dibagikan lewat Supabase Storage. |
| [`supabase/`](supabase) | `setup.sql`: skema database dan aturan keamanan. |
| [`docs/`](docs) | [Panduan pemasangan web dan Bridge](docs/PANDUAN_PEMASANGAN.md) dan [panduan design system](docs/PANDUAN_DESIGN_SYSTEM.md). |
| [`tools/`](tools) | Alat bantu admin: membuat zip Bridge, menyalin versi terbaru ke `site/`, menandatangani update Bridge, mengolah data POWO. |

Untuk memasang aplikasi Windows, buka [panduan desktop](desktop/README.md).
