-- OAuth sessions retain the existing read grant until an approved device opts in to preset editing.
create table app_private.chatbot_preset_grants (
  user_id uuid not null references auth.users(id) on delete cascade,
  client_id text not null references app_private.chatbot_clients(id) on delete cascade,
  primary key (user_id, client_id)
);
alter table app_private.chatbot_preset_grants enable row level security;
revoke all on app_private.chatbot_preset_grants from public, anon, authenticated;

create function public.chatbot_set_preset_access(p_client text, p_allow boolean)
returns void language plpgsql security definer set search_path = '' as $$
begin
  if not public.session_ok() or p_allow is null or not exists (
    select 1 from app_private.chatbot_clients c where c.id = p_client
  ) then
    raise exception 'Preset consent requires an approved device' using errcode = '42501';
  end if;
  if p_allow then
    insert into app_private.chatbot_preset_grants(user_id, client_id)
      values (auth.uid(), p_client) on conflict do nothing;
  else
    delete from app_private.chatbot_preset_grants g where g.user_id = auth.uid() and g.client_id = p_client;
  end if;
end
$$;

create function public.chatbot_preset_access_options()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
begin
  if not public.session_ok() then
    raise exception 'Preset consent requires an approved device' using errcode = '42501';
  end if;
  return (
    select coalesce(jsonb_agg(jsonb_build_object('clientId', c.id, 'canWrite', g.user_id is not null) order by c.id), '[]'::jsonb)
    from app_private.chatbot_clients c left join app_private.chatbot_preset_grants g
      on g.client_id = c.id and g.user_id = auth.uid()
  );
end
$$;

create function app_private.chatbot_preset_account()
returns uuid language plpgsql stable set search_path = '' as $$
declare
  account_id uuid := auth.uid();
begin
  if account_id is null
    or (auth.jwt()->>'aud') is distinct from 'https://426800.vercel.app/api/mcp'
    or not exists (select 1 from app_private.chatbot_clients c where c.id = auth.jwt()->>'client_id')
    or not exists (
      select 1 from public.profiles p join auth.sessions s on s.user_id = p.id
      where p.id = account_id and p.status = 'approved' and s.id = public.cur_session()
    )
  then
    raise exception 'Chatbot preset access denied' using errcode = '42501';
  end if;
  return account_id;
end
$$;
revoke all on function app_private.chatbot_preset_account() from public, anon, authenticated;

create function public.chatbot_preset_state()
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
  account_id uuid := app_private.chatbot_preset_account();
  presets jsonb;
  blacklist jsonb;
begin
  select d.v into presets from public.user_data d where d.user_id = account_id and d.k = 'wh_presets_v3';
  select d.v into blacklist from public.user_data d where d.user_id = account_id and d.k = 'wh_bl_v1';
  presets := coalesce(presets, '{}'::jsonb);
  return jsonb_build_object('presets', presets, 'revision', md5(presets::text),
    'blacklist', coalesce(blacklist, '[]'::jsonb), 'canWrite', exists (
      select 1 from app_private.chatbot_preset_grants g
      where g.user_id = account_id and g.client_id = auth.jwt()->>'client_id'
    ));
end
$$;

create function public.chatbot_save_presets(p_revision text, p_presets jsonb, p_blacklisted text[] default '{}')
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
  account_id uuid := app_private.chatbot_preset_account();
  current_presets jsonb;
  mode_data jsonb;
  preset jsonb;
  grp jsonb;
  blacklist jsonb;
