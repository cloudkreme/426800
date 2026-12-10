create schema if not exists app_private;
revoke all on schema app_private from public, anon, authenticated;

create table app_private.signup_invites (
  token_hash bytea primary key,
  expires_at timestamptz not null
);
alter table app_private.signup_invites enable row level security;
revoke all on app_private.signup_invites from public, anon, authenticated;

create or replace function public.session_ok()
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (
    select 1
    from public.devices d
    join public.profiles p on p.id = d.user_id
    join auth.sessions s on s.id = d.session_id and s.user_id = d.user_id
    where d.user_id = auth.uid()
      and p.status = 'approved'
      and d.status = 'approved'
      and d.session_id = public.cur_session()
  )
$$;

create or replace function public.is_admin()
returns boolean language sql stable security definer set search_path = '' as $$
  select public.session_ok() and exists (
    select 1 from public.profiles p where p.id = auth.uid() and p.is_admin
  )
$$;

revoke execute on function public.session_ok(), public.is_admin(), public.cur_session() from public, anon;
revoke execute on function public.handle_new_user() from public, anon, authenticated;
grant execute on function public.session_ok(), public.is_admin(), public.cur_session() to authenticated;

create function public.admin_create_signup_invite()
returns text language plpgsql security definer set search_path = '' as $$
declare
  code text;
begin
  if not public.is_admin() then
    raise exception 'forbidden' using errcode = '42501';
  end if;
  code := replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
  delete from app_private.signup_invites where expires_at <= statement_timestamp();
  insert into app_private.signup_invites(token_hash, expires_at)
  values (sha256(convert_to(code, 'UTF8')), statement_timestamp() + interval '24 hours');
  return code;
end
$$;

create function public.signup_invite_available(p_code text)
returns boolean language sql stable security definer set search_path = '' as $$
  select case when p_code ~ '^[0-9a-f]{64}$' then exists (
    select 1 from app_private.signup_invites
    where token_hash = sha256(convert_to(p_code, 'UTF8'))
      and expires_at > statement_timestamp()
  ) else false end
$$;

create function app_private.require_signup_invite()
returns trigger language plpgsql security definer set search_path = '' as $$
declare
  code text := new.raw_user_meta_data ->> 'signup_invite';
begin
  if code is null or code !~ '^[0-9a-f]{64}$' then
    raise exception 'signup invite required' using errcode = '42501';
  end if;
  -- Delete atomically. If Auth cannot finish creating this user, the transaction puts the invite back.
  delete from app_private.signup_invites
  where token_hash = sha256(convert_to(code, 'UTF8')) and expires_at > statement_timestamp();
  if not found then
    raise exception 'signup invite expired or used' using errcode = '42501';
  end if;
  new.raw_user_meta_data := new.raw_user_meta_data - 'signup_invite';
  return new;
end
$$;

revoke all on function public.admin_create_signup_invite() from public, anon, authenticated;
revoke all on function public.signup_invite_available(text) from public, anon, authenticated;
revoke all on function app_private.require_signup_invite() from public, anon, authenticated;
grant execute on function public.admin_create_signup_invite() to authenticated;
grant execute on function public.signup_invite_available(text) to anon, authenticated;

create trigger require_signup_invite
before insert on auth.users
for each row execute function app_private.require_signup_invite();

-- Keep existing approvals, but make the database representation unusable as a device credential.
update public.devices
set device_id = 'h1_' || encode(sha256(convert_to('426800-device-v1:' || device_id, 'UTF8')), 'hex');

drop policy devices_select on public.devices;
create policy devices_select on public.devices
  for select to authenticated
  using ((public.session_ok() and user_id = auth.uid()) or public.is_admin());

create or replace function public.register_device(
  p_device_id text, p_label text, p_region text default null, p_country text default null)
returns table (out_status text, out_note text, out_profile text)
language plpgsql security definer set search_path = public as $$
declare
  uid    uuid := auth.uid();
  sid    uuid := public.cur_session();
  adm    boolean;
  stored_device_id text;
  pstat  text;
  n_dev  int;
  d      public.devices%rowtype;
begin
  if uid is null or sid is null then raise exception 'not authenticated'; end if;
  if length(coalesce(p_device_id, '')) not between 8 and 128 then raise exception 'bad device id'; end if;
  if not exists (select 1 from auth.sessions s where s.id = sid and s.user_id = uid) then
    raise exception 'invalid session' using errcode = '42501';
  end if;
  perform pg_advisory_xact_lock(hashtextextended(uid::text, 426800));
  stored_device_id := 'h1_' || encode(sha256(convert_to('426800-device-v1:' || p_device_id, 'UTF8')), 'hex');

  select p.status, (p.is_admin and p.status = 'approved') into pstat, adm from public.profiles p where p.id = uid;
  if pstat is null then raise exception 'profile missing'; end if;
  if pstat = 'rejected' then
    return query select 'rejected'::text, null::text, pstat;
    return;
  end if;

  update public.devices x set session_id = null
  where x.user_id = uid and x.session_id = sid and x.device_id <> stored_device_id;
  select * into d from public.devices x where x.user_id = uid and x.device_id = stored_device_id;

  if not found then
    select count(*) into n_dev from public.devices x where x.user_id = uid;
    insert into public.devices
      (user_id, device_id, label, kind, status, session_id, last_seen, decided_at, note, geo_region, geo_country)
    values (
      uid, stored_device_id, left(coalesce(p_label, ''), 80),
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
