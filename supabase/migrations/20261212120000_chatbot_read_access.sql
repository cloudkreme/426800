-- OAuth clients use a narrow read-only RPC. App/device policies continue to use session_ok.
create table if not exists app_private.chatbot_clients (
  id text primary key
);
revoke all on app_private.chatbot_clients from public, anon, authenticated;

create or replace function public.session_ok()
returns boolean language sql stable security definer set search_path = '' as $$
  select auth.jwt()->>'client_id' is null and exists (
    select 1 from public.devices d
    join public.profiles p on p.id = d.user_id
    join auth.sessions s on s.id = d.session_id and s.user_id = d.user_id
    where d.user_id = auth.uid()
      and p.status = 'approved'
      and d.status = 'approved'
      and d.session_id = public.cur_session()
  )
$$;

create or replace function public.chatbot_snapshot(p_dictionary boolean default false)
returns jsonb language plpgsql stable security definer set search_path = '' as $$
declare
  account_id uuid := auth.uid();
  oauth_client text := auth.jwt()->>'client_id';
  account_rows jsonb;
  dictionary jsonb := '[]'::jsonb;
begin
  if account_id is null or oauth_client is null
    or not exists (select 1 from app_private.chatbot_clients c where c.id = oauth_client)
    or not exists (
      select 1 from public.profiles p
      join auth.sessions s on s.user_id = p.id
      where p.id = account_id and p.status = 'approved' and s.id = public.cur_session()
    )
  then
    raise exception 'Chatbot access denied' using errcode = '42501';
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('k', d.k, 'v', d.v)), '[]'::jsonb)
  into account_rows from public.user_data d
  where d.user_id = account_id and d.k = any (array[
    'wh_baseov_v1','wh_custom_v1','wh_bl_v1','wh_valid_v1','wh_discord_candidates_v1',
    'wh_presets_v3','wh_matches_v1'
  ]);
  if p_dictionary then
    select coalesce(jsonb_agg(c.words order by c.idx), '[]'::jsonb)
    into dictionary from public.dict_meta m join public.dict_chunks c on c.ver = m.current_ver
    where m.id = 1;
  end if;
  return jsonb_build_object('rows', account_rows, 'dictionary', dictionary);
end
$$;
revoke execute on function public.chatbot_snapshot(boolean) from public, anon;
grant execute on function public.chatbot_snapshot(boolean) to authenticated;