begin
  perform 1 from app_private.chatbot_preset_grants g
  where g.user_id = account_id and g.client_id = auth.jwt()->>'client_id' for key share;
  if not found then
    raise exception 'Preset write permission required' using errcode = '42501';
  end if;
  if p_revision is null or p_revision !~ '^[0-9a-f]{32}$'
    or jsonb_typeof(p_presets) is distinct from 'object'
    or octet_length(p_presets::text) >= 4000000
    or (p_presets - 'normal' - 'brutal') <> '{}'::jsonb
  then
    raise exception 'Invalid preset revision or data' using errcode = '22023';
  end if;
  for mode_data in select value from jsonb_each(p_presets)
  loop
    if jsonb_typeof(mode_data->'list') is distinct from 'array' then
      raise exception 'Invalid preset list' using errcode = '22023';
    end if;
    if jsonb_array_length(mode_data->'list') = 0 or not exists (
      select 1 from jsonb_array_elements(mode_data->'list') item where item->>'id' = mode_data->>'active'
    ) then
      raise exception 'Invalid active preset' using errcode = '22023';
    end if;
    for preset in select value from jsonb_array_elements(mode_data->'list')
    loop
      if jsonb_typeof(preset->'id') is distinct from 'string'
        or preset->>'id' !~ '^[A-Za-z0-9_-]{1,64}$'
        or jsonb_typeof(preset->'name') is distinct from 'string'
        or jsonb_typeof(preset->'groups') is distinct from 'array'
      then
        raise exception 'Invalid preset' using errcode = '22023';
      end if;
      for grp in select value from jsonb_array_elements(preset->'groups')
      loop
        if jsonb_typeof(grp->'suffixes') is distinct from 'array' then
          raise exception 'Invalid trap group' using errcode = '22023';
        end if;
        if exists (
          select 1 from jsonb_array_elements(grp->'suffixes') s(suffix)
          where jsonb_typeof(suffix) <> 'string' or (suffix #>> '{}') !~ '^[a-z]{1,7}$'
        ) or (grp ? 'color' and (grp->>'color') !~ '^#[0-9a-fA-F]{6}$') then
          raise exception 'Invalid trap group' using errcode = '22023';
        end if;
        if grp ? 'pin' and jsonb_typeof(grp->'pin') <> 'null' then
          if jsonb_typeof(grp->'pin') <> 'object' then
            raise exception 'Invalid pinned trap' using errcode = '22023';
          end if;
          if exists (
            select 1 from jsonb_each(grp->'pin') p(key, value)
            where p.key !~ '^[a-z]{1,7}$'
              or (p.value->>'idx') is null or (p.value->>'idx') !~ '^[0-9]{1,9}$'
              or (p.value->>'prev') !~ '^[a-z]{1,7}$'
          ) then
            raise exception 'Invalid pinned trap' using errcode = '22023';
          end if;
        end if;
      end loop;
    end loop;
  end loop;
  if cardinality(p_blacklisted) > 0 then
    select d.v into blacklist from public.user_data d
    where d.user_id = account_id and d.k = 'wh_bl_v1' for share;
    if not (coalesce(blacklist, '[]'::jsonb) ?& p_blacklisted) then
      return jsonb_build_object('conflict', true);
    end if;
  end if;
  update public.user_data d
  set v = p_presets, updated_at = clock_timestamp()
  where d.user_id = account_id and d.k = 'wh_presets_v3' and md5(d.v::text) = p_revision
  returning d.v into current_presets;
  if not found and p_revision = md5('{}') then
    insert into public.user_data(user_id, k, v, updated_at)
    values (account_id, 'wh_presets_v3', p_presets, clock_timestamp())
    on conflict (user_id, k) do nothing
    returning v into current_presets;
  end if;
  if current_presets is null then
    return jsonb_build_object('conflict', true);
  end if;
  return jsonb_build_object('revision', md5(current_presets::text));
end
$$;

revoke all on function public.chatbot_set_preset_access(text, boolean) from public, anon;
revoke all on function public.chatbot_preset_state() from public, anon;
revoke all on function public.chatbot_save_presets(text, jsonb, text[]) from public, anon;
grant execute on function public.chatbot_set_preset_access(text, boolean) to authenticated;
grant execute on function public.chatbot_preset_state() to authenticated;
grant execute on function public.chatbot_save_presets(text, jsonb, text[]) to authenticated;
revoke all on function public.chatbot_preset_access_options() from public, anon;
grant execute on function public.chatbot_preset_access_options() to authenticated;
