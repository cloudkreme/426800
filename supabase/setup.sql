-- =====================================================================
--  426800 (web) — skema Supabase  (versi pendaftaran mandiri + persetujuan admin)
--  Cara pakai: Supabase Dashboard -> SQL Editor -> New query -> tempel semua -> Run.
--  Aman dijalankan ulang. Jalankan SEKALI di proyek baru.
--
--  Alur:
--   1. Teman mendaftar sendiri (email, username Roblox, password). Password hanya diketahui dia
--      (disimpan Supabase dalam bentuk hash; admin tidak bisa melihatnya).
--   2. Pendaftaran masuk antrean. Admin melihat: email, perangkat, perkiraan provinsi. Lalu Setujui / Tolak.
--   3. Setelah disetujui, teman bisa login seperti biasa, tetapi hanya di perangkat tempat dia mendaftar.
--      Perangkat lain harus minta izin ke admin lagi.
-- =====================================================================

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------
-- 1. Profil
-- ---------------------------------------------------------------------
create table if not exists public.profiles (
  id               uuid primary key references auth.users(id) on delete cascade,
  email            text,
  roblox_username  text,
  status           text not null default 'pending' check (status in ('pending','approved','rejected')),
  is_admin         boolean not null default false,
  created_at       timestamptz not null default now()
);
alter table public.profiles enable row level security;

create or replace function public.handle_new_user()
returns trigger language plpgsql security definer set search_path = public as $$
declare ru text := left(coalesce(new.raw_user_meta_data ->> 'roblox_username', ''), 20);
begin
  if ru !~ '^[A-Za-z0-9_]{3,20}$' then ru := null; end if;
  insert into public.profiles (id, email, roblox_username)
  values (new.id, new.email, ru)
  on conflict (id) do nothing;
  return new;
end $$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();

create or replace function public.is_admin()
returns boolean language sql stable security definer set search_path = public as $$
  select coalesce((select p.is_admin from public.profiles p where p.id = auth.uid()), false)
$$;

-- tiap orang hanya bisa membaca profilnya sendiri. Admin melihat daftar anggota lewat
-- admin_list_members() di bawah (email, status, tanggal, dan username Roblox untuk pendaftaran).
drop policy if exists profiles_select on public.profiles;
create policy profiles_select on public.profiles
  for select to authenticated
  using (id = auth.uid());
-- tidak ada policy insert/update/delete: peran & status hanya berubah lewat fungsi/SQL Editor.

-- ---------------------------------------------------------------------
-- 2. Perangkat
--    Satu baris = satu browser milik satu akun.
--    kind   : registration (perangkat tempat mendaftar) | login (perangkat tambahan)
--    status : pending | approved | denied | revoked
-- ---------------------------------------------------------------------
create table if not exists public.devices (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references auth.users(id) on delete cascade,
  device_id     text not null,
  label         text,
  kind          text not null default 'login' check (kind in ('registration','login')),
  status        text not null default 'pending'
                check (status in ('pending','approved','denied','revoked')),
  geo_region    text,
  geo_country   text,
  session_id    uuid,
  note          text,
  requested_at  timestamptz not null default now(),
  decided_at    timestamptz,
  last_seen     timestamptz,
  unique (user_id, device_id)
);
alter table public.devices enable row level security;

drop policy if exists devices_select on public.devices;
create policy devices_select on public.devices
  for select to authenticated
  using (user_id = auth.uid() or public.is_admin());

-- id sesi login yang sedang dipakai (klaim session_id di JWT Supabase)
create or replace function public.cur_session()
returns uuid language sql stable as $$
  select nullif(auth.jwt() ->> 'session_id', '')::uuid
$$;

-- true bila: akun sudah DISETUJUI dan sesi login ini milik perangkat yang DIIZINKAN
create or replace function public.session_ok()
returns boolean language sql stable security definer set search_path = public as $$
  select exists (
    select 1
      from public.devices d
      join public.profiles p on p.id = d.user_id
     where d.user_id = auth.uid()
       and p.status = 'approved'
       and d.status = 'approved'
       and d.session_id = public.cur_session()
  )
$$;

-- Dipanggil halaman setiap kali login/buka.
-- Pendaftar baru & perangkat baru selalu masuk antrean; perangkat admin otomatis diizinkan.
create or replace function public.register_device(
  p_device_id text, p_label text, p_region text default null, p_country text default null)
returns table (out_status text, out_note text, out_profile text)
language plpgsql security definer set search_path = public as $$
declare
  uid    uuid := auth.uid();
  sid    uuid := public.cur_session();
  adm    boolean := public.is_admin();
  pstat  text;
  n_dev  int;
  d      public.devices%rowtype;
begin
  if uid is null or sid is null then raise exception 'not authenticated'; end if;
  if length(coalesce(p_device_id, '')) < 8 then raise exception 'bad device id'; end if;

  select p.status into pstat from public.profiles p where p.id = uid;
  if pstat is null then raise exception 'profile missing'; end if;
  if pstat = 'rejected' then
    return query select 'rejected'::text, null::text, pstat;
    return;
  end if;

  select * into d from public.devices x where x.user_id = uid and x.device_id = p_device_id;

  if not found then
    select count(*) into n_dev from public.devices x where x.user_id = uid;
    insert into public.devices
      (user_id, device_id, label, kind, status, session_id, last_seen, decided_at, note, geo_region, geo_country)
    values (
      uid, p_device_id, left(coalesce(p_label, ''), 80),
      case when n_dev = 0 then 'registration' else 'login' end,
      case when adm then 'approved' else 'pending' end,
      sid, now(),
      case when adm then now() end,
      case when adm then 'otomatis (admin)' end,
      left(nullif(p_region, ''), 80), left(nullif(p_country, ''), 8)
    )
    returning * into d;
  else
    if d.status = 'approved' and not adm
       and d.session_id is not null and d.session_id <> sid
       and d.last_seen is not null and d.last_seen > now() - interval '2 minutes' then
      -- dua sesi aktif memakai perangkat yang sama (kemungkinan salinan): minta izin ulang
      update public.devices x
         set status = 'pending', session_id = sid, last_seen = now(), decided_at = null,
             note = 'dipakai dari dua sesi bersamaan',
             geo_region = coalesce(left(nullif(p_region, ''), 80), x.geo_region),
             geo_country = coalesce(left(nullif(p_country, ''), 8), x.geo_country)
       where x.id = d.id
      returning * into d;
    else
      update public.devices x
         set session_id = sid, last_seen = now(),
             label = coalesce(nullif(left(coalesce(p_label, ''), 80), ''), x.label)
       where x.id = d.id
      returning * into d;
    end if;
  end if;

  return query select d.status, d.note, pstat;
end $$;

-- detak jantung tiap ±45 detik; mengembalikan status terbaru:
-- approved | pending | denied | revoked | rejected | unknown
create or replace function public.device_heartbeat()
returns text language plpgsql security definer set search_path = public as $$
declare dstat text; pstat text;
begin
  select p.status into pstat from public.profiles p where p.id = auth.uid();
  update public.devices x set last_seen = now()
   where x.user_id = auth.uid() and x.session_id = public.cur_session()
  returning x.status into dstat;
  if pstat = 'rejected' then return 'rejected'; end if;
  if dstat is null then return 'unknown'; end if;
  if pstat is distinct from 'approved' then return 'pending'; end if;
  return dstat;
end $$;

-- dipanggil saat tombol Keluar: sesi dilepas dari perangkat
create or replace function public.device_logout()
returns void language plpgsql security definer set search_path = public as $$
begin
  update public.devices x set session_id = null
   where x.user_id = auth.uid() and x.session_id = public.cur_session();
end $$;

-- ---------------------------------------------------------------------
-- 3. Fungsi admin
-- ---------------------------------------------------------------------
-- daftar anggota: HANYA email, status, tanggal (tanpa username Roblox)
drop function if exists public.admin_list_members();
create or replace function public.admin_list_members()
returns table (m_id uuid, m_email text, m_status text, m_admin boolean, m_created timestamptz, m_roblox text)
language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  return query
    select p.id, p.email, p.status, p.is_admin, p.created_at, p.roblox_username
      from public.profiles p
     order by p.created_at desc;
end $$;

-- setujui pendaftaran: akun aktif + perangkat tempat mendaftar langsung diizinkan
create or replace function public.admin_approve_user(p_uid uuid)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  update public.profiles p set status = 'approved' where p.id = p_uid;
  update public.devices x
     set status = 'approved', decided_at = now(), note = null
   where x.user_id = p_uid and x.kind = 'registration' and x.status = 'pending';
end $$;

-- tolak pendaftaran: akun diblokir
create or replace function public.admin_reject_user(p_uid uuid)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  if exists (select 1 from public.profiles p where p.id = p_uid and p.is_admin) then
    raise exception 'tidak bisa menolak admin';
  end if;
  update public.profiles p set status = 'rejected' where p.id = p_uid;
  update public.devices x set status = 'denied', decided_at = now() where x.user_id = p_uid;
end $$;

-- hapus akun beserta semua datanya (agar email itu bisa mendaftar lagi)
create or replace function public.admin_delete_user(p_uid uuid)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  if p_uid = auth.uid() then raise exception 'tidak bisa menghapus akun sendiri'; end if;
  if exists (select 1 from public.profiles p where p.id = p_uid and p.is_admin) then
    raise exception 'tidak bisa menghapus admin';
  end if;
  delete from auth.users where id = p_uid;
end $$;

-- izinkan / tolak / cabut / kembalikan ke menunggu satu perangkat
create or replace function public.admin_set_device(p_id uuid, p_status text)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  if p_status not in ('approved','denied','revoked','pending') then raise exception 'bad status'; end if;
  update public.devices x
     set status = p_status, decided_at = now(), note = null
   where x.id = p_id;
end $$;

create or replace function public.admin_delete_device(p_id uuid)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  delete from public.devices x where x.id = p_id;
end $$;

-- ---------------------------------------------------------------------
-- 4. Data pribadi tiap akun (trap, preset, pengaturan, kata tambahan, dll.)
-- ---------------------------------------------------------------------
create table if not exists public.user_data (
  user_id     uuid not null references auth.users(id) on delete cascade,
  k           text not null,
  v           jsonb not null,
  updated_at  timestamptz not null default now(),
  primary key (user_id, k),
  check (octet_length(v::text) < 4000000)
);
alter table public.user_data enable row level security;

drop policy if exists user_data_all on public.user_data;
create policy user_data_all on public.user_data
  for all to authenticated
  using      (user_id = auth.uid() and public.session_ok())
  with check (user_id = auth.uid() and public.session_ok());

-- ---------------------------------------------------------------------
-- 5. Kamus bersama (hanya terbaca oleh akun disetujui di perangkat yang diizinkan)
-- ---------------------------------------------------------------------
create table if not exists public.dict_chunks (
  ver   int  not null,
  idx   int  not null,
  words text not null,
  primary key (ver, idx)
);
alter table public.dict_chunks enable row level security;

create table if not exists public.dict_meta (
  id           int primary key default 1 check (id = 1),
  current_ver  int not null default 0,
  backup_ver   int,
  word_count   int not null default 0,
  updated_at   timestamptz not null default now()
);
insert into public.dict_meta (id) values (1) on conflict (id) do nothing;
alter table public.dict_meta enable row level security;

drop policy if exists dict_chunks_select on public.dict_chunks;
create policy dict_chunks_select on public.dict_chunks
  for select to authenticated using (public.session_ok());
drop policy if exists dict_chunks_insert on public.dict_chunks;
create policy dict_chunks_insert on public.dict_chunks
  for insert to authenticated with check (public.is_admin());
drop policy if exists dict_chunks_delete on public.dict_chunks;
create policy dict_chunks_delete on public.dict_chunks
  for delete to authenticated using (public.is_admin());

drop policy if exists dict_meta_select on public.dict_meta;
create policy dict_meta_select on public.dict_meta
  for select to authenticated using (public.session_ok());

-- admin: jadikan versi baru sebagai kamus aktif (versi sebelumnya jadi cadangan satu langkah)
create or replace function public.admin_publish_dict(p_ver int, p_count int)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  if not exists (select 1 from public.dict_chunks c where c.ver = p_ver) then
    raise exception 'versi % belum diunggah', p_ver;
  end if;
  update public.dict_meta m
     set backup_ver = case when m.current_ver > 0 and m.current_ver <> p_ver then m.current_ver else m.backup_ver end,
         current_ver = p_ver, word_count = p_count, updated_at = now()
   where m.id = 1;
  delete from public.dict_chunks c
   where c.ver not in (select m.current_ver from public.dict_meta m
                       union select m.backup_ver from public.dict_meta m where m.backup_ver is not null);
end $$;

-- admin: kembali ke kamus sebelumnya
create or replace function public.admin_restore_dict()
returns int language plpgsql security definer set search_path = public as $$
declare cnt int;
begin
  if not public.is_admin() then raise exception 'forbidden'; end if;
  if (select m.backup_ver from public.dict_meta m where m.id = 1) is null then
    raise exception 'belum ada cadangan';
  end if;
  update public.dict_meta m
     set current_ver = m.backup_ver, backup_ver = m.current_ver, updated_at = now()
   where m.id = 1;
  select coalesce(sum(length(c.words) - length(replace(c.words, E'\n', '')) + 1), 0)::int
    into cnt
    from public.dict_chunks c
   where c.ver = (select m.current_ver from public.dict_meta m where m.id = 1);
  update public.dict_meta m set word_count = cnt where m.id = 1;
  return cnt;
end $$;

-- ---------------------------------------------------------------------
-- 5b. Penyimpanan file Bridge (bucket privat 'bridge')
--     Hanya akun yang sudah masuk, disetujui, dan perangkatnya sah yang bisa
--     mengunduh; hanya admin yang bisa mengunggah / mengganti / menghapus.
-- ---------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit)
values ('bridge', 'bridge', false, 52428800)
on conflict (id) do update set public = false;

drop policy if exists bridge_select on storage.objects;
create policy bridge_select on storage.objects
  for select to authenticated using (bucket_id = 'bridge' and public.session_ok());
drop policy if exists bridge_insert on storage.objects;
create policy bridge_insert on storage.objects
  for insert to authenticated with check (bucket_id = 'bridge' and public.is_admin());
drop policy if exists bridge_update on storage.objects;
create policy bridge_update on storage.objects
  for update to authenticated using (bucket_id = 'bridge' and public.is_admin()) with check (bucket_id = 'bridge' and public.is_admin());
drop policy if exists bridge_delete on storage.objects;
create policy bridge_delete on storage.objects
  for delete to authenticated using (bucket_id = 'bridge' and public.is_admin());

-- ---------------------------------------------------------------------
-- 6. Hak akses
-- ---------------------------------------------------------------------
revoke all on function public.register_device(text, text, text, text) from public, anon;
revoke all on function public.device_heartbeat()            from public, anon;
revoke all on function public.device_logout()               from public, anon;
revoke all on function public.admin_list_members()          from public, anon;
revoke all on function public.admin_approve_user(uuid)      from public, anon;
revoke all on function public.admin_reject_user(uuid)       from public, anon;
revoke all on function public.admin_delete_user(uuid)       from public, anon;
revoke all on function public.admin_set_device(uuid, text)  from public, anon;
revoke all on function public.admin_delete_device(uuid)     from public, anon;
revoke all on function public.admin_publish_dict(int, int)  from public, anon;
revoke all on function public.admin_restore_dict()          from public, anon;

grant execute on function public.is_admin()                 to authenticated;
grant execute on function public.cur_session()              to authenticated;
grant execute on function public.session_ok()               to authenticated;
grant execute on function public.register_device(text, text, text, text) to authenticated;
grant execute on function public.device_heartbeat()           to authenticated;
grant execute on function public.device_logout()              to authenticated;
grant execute on function public.admin_list_members()         to authenticated;
grant execute on function public.admin_approve_user(uuid)     to authenticated;
grant execute on function public.admin_reject_user(uuid)      to authenticated;
grant execute on function public.admin_delete_user(uuid)      to authenticated;
grant execute on function public.admin_set_device(uuid, text) to authenticated;
grant execute on function public.admin_delete_device(uuid)    to authenticated;
grant execute on function public.admin_publish_dict(int, int) to authenticated;
grant execute on function public.admin_restore_dict()         to authenticated;

-- anon (pengunjung belum login) tidak boleh menyentuh tabel apa pun
revoke all on public.profiles, public.devices, public.user_data, public.dict_chunks, public.dict_meta from anon;
grant select on public.profiles, public.devices to authenticated;
grant select, insert, update, delete on public.user_data to authenticated;
grant select, insert, delete on public.dict_chunks to authenticated;
grant select on public.dict_meta to authenticated;

-- ---------------------------------------------------------------------
-- 6b. Default pengaturan bersama (Peluang Awalan / Batas Maksimal dan "Penuh di ronde"):
--     semua akun disetujui boleh membaca, hanya admin yang boleh mengubah.
--     Pengguna yang mengubah angkanya sendiri menyimpannya di user_data (milik akunnya), jadi default tidak ikut berubah.
-- ---------------------------------------------------------------------
create table if not exists public.app_defaults (
  k           text primary key,
  v           jsonb not null,
  updated_at  timestamptz not null default now()
);
alter table public.app_defaults enable row level security;

drop policy if exists app_defaults_select on public.app_defaults;
create policy app_defaults_select on public.app_defaults
  for select to authenticated using (public.session_ok());
drop policy if exists app_defaults_write on public.app_defaults;
create policy app_defaults_write on public.app_defaults
  for all to authenticated using (public.is_admin()) with check (public.is_admin());

revoke all on public.app_defaults from anon;
grant select, insert, update, delete on public.app_defaults to authenticated;

-- ---------------------------------------------------------------------
-- 7. JADIKAN DIRIMU ADMIN
--    Urutan: (a) di Supabase: Authentication -> Providers -> Email -> matikan "Confirm email";
--            (b) buka situsmu dan DAFTAR sendiri dengan email di bawah, username Roblox cloudkreme;
--            (c) baru jalankan blok ini di SQL Editor (hapus tanda -- di depan tiap baris).
--    PENTING: lakukan (b) dan (c) SEBELUM membagikan link ke siapa pun, supaya tidak ada orang lain
--    yang sempat mendaftar dengan email itu lebih dulu.
-- ---------------------------------------------------------------------
-- update public.profiles set is_admin = true, status = 'approved'
--  where email = 'hayuchan@outlook.com';
-- update public.devices set status = 'approved', decided_at = now(), note = 'otomatis (admin)'
--  where user_id = (select id from public.profiles where email = 'hayuchan@outlook.com');
